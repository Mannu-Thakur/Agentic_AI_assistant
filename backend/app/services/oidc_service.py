"""
app/services/oidc_service.py — OpenID Connect (OIDC) & Enterprise SSO service.

Implements the OIDC Authorization Code Flow with PKCE (S256):
  • OIDC Discovery (.well-known/openid-configuration) with Redis/memory caching
  • JWKS public-key retrieval with key-rotation refresh
  • Strict asymmetric id_token verification (RS256/ES256/PS256, iss, aud, exp, nonce, azp)
  • Confidential PKCE code_verifier + nonce transaction state bound to signed state JWT
  • Email-domain SSO discovery & multi-IdP resolution (DB + .env fallback)
  • Immutable (issuer, subject) identity linking, verified-email protection, JIT provisioning,
    and IdP group/role -> local RBAC role mapping
  • RP-Initiated Single Logout (end_session_endpoint) helper
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import logging
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx
from fastapi import HTTPException, status
from jose import JWTError, jwt
from sqlalchemy import and_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core.config import settings
from app.core.redis_client import cache_delete, cache_get, cache_set
from app.core.security import (
    blacklist_token,
    decrypt_api_key,
    encrypt_api_key,
    is_token_blacklisted,
)
from app.models.sso import SSOProvider, UserIdentity
from app.models.user import User, UserPreference
from app.services.auth_service import AuthService
from app.tools.network_safety import UnsafeOutboundUrl, normalise_outbound_url

logger = logging.getLogger("app.services.oidc")

ALLOWED_ID_TOKEN_ALGS = {
    "RS256",
    "RS384",
    "RS512",
    "ES256",
    "ES384",
    "ES512",
    "PS256",
    "PS384",
    "PS512",
}
_DISCOVERY_TTL_SECONDS = 3600
_JWKS_TTL_SECONDS = 1800
_TX_TTL_SECONDS = 600
_LOCAL_DEV_HOSTS = {"localhost", "127.0.0.1", "keycloak", "host.docker.internal"}


@dataclass
class ResolvedSSOProvider:
    id: str
    slug: str
    display_name: str
    issuer_url: str
    client_id: str
    client_secret: Optional[str]
    scopes: str
    email_domains: List[str] = field(default_factory=list)
    role_claim: str = "groups"
    role_mapping: Dict[str, str] = field(default_factory=dict)
    jit_provisioning: bool = True
    is_enabled: bool = True
    source: str = "database"
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


def _is_dev_local_issuer(parsed) -> bool:
    if settings.ENVIRONMENT != "development" or not settings.ALLOW_INSECURE_OIDC_IN_DEVELOPMENT:
        return False
    host = (parsed.hostname or "").rstrip(".").lower()
    if host in _LOCAL_DEV_HOSTS:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or ip.is_private
    except ValueError:
        return host.endswith(".local")


def validate_issuer_url(issuer_url: str) -> str:
    """Validate and canonicalize an OIDC issuer URL (SSRF-safe outside local dev)."""
    raw = (issuer_url or "").strip()
    if not raw:
        raise ValueError("OIDC issuer_url is required.")
    parsed = urlsplit(raw)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("OIDC issuer_url must be a valid http(s) URL.")
    if parsed.username or parsed.password:
        raise ValueError("OIDC issuer_url must not contain embedded credentials.")

    host = (parsed.hostname or "").rstrip(".").lower()
    # Always block cloud instance metadata endpoints even in development.
    if host in {"169.254.169.254", "metadata.google.internal", "metadata"}:
        raise ValueError("Metadata service addresses are not allowed as OIDC issuers.")

    if _is_dev_local_issuer(parsed):
        path = (parsed.path or "").rstrip("/")
        return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))

    allow_http = settings.ENVIRONMENT == "development" and settings.ALLOW_INSECURE_OIDC_IN_DEVELOPMENT
    try:
        canonical = normalise_outbound_url(raw, allow_http=allow_http)
    except UnsafeOutboundUrl as exc:
        raise ValueError(str(exc)) from exc
    return canonical.rstrip("/")


def _env_provider_to_resolved() -> Optional[ResolvedSSOProvider]:
    if not (settings.OIDC_ISSUER_URL and settings.OIDC_CLIENT_ID):
        return None
    role_mapping: Dict[str, str] = {}
    for g in settings.OIDC_ADMIN_GROUPS:
        role_mapping[g] = "admin"
    for g in settings.OIDC_MODERATOR_GROUPS:
        role_mapping.setdefault(g, "moderator")

    return ResolvedSSOProvider(
        id="env-oidc",
        slug=(settings.OIDC_PROVIDER_SLUG or "sso").strip().lower(),
        display_name=(settings.OIDC_PROVIDER_NAME or "Enterprise SSO").strip(),
        issuer_url=settings.OIDC_ISSUER_URL.strip().rstrip("/"),
        client_id=settings.OIDC_CLIENT_ID.strip(),
        client_secret=settings.OIDC_CLIENT_SECRET,
        scopes=settings.OIDC_SCOPES or "openid profile email",
        email_domains=[d.strip().lower().lstrip("@") for d in settings.OIDC_ALLOWED_EMAIL_DOMAINS if d.strip()],
        role_claim=settings.OIDC_ROLE_CLAIM or "groups",
        role_mapping=role_mapping,
        jit_provisioning=bool(settings.OIDC_AUTO_PROVISION),
        is_enabled=True,
        source="env",
    )


def _db_provider_to_resolved(row: SSOProvider) -> ResolvedSSOProvider:
    secret: Optional[str] = None
    if row.encrypted_client_secret:
        try:
            secret = decrypt_api_key(row.encrypted_client_secret)
        except Exception as exc:
            logger.error("Failed to decrypt OIDC client secret for provider %s: %s", row.slug, exc)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Stored SSO provider secret could not be decrypted.",
            )
    return ResolvedSSOProvider(
        id=row.id,
        slug=row.slug,
        display_name=row.display_name,
        issuer_url=row.issuer_url.rstrip("/"),
        client_id=row.client_id,
        client_secret=secret,
        scopes=row.scopes or "openid profile email",
        email_domains=list(row.email_domains or []),
        role_claim=row.role_claim or "groups",
        role_mapping=dict(row.role_mapping or {}),
        jit_provisioning=bool(row.jit_provisioning),
        is_enabled=bool(row.is_enabled),
        source="database",
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class OIDCService:
    """Service encapsulating OIDC discovery, token verification, PKCE, and SSO provisioning."""

    @staticmethod
    async def list_enabled_providers(db: AsyncSession) -> List[ResolvedSSOProvider]:
        result = await db.execute(
            select(SSOProvider).where(SSOProvider.is_enabled.is_(True)).order_by(SSOProvider.display_name.asc())
        )
        providers = [_db_provider_to_resolved(row) for row in result.scalars().all()]
        seen_slugs = {p.slug for p in providers}
        env_prov = _env_provider_to_resolved()
        if env_prov and env_prov.slug not in seen_slugs:
            providers.append(env_prov)
        return providers

    @staticmethod
    async def list_all_providers(db: AsyncSession) -> List[ResolvedSSOProvider]:
        result = await db.execute(select(SSOProvider).order_by(SSOProvider.created_at.desc()))
        providers = [_db_provider_to_resolved(row) for row in result.scalars().all()]
        seen_slugs = {p.slug for p in providers}
        env_prov = _env_provider_to_resolved()
        if env_prov and env_prov.slug not in seen_slugs:
            providers.append(env_prov)
        return providers

    @staticmethod
    async def get_provider_by_slug(
        db: AsyncSession, slug: str, *, require_enabled: bool = True
    ) -> Optional[ResolvedSSOProvider]:
        clean_slug = (slug or "").strip().lower()
        result = await db.execute(select(SSOProvider).where(SSOProvider.slug == clean_slug))
        row = result.scalars().first()
        if row:
            if require_enabled and not row.is_enabled:
                return None
            return _db_provider_to_resolved(row)

        env_prov = _env_provider_to_resolved()
        if env_prov and env_prov.slug == clean_slug:
            return env_prov
        return None

    @staticmethod
    async def discover_provider_by_email(
        db: AsyncSession, email: str
    ) -> Optional[ResolvedSSOProvider]:
        if "@" not in (email or ""):
            return None
        domain = email.strip().lower().split("@", 1)[1]
        providers = await OIDCService.list_enabled_providers(db)
        for prov in providers:
            normalized_domains = {d.strip().lower().lstrip("@") for d in prov.email_domains}
            if domain in normalized_domains:
                return prov
        return None

    @staticmethod
    async def fetch_discovery(
        issuer_url: str, *, force_refresh: bool = False
    ) -> Dict[str, Any]:
        canonical_issuer = validate_issuer_url(issuer_url)
        cache_key = f"oidc:discovery:{hashlib.sha256(canonical_issuer.encode()).hexdigest()}"

        if not force_refresh:
            cached = await cache_get(cache_key)
            if isinstance(cached, dict) and cached.get("jwks_uri"):
                return cached

        discovery_url = f"{canonical_issuer}/.well-known/openid-configuration"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                res = await client.get(discovery_url, headers={"Accept": "application/json"})
        except httpx.TimeoutException as exc:
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail="OIDC discovery endpoint timed out.",
            ) from exc
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Could not connect to OIDC discovery endpoint: {exc}",
            ) from exc

        if res.status_code != 200:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"OIDC discovery failed with status {res.status_code}.",
            )

        doc = res.json()
        required = ("issuer", "authorization_endpoint", "token_endpoint", "jwks_uri")
        missing = [field for field in required if not doc.get(field)]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"OIDC discovery metadata missing required fields: {', '.join(missing)}",
            )

        discovered_issuer = str(doc["issuer"]).rstrip("/")
        if discovered_issuer != canonical_issuer.rstrip("/"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"OIDC issuer mismatch: discovery returned {doc['issuer']!r}, "
                    f"expected {canonical_issuer!r}."
                ),
            )

        await cache_set(cache_key, doc, ttl_seconds=_DISCOVERY_TTL_SECONDS)
        return doc

    @staticmethod
    async def fetch_jwks(jwks_uri: str, *, force_refresh: bool = False) -> Dict[str, Any]:
        validate_issuer_url(jwks_uri)
        cache_key = f"oidc:jwks:{hashlib.sha256(jwks_uri.encode()).hexdigest()}"

        if not force_refresh:
            cached = await cache_get(cache_key)
            if isinstance(cached, dict) and isinstance(cached.get("keys"), list):
                return cached

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                res = await client.get(jwks_uri, headers={"Accept": "application/json"})
        except httpx.TimeoutException as exc:
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail="OIDC JWKS endpoint timed out.",
            ) from exc
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Could not fetch OIDC JWKS keys: {exc}",
            ) from exc

        if res.status_code != 200:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"OIDC JWKS fetch failed with status {res.status_code}.",
            )

        jwks = res.json()
        if not isinstance(jwks, dict) or not isinstance(jwks.get("keys"), list):
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Invalid JWKS response from OIDC provider.",
            )

        await cache_set(cache_key, jwks, ttl_seconds=_JWKS_TTL_SECONDS)
        return jwks

    @staticmethod
    def generate_pkce_pair() -> Tuple[str, str]:
        """Generate RFC 7636 PKCE (code_verifier, S256 code_challenge)."""
        code_verifier = secrets.token_urlsafe(64)
        digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
        code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        return code_verifier, code_challenge

    @staticmethod
    async def create_transaction(
        provider_slug: str, redirect_uri: str
    ) -> Tuple[str, str, str]:
        """Create signed OIDC state JWT plus confidential PKCE/nonce transaction."""
        jti = secrets.token_urlsafe(24)
        nonce = secrets.token_urlsafe(32)
        code_verifier, code_challenge = OIDCService.generate_pkce_pair()

        now = datetime.now(timezone.utc)
        state_payload = {
            "sub": jti,
            "type": "oidc_state",
            "provider": provider_slug,
            "exp": now + timedelta(seconds=_TX_TTL_SECONDS),
            "iss": settings.JWT_ISSUER,
        }
        state = jwt.encode(state_payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)

        tx_data = {
            "provider_slug": provider_slug,
            "nonce": nonce,
            "code_verifier": code_verifier,
            "redirect_uri": redirect_uri,
        }
        await cache_set(f"oidc:tx:{jti}", tx_data, ttl_seconds=_TX_TTL_SECONDS)
        return state, nonce, code_challenge

    @staticmethod
    async def consume_transaction(
        state: Optional[str], expected_provider_slug: str
    ) -> Dict[str, str]:
        """Verify signed state JWT, enforce single-use, and pop server-side PKCE/nonce state."""
        if not state or not isinstance(state, str):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Missing OIDC state parameter. Possible CSRF attempt.",
            )
        try:
            payload = jwt.decode(
                state,
                settings.SECRET_KEY,
                algorithms=[settings.ALGORITHM],
                issuer=settings.JWT_ISSUER,
                options={"verify_aud": False},
            )
        except JWTError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid or expired OIDC state parameter.",
            ) from exc

        if payload.get("type") != "oidc_state" or payload.get("provider") != expected_provider_slug:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="OIDC state provider mismatch.",
            )

        jti = payload.get("sub")
        if not jti:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Malformed OIDC state token.",
            )

        used_marker = f"oidc_tx_used:{jti}"
        if await is_token_blacklisted(used_marker):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="OIDC state token has already been used.",
            )
        await blacklist_token(used_marker, _TX_TTL_SECONDS)

        tx = await cache_get(f"oidc:tx:{jti}")
        await cache_delete(f"oidc:tx:{jti}")
        if not isinstance(tx, dict) or tx.get("provider_slug") != expected_provider_slug:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="OIDC login transaction expired or not found. Please try signing in again.",
            )
        return tx

    @staticmethod
    def _select_jwk(keys: List[Dict[str, Any]], kid: Optional[str], alg: str) -> Optional[Dict[str, Any]]:
        candidates = [
            k for k in keys
            if isinstance(k, dict) and k.get("use", "sig") == "sig"
        ]
        if kid:
            for key in candidates:
                if key.get("kid") == kid:
                    return key
            return None
        for key in candidates:
            key_alg = key.get("alg")
            if not key_alg or key_alg == alg:
                return key
        return candidates[0] if len(candidates) == 1 else None

    @staticmethod
    async def verify_id_token(
        id_token: str,
        *,
        issuer: str,
        client_id: str,
        jwks_uri: str,
        expected_nonce: Optional[str],
        supported_algs: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Cryptographically verify an OIDC ID Token against the IdP's JWKS."""
        if not id_token or not isinstance(id_token, str):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Identity Provider did not return an id_token.",
            )

        try:
            header = jwt.get_unverified_header(id_token)
        except JWTError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Malformed OIDC id_token header.",
            ) from exc

        alg = header.get("alg")
        if not alg or alg not in ALLOWED_ID_TOKEN_ALGS:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Unsupported or insecure id_token signing algorithm: {alg!r}.",
            )
        if supported_algs and alg not in supported_algs:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"id_token algorithm {alg!r} is not advertised by this OIDC provider.",
            )

        kid = header.get("kid")
        jwks = await OIDCService.fetch_jwks(jwks_uri, force_refresh=False)
        jwk_key = OIDCService._select_jwk(jwks.get("keys", []), kid, alg)
        if jwk_key is None:
            # Refresh once to handle IdP signing key rotation.
            jwks = await OIDCService.fetch_jwks(jwks_uri, force_refresh=True)
            jwk_key = OIDCService._select_jwk(jwks.get("keys", []), kid, alg)

        if jwk_key is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="No matching signing key found in OIDC JWKS.",
            )

        try:
            claims = jwt.decode(
                id_token,
                jwk_key,
                algorithms=[alg],
                issuer=issuer,
                audience=client_id,
                options={
                    "require_exp": True,
                    "require_iat": True,
                    "require_sub": True,
                    "verify_at_hash": False,
                },
            )
        except JWTError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"OIDC id_token verification failed: {exc}",
            ) from exc

        if expected_nonce is not None:
            token_nonce = claims.get("nonce")
            if not isinstance(token_nonce, str) or not hmac.compare_digest(token_nonce, expected_nonce):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="OIDC id_token nonce mismatch. Possible replay attack.",
                )

        aud_claim = claims.get("aud")
        if isinstance(aud_claim, list) and len(aud_claim) > 1:
            if claims.get("azp") != client_id:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="OIDC id_token authorized party (azp) mismatch.",
                )

        if not claims.get("sub"):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="OIDC id_token missing subject (sub) claim.",
            )

        return claims

    @staticmethod
    def extract_mapped_role(claims: Dict[str, Any], provider: ResolvedSSOProvider) -> Optional[str]:
        """Resolve local RBAC role ('admin' | 'moderator' | 'user') from OIDC claims."""
        if not provider.role_mapping:
            return None

        raw_val: Any = claims
        for part in (provider.role_claim or "groups").split("."):
            if isinstance(raw_val, dict):
                raw_val = raw_val.get(part)
            else:
                raw_val = None
                break

        if raw_val is None:
            return None
        if isinstance(raw_val, str):
            claim_values = [raw_val]
        elif isinstance(raw_val, list):
            claim_values = [str(item) for item in raw_val]
        else:
            return None

        priority = {"admin": 3, "moderator": 2, "user": 1}
        matched_role: Optional[str] = None
        for val in claim_values:
            mapped = provider.role_mapping.get(val) or provider.role_mapping.get(val.lower())
            if mapped in priority:
                if matched_role is None or priority[mapped] > priority[matched_role]:
                    matched_role = mapped
        return matched_role

    @staticmethod
    async def exchange_code(
        *,
        token_endpoint: str,
        client_id: str,
        client_secret: Optional[str],
        code: str,
        redirect_uri: str,
        code_verifier: Optional[str],
    ) -> Dict[str, Any]:
        validate_issuer_url(token_endpoint)
        form_data: Dict[str, str] = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
        }
        if client_secret:
            form_data["client_secret"] = client_secret
        if code_verifier:
            form_data["code_verifier"] = code_verifier

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                res = await client.post(
                    token_endpoint,
                    data=form_data,
                    headers={"Accept": "application/json"},
                )
        except httpx.TimeoutException as exc:
            raise HTTPException(
                status_code=status.HTTP_504_GATEWAY_TIMEOUT,
                detail="OIDC token endpoint timed out.",
            ) from exc
        except httpx.RequestError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Could not connect to OIDC token endpoint: {exc}",
            ) from exc

        if res.status_code != 200:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"OIDC authorization code exchange failed: {res.text}",
            )
        return res.json()

    @staticmethod
    async def fetch_userinfo(userinfo_endpoint: str, access_token: str) -> Dict[str, Any]:
        validate_issuer_url(userinfo_endpoint)
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                res = await client.get(
                    userinfo_endpoint,
                    headers={
                        "Authorization": f"Bearer {access_token}",
                        "Accept": "application/json",
                    },
                )
        except httpx.RequestError:
            return {}
        if res.status_code != 200:
            return {}
        data = res.json()
        return data if isinstance(data, dict) else {}

    @staticmethod
    async def upsert_federated_user(
        db: AsyncSession,
        *,
        provider_slug: str,
        issuer: str,
        claims: Dict[str, Any],
        userinfo: Optional[Dict[str, Any]] = None,
        mapped_role: Optional[str] = None,
        jit_provisioning: bool = True,
        allowed_domains: Optional[List[str]] = None,
    ) -> User:
        """Resolve user by immutable (issuer, sub), or safely link/JIT-provision via verified email."""
        subject = str(claims["sub"])
        merged = {**(userinfo or {}), **claims}

        email = merged.get("email")
        email_verified = merged.get("email_verified")
        name = merged.get("name") or merged.get("preferred_username")
        avatar_url = merged.get("picture")

        if allowed_domains and email and "@" in email:
            domain = email.strip().lower().split("@", 1)[1]
            normalized_allowed = {d.strip().lower().lstrip("@") for d in allowed_domains}
            if domain not in normalized_allowed:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Email domain '{domain}' is not authorized for this SSO provider.",
                )

        # 1. Authoritative lookup by immutable (issuer, sub)
        ident_res = await db.execute(
            select(UserIdentity).where(
                and_(UserIdentity.issuer == issuer, UserIdentity.subject == subject)
            )
        )
        identity = ident_res.scalars().first()

        if identity:
            user = await AuthService.get_user_by_id(db, identity.user_id)
            if not user:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Linked user account no longer exists.",
                )
            if not user.is_active:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="This account has been deactivated.",
                )
            identity.last_login_at = datetime.now(timezone.utc)
            if email:
                identity.email_at_idp = email
            if name and user.full_name != name:
                user.full_name = name
            if avatar_url and user.avatar_url != avatar_url:
                user.avatar_url = avatar_url
            if mapped_role and user.role != mapped_role:
                user.role = mapped_role
            await db.commit()
            await db.refresh(user)
            return user

        # 2. First time seeing this (issuer, sub) — require email + verified email before linking/creating
        if not email:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="OIDC Identity Provider did not provide an email claim.",
            )
        if email_verified is not True:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="OIDC account email is not verified by the Identity Provider.",
            )

        user = await AuthService.get_user_by_email(db, email)
        if user:
            if not user.is_active:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="This account has been deactivated.",
                )
            if name and not user.full_name:
                user.full_name = name
            if avatar_url and not user.avatar_url:
                user.avatar_url = avatar_url
            if mapped_role:
                user.role = mapped_role
            identity = UserIdentity(
                user_id=user.id,
                provider_slug=provider_slug,
                issuer=issuer,
                subject=subject,
                email_at_idp=email,
            )
            db.add(identity)
            await db.commit()
            await db.refresh(user)
            return user

        if not jit_provisioning:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Just-in-time provisioning is disabled for this SSO provider. Contact an administrator.",
            )

        # 3. Race-safe JIT user + preference + federated identity creation
        try:
            user = User(
                email=email,
                full_name=name,
                avatar_url=avatar_url,
                role=mapped_role or "user",
            )
            db.add(user)
            await db.flush()
            db.add(UserPreference(user_id=user.id))
            db.add(
                UserIdentity(
                    user_id=user.id,
                    provider_slug=provider_slug,
                    issuer=issuer,
                    subject=subject,
                    email_at_idp=email,
                )
            )
            await db.commit()
            await db.refresh(user)
            return user
        except Exception:
            await db.rollback()
            user = await AuthService.get_user_by_email(db, email)
            if not user:
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail="Failed to provision SSO user account.",
                )
            return user

    @staticmethod
    async def store_logout_context(
        user_id: str,
        *,
        end_session_endpoint: Optional[str],
        client_id: str,
        id_token: Optional[str],
    ) -> None:
        if not end_session_endpoint:
            return
        ttl = settings.REFRESH_TOKEN_EXPIRE_DAYS * 24 * 3600
        payload = {
            "end_session_endpoint": end_session_endpoint,
            "client_id": client_id,
            "encrypted_id_token": encrypt_api_key(id_token) if id_token else None,
        }
        await cache_set(f"oidc:logout:{user_id}", payload, ttl_seconds=ttl)

    @staticmethod
    async def consume_logout_url(
        user_id: str, post_logout_redirect_uri: Optional[str] = None
    ) -> Optional[str]:
        ctx = await cache_get(f"oidc:logout:{user_id}")
        await cache_delete(f"oidc:logout:{user_id}")
        if not isinstance(ctx, dict) or not ctx.get("end_session_endpoint"):
            return None

        params: Dict[str, str] = {"client_id": ctx["client_id"]}
        enc_hint = ctx.get("encrypted_id_token")
        if enc_hint:
            try:
                params["id_token_hint"] = decrypt_api_key(enc_hint)
            except Exception:
                pass
        if post_logout_redirect_uri:
            params["post_logout_redirect_uri"] = post_logout_redirect_uri

        endpoint = str(ctx["end_session_endpoint"])
        sep = "&" if "?" in endpoint else "?"
        return f"{endpoint}{sep}{urlencode(params)}"
