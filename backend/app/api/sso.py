from typing import List, Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.api.auth import RoleChecker, _set_refresh_cookie, get_current_user
from app.core.config import settings
from app.core.database import get_db
from app.core.security import (
    blacklist_token,
    create_access_token,
    create_refresh_token,
    encrypt_api_key,
    is_safe_redirect_url,
)
from app.models.sso import SSOProvider, UserIdentity
from app.models.user import User
from app.schemas.auth import Token, UserOut
from app.schemas.sso import (
    SSODiscoverRequest,
    SSODiscoverResponse,
    SSOProviderAdminOut,
    SSOProviderCreate,
    SSOProviderPublicOut,
    SSOProviderTestOut,
    SSOProviderUpdate,
    UserIdentityOut,
)
from app.services.audit_service import AuditService
from app.services.oidc_service import OIDCService, ResolvedSSOProvider, validate_issuer_url

router = APIRouter(prefix="/auth", tags=["SSO & OIDC"])
admin_router = APIRouter(prefix="/admin/sso", tags=["Admin SSO"])

require_admin = RoleChecker(["admin"])


def _to_public_out(prov: ResolvedSSOProvider) -> SSOProviderPublicOut:
    return SSOProviderPublicOut(
        slug=prov.slug,
        display_name=prov.display_name,
        email_domains=list(prov.email_domains or []),
        source="env" if prov.source == "env" else "database",
    )


def _to_admin_out(prov: ResolvedSSOProvider) -> SSOProviderAdminOut:
    return SSOProviderAdminOut(
        id=prov.id,
        slug=prov.slug,
        display_name=prov.display_name,
        issuer_url=prov.issuer_url,
        client_id=prov.client_id,
        has_client_secret=bool(prov.client_secret),
        scopes=prov.scopes,
        email_domains=list(prov.email_domains or []),
        role_claim=prov.role_claim,
        role_mapping=dict(prov.role_mapping or {}),
        jit_provisioning=prov.jit_provisioning,
        is_enabled=prov.is_enabled,
        source="env" if prov.source == "env" else "database",
        created_at=prov.created_at,
        updated_at=prov.updated_at,
    )


def _default_oidc_redirect_uri(request: Request, provider_slug: str) -> str:
    if provider_slug == (settings.OIDC_PROVIDER_SLUG or "sso").strip().lower() and settings.OIDC_REDIRECT_URI:
        return settings.OIDC_REDIRECT_URI
    frontend_base = (settings.FRONTEND_URL or "http://localhost:5173").rstrip("/")
    return f"{frontend_base}/auth/oidc/{provider_slug}/callback"


@router.get("/sso/providers", response_model=List[SSOProviderPublicOut])
async def list_public_sso_providers(db: AsyncSession = Depends(get_db)):
    """Lists enabled Enterprise SSO / OIDC providers for the login page."""
    providers = await OIDCService.list_enabled_providers(db)
    return [_to_public_out(p) for p in providers]


@router.post("/sso/discover", response_model=SSODiscoverResponse)
async def discover_sso_provider(
    payload: SSODiscoverRequest,
    db: AsyncSession = Depends(get_db),
):
    """Finds the configured SSO provider matching a user's work email domain."""
    provider = await OIDCService.discover_provider_by_email(db, payload.email)
    if not provider:
        return SSODiscoverResponse(found=False)
    return SSODiscoverResponse(
        found=True,
        provider=_to_public_out(provider),
        login_hint=payload.email,
    )


@router.get("/oidc/{provider_slug}/login")
async def oidc_login(
    provider_slug: str,
    request: Request,
    redirect_uri: Optional[str] = None,
    login_hint: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    """Starts an OIDC Authorization Code + PKCE (S256) + state + nonce login flow."""
    if redirect_uri and not is_safe_redirect_url(redirect_uri):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The redirect_uri is not whitelisted. Open redirect blocked.",
        )

    provider = await OIDCService.get_provider_by_slug(db, provider_slug, require_enabled=True)
    if not provider:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"SSO provider '{provider_slug}' is not configured or is disabled.",
        )

    discovery = await OIDCService.fetch_discovery(provider.issuer_url)
    redirect_target = redirect_uri or _default_oidc_redirect_uri(request, provider.slug)
    if not is_safe_redirect_url(redirect_target):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The redirect_uri is not whitelisted. Open redirect blocked.",
        )

    state, nonce, code_challenge = await OIDCService.create_transaction(
        provider.slug, redirect_target
    )

    params = {
        "client_id": provider.client_id,
        "redirect_uri": redirect_target,
        "response_type": "code",
        "scope": provider.scopes or "openid profile email",
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    if login_hint and login_hint.strip():
        params["login_hint"] = login_hint.strip()

    auth_endpoint = str(discovery["authorization_endpoint"])
    sep = "&" if "?" in auth_endpoint else "?"
    return {
        "url": f"{auth_endpoint}{sep}{urlencode(params)}",
        "provider": provider.slug,
        "display_name": provider.display_name,
    }


@router.get("/oidc/{provider_slug}/callback", response_model=Token)
async def oidc_callback(
    provider_slug: str,
    code: str,
    response: Response,
    request: Request,
    state: Optional[str] = None,
    redirect_uri: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
):
    """Completes OIDC code exchange with PKCE, verifies JWKS id_token + nonce, and issues session JWTs."""
    client_ip = request.client.host if request.client else "unknown"

    if redirect_uri and not is_safe_redirect_url(redirect_uri):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The redirect_uri is not whitelisted. Open redirect blocked.",
        )

    provider = await OIDCService.get_provider_by_slug(db, provider_slug, require_enabled=True)
    if not provider:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"SSO provider '{provider_slug}' is not configured or is disabled.",
        )

    try:
        tx = await OIDCService.consume_transaction(state, provider.slug)
    except HTTPException as exc:
        await AuditService.log_event(
            db,
            None,
            "oauth_failure",
            {"provider": provider.slug, "reason": exc.detail},
            client_ip,
            commit=True,
        )
        raise

    expected_redirect = tx["redirect_uri"]
    if redirect_uri and redirect_uri != expected_redirect:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="redirect_uri does not match the URI used to initiate OIDC login.",
        )

    discovery = await OIDCService.fetch_discovery(provider.issuer_url)
    token_json = await OIDCService.exchange_code(
        token_endpoint=str(discovery["token_endpoint"]),
        client_id=provider.client_id,
        client_secret=provider.client_secret,
        code=code,
        redirect_uri=expected_redirect,
        code_verifier=tx["code_verifier"],
    )

    id_token = token_json.get("id_token")
    claims = await OIDCService.verify_id_token(
        id_token,
        issuer=str(discovery["issuer"]),
        client_id=provider.client_id,
        jwks_uri=str(discovery["jwks_uri"]),
        expected_nonce=tx["nonce"],
        supported_algs=discovery.get("id_token_signing_alg_values_supported"),
    )

    userinfo: dict = {}
    if (not claims.get("email") or not claims.get("name")) and discovery.get("userinfo_endpoint") and token_json.get("access_token"):
        userinfo = await OIDCService.fetch_userinfo(
            str(discovery["userinfo_endpoint"]),
            str(token_json["access_token"]),
        )
        if userinfo.get("sub") and userinfo.get("sub") != claims.get("sub"):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="OIDC userinfo subject mismatch.",
            )

    merged_claims = {**userinfo, **claims}
    mapped_role = OIDCService.extract_mapped_role(merged_claims, provider)
    user = await OIDCService.upsert_federated_user(
        db,
        provider_slug=provider.slug,
        issuer=str(discovery["issuer"]),
        claims=claims,
        userinfo=userinfo,
        mapped_role=mapped_role,
        jit_provisioning=provider.jit_provisioning,
        allowed_domains=provider.email_domains or None,
    )

    await AuditService.log_event(
        db,
        user.id,
        "login",
        {
            "method": "oidc_sso",
            "provider": provider.slug,
            "issuer": str(discovery["issuer"]),
        },
        client_ip,
    )
    await db.commit()

    old_refresh = request.cookies.get("refresh_token")
    if old_refresh:
        await blacklist_token(old_refresh, settings.REFRESH_TOKEN_EXPIRE_DAYS * 24 * 3600)

    access_token = create_access_token(user.id)
    refresh_token = create_refresh_token(user.id)
    _set_refresh_cookie(response, request, refresh_token)

    await OIDCService.store_logout_context(
        user.id,
        end_session_endpoint=discovery.get("end_session_endpoint"),
        client_id=provider.client_id,
        id_token=id_token,
    )

    return Token(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        user=UserOut.model_validate(user),
        auth_method="oidc",
        sso_provider=provider.slug,
    )


@router.get("/me/identities", response_model=List[UserIdentityOut])
async def list_my_identities(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Returns federated OIDC/OAuth identities linked to the signed-in user."""
    result = await db.execute(
        select(UserIdentity)
        .where(UserIdentity.user_id == current_user.id)
        .order_by(UserIdentity.last_login_at.desc())
    )
    return result.scalars().all()


# ── Admin SSO Management Endpoints ─────────────────────────────────────────────


@admin_router.get("/providers", response_model=List[SSOProviderAdminOut])
async def admin_list_sso_providers(
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    providers = await OIDCService.list_all_providers(db)
    await AuditService.log_event(
        db, admin.id, "admin_action", {"action": "list_sso_providers"}, commit=True
    )
    return [_to_admin_out(p) for p in providers]


@admin_router.post("/providers", response_model=SSOProviderAdminOut, status_code=status.HTTP_201_CREATED)
async def admin_create_sso_provider(
    payload: SSOProviderCreate,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    try:
        canonical_issuer = validate_issuer_url(payload.issuer_url)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    existing = await db.execute(select(SSOProvider).where(SSOProvider.slug == payload.slug))
    if existing.scalars().first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"SSO provider slug '{payload.slug}' already exists.",
        )

    if payload.validate_discovery:
        await OIDCService.fetch_discovery(canonical_issuer, force_refresh=True)

    encrypted_secret = (
        encrypt_api_key(payload.client_secret.strip())
        if payload.client_secret and payload.client_secret.strip()
        else None
    )

    row = SSOProvider(
        slug=payload.slug,
        display_name=payload.display_name,
        issuer_url=canonical_issuer,
        client_id=payload.client_id,
        encrypted_client_secret=encrypted_secret,
        scopes=payload.scopes,
        email_domains=payload.email_domains,
        role_claim=payload.role_claim or "groups",
        role_mapping=payload.role_mapping,
        jit_provisioning=payload.jit_provisioning,
        is_enabled=payload.is_enabled,
        created_by=admin.id,
    )
    db.add(row)
    await db.flush()
    await AuditService.log_event(
        db,
        admin.id,
        "admin_action",
        {"action": "create_sso_provider", "slug": payload.slug, "issuer": canonical_issuer},
    )
    await db.commit()
    await db.refresh(row)
    resolved = await OIDCService.get_provider_by_slug(db, row.slug, require_enabled=False)
    assert resolved is not None
    return _to_admin_out(resolved)


@admin_router.patch("/providers/{provider_id}", response_model=SSOProviderAdminOut)
async def admin_update_sso_provider(
    provider_id: str,
    payload: SSOProviderUpdate,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    res = await db.execute(select(SSOProvider).where(SSOProvider.id == provider_id))
    row = res.scalars().first()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SSO provider not found.")

    if payload.display_name is not None:
        row.display_name = payload.display_name.strip()
    if payload.issuer_url is not None:
        try:
            row.issuer_url = validate_issuer_url(payload.issuer_url)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if payload.client_id is not None:
        row.client_id = payload.client_id.strip()
    if payload.clear_client_secret:
        row.encrypted_client_secret = None
    elif payload.client_secret is not None and payload.client_secret.strip():
        row.encrypted_client_secret = encrypt_api_key(payload.client_secret.strip())
    if payload.scopes is not None:
        row.scopes = payload.scopes
    if payload.email_domains is not None:
        row.email_domains = payload.email_domains
    if payload.role_claim is not None:
        row.role_claim = payload.role_claim.strip() or "groups"
    if payload.role_mapping is not None:
        row.role_mapping = payload.role_mapping
    if payload.jit_provisioning is not None:
        row.jit_provisioning = payload.jit_provisioning
    if payload.is_enabled is not None:
        row.is_enabled = payload.is_enabled

    await AuditService.log_event(
        db,
        admin.id,
        "admin_action",
        {"action": "update_sso_provider", "provider_id": provider_id, "slug": row.slug},
    )
    await db.commit()
    await db.refresh(row)
    resolved = await OIDCService.get_provider_by_slug(db, row.slug, require_enabled=False)
    assert resolved is not None
    return _to_admin_out(resolved)


@admin_router.delete("/providers/{provider_id}")
async def admin_delete_sso_provider(
    provider_id: str,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    res = await db.execute(select(SSOProvider).where(SSOProvider.id == provider_id))
    row = res.scalars().first()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SSO provider not found.")
    slug = row.slug
    await db.delete(row)
    await AuditService.log_event(
        db,
        admin.id,
        "admin_action",
        {"action": "delete_sso_provider", "provider_id": provider_id, "slug": slug},
    )
    await db.commit()
    return {"detail": f"SSO provider '{slug}' deleted."}


@admin_router.post("/providers/{provider_id}/test", response_model=SSOProviderTestOut)
async def admin_test_sso_provider(
    provider_id: str,
    db: AsyncSession = Depends(get_db),
    admin: User = Depends(require_admin),
):
    if provider_id == "env-oidc":
        prov = await OIDCService.get_provider_by_slug(
            db, settings.OIDC_PROVIDER_SLUG or "sso", require_enabled=False
        )
    else:
        res = await db.execute(select(SSOProvider).where(SSOProvider.id == provider_id))
        row = res.scalars().first()
        prov = (
            await OIDCService.get_provider_by_slug(db, row.slug, require_enabled=False)
            if row
            else None
        )

    if not prov:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="SSO provider not found.")

    try:
        discovery = await OIDCService.fetch_discovery(prov.issuer_url, force_refresh=True)
        jwks = await OIDCService.fetch_jwks(str(discovery["jwks_uri"]), force_refresh=True)
        return SSOProviderTestOut(
            ok=True,
            issuer=str(discovery["issuer"]),
            authorization_endpoint=discovery.get("authorization_endpoint"),
            token_endpoint=discovery.get("token_endpoint"),
            jwks_uri=discovery.get("jwks_uri"),
            end_session_endpoint=discovery.get("end_session_endpoint"),
            jwks_key_count=len(jwks.get("keys", [])),
            supported_algorithms=list(discovery.get("id_token_signing_alg_values_supported") or []),
        )
    except HTTPException as exc:
        return SSOProviderTestOut(
            ok=False,
            issuer=prov.issuer_url,
            error=str(exc.detail),
        )
