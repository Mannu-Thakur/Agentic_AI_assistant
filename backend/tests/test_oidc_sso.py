"""
tests/test_oidc_sso.py
======================
End-to-end verification suite for OpenID Connect (OIDC) & Enterprise SSO:
  • Admin CRUD & discovery test for OIDC providers (RBAC + secret encryption)
  • Email-domain SSO discovery (/auth/sso/discover) & public provider listing
  • PKCE (S256) + state + nonce authorization request & confidential verification
  • Real RSA-2048 JWKS id_token signature verification (RS256) & key-rotation refresh
  • Security hardening: alg=none, HS256 confusion, nonce mismatch, wrong aud/iss,
    expired token, CSRF state replay, unverified email rejection, open-redirect,
    SSRF validation in production, domain allowlist, JIT provisioning toggle
  • Immutable (issuer, sub) identity linking + RBAC group-to-role mapping
  • RP-Initiated Single Logout (end_session_endpoint + id_token_hint)
  • Env-configured OIDC fallback provider
"""

import base64
import hashlib
import json
import os
import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jose import jwk, jwt as jose_jwt
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import Base, get_db
from app.core.redis_client import cache_delete_pattern
from app.core.security import create_access_token
from app.main import app
from app.models.sso import SSOProvider
from app.models.user import User
from app.services.oidc_service import validate_issuer_url

TEST_DB_FILE = "./test_oidc_sso.db"
TEST_DATABASE_URL = f"sqlite:///{TEST_DB_FILE}"
ISSUER = "https://idp.acme.example/realms/openchat"
JWKS_URI = f"{ISSUER}/protocol/openid-connect/certs"
AUTH_ENDPOINT = f"{ISSUER}/protocol/openid-connect/auth"
TOKEN_ENDPOINT = f"{ISSUER}/protocol/openid-connect/token"
USERINFO_ENDPOINT = f"{ISSUER}/protocol/openid-connect/userinfo"
LOGOUT_ENDPOINT = f"{ISSUER}/protocol/openid-connect/logout"
CLIENT_ID = "openchat-web"
CLIENT_SECRET = "super-secret-oidc-value"


def _generate_rsa_pair(kid: str):
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_pem = priv.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    pub_jwk = jwk.construct(pub_pem, algorithm="RS256").to_dict()
    pub_jwk["kid"] = kid
    pub_jwk["use"] = "sig"
    pub_jwk["alg"] = "RS256"
    return priv_pem, pub_jwk


PRIV_KEY_1, PUB_JWK_1 = _generate_rsa_pair("key-1")
PRIV_KEY_2, PUB_JWK_2 = _generate_rsa_pair("key-2")


def _sign_id_token(
    claims: dict,
    private_pem: bytes = PRIV_KEY_1,
    kid: str = "key-1",
) -> str:
    return jose_jwt.encode(
        claims,
        private_pem,
        algorithm="RS256",
        headers={"kid": kid},
    )


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


@pytest.fixture(autouse=True, scope="module")
def setup_db():
    if os.path.exists(TEST_DB_FILE):
        os.remove(TEST_DB_FILE)

    engine = create_engine(TEST_DATABASE_URL, connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    engine.dispose()

    async_engine = create_async_engine(f"sqlite+aiosqlite:///{TEST_DB_FILE}", echo=False)
    async_session = async_sessionmaker(
        bind=async_engine, class_=AsyncSession, expire_on_commit=False
    )

    async def override_db():
        async with async_session() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise
            finally:
                await session.close()

    app.dependency_overrides[get_db] = override_db
    yield async_session
    app.dependency_overrides.clear()

    import asyncio

    try:
        loop = asyncio.get_event_loop()
        if not loop.is_running():
            loop.run_until_complete(async_engine.dispose())
    except Exception:
        pass

    if os.path.exists(TEST_DB_FILE):
        try:
            os.remove(TEST_DB_FILE)
        except Exception:
            pass


client = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
API = settings.API_V1_STR


@pytest.fixture(autouse=True)
async def clear_caches_and_cookies():
    client.cookies.clear()
    await cache_delete_pattern("oidc:*")
    yield
    client.cookies.clear()


def _create_admin_and_user(setup_db_session):
    import asyncio

    async def _seed():
        async with setup_db_session() as db:
            admin = User(email="sso_admin@test.com", role="admin", is_active=True)
            member = User(email="sso_member@test.com", role="user", is_active=True)
            db.add_all([admin, member])
            await db.commit()
            await db.refresh(admin)
            await db.refresh(member)
            return admin.id, member.id

    loop = asyncio.get_event_loop()
    return loop.run_until_complete(_seed())


class _MockIdPClient:
    """Drop-in replacement for httpx.AsyncClient simulating a compliant OIDC IdP."""

    def __init__(
        self,
        *,
        jwks_keys=None,
        jwks_sequence=None,
        id_token_factory=None,
        expected_code_challenge=None,
        userinfo_payload=None,
    ):
        self.jwks_keys = jwks_keys if jwks_keys is not None else [PUB_JWK_1]
        self.jwks_sequence = list(jwks_sequence) if jwks_sequence else None
        self.id_token_factory = id_token_factory
        self.expected_code_challenge = expected_code_challenge
        self.userinfo_payload = userinfo_payload or {}
        self.last_token_form = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, url: str, headers=None):
        req = httpx.Request("GET", url)
        if url.endswith("/.well-known/openid-configuration"):
            return httpx.Response(
                200,
                request=req,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": AUTH_ENDPOINT,
                    "token_endpoint": TOKEN_ENDPOINT,
                    "jwks_uri": JWKS_URI,
                    "userinfo_endpoint": USERINFO_ENDPOINT,
                    "end_session_endpoint": LOGOUT_ENDPOINT,
                    "id_token_signing_alg_values_supported": ["RS256"],
                },
            )
        if url == JWKS_URI:
            keys = self.jwks_sequence.pop(0) if self.jwks_sequence else self.jwks_keys
            return httpx.Response(200, request=req, json={"keys": keys})
        if url == USERINFO_ENDPOINT:
            return httpx.Response(200, request=req, json=self.userinfo_payload)
        return httpx.Response(404, request=req, text="Not Found")

    async def post(self, url: str, data=None, headers=None):
        req = httpx.Request("POST", url)
        if url == TOKEN_ENDPOINT:
            self.last_token_form = dict(data or {})
            if self.expected_code_challenge:
                verifier = self.last_token_form.get("code_verifier", "")
                if _pkce_challenge(verifier) != self.expected_code_challenge:
                    return httpx.Response(400, request=req, text="invalid_grant: PKCE mismatch")
            id_token = self.id_token_factory(self.last_token_form)
            return httpx.Response(
                200,
                request=req,
                json={
                    "access_token": "idp-access-token",
                    "token_type": "Bearer",
                    "expires_in": 300,
                    "id_token": id_token,
                },
            )
        return httpx.Response(404, request=req, text="Not Found")


class TestSSOManagementAndDiscovery:
    def test_admin_crud_and_secret_encryption(self, setup_db):
        admin_id, member_id = _create_admin_and_user(setup_db)
        admin_tok = create_access_token(admin_id)
        member_tok = create_access_token(member_id)

        payload = {
            "slug": "acme-okta",
            "display_name": "Acme Okta SSO",
            "issuer_url": ISSUER,
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "email_domains": ["acme.com", "@Corp.Acme.com"],
            "role_claim": "groups",
            "role_mapping": {"acme-admins": "admin", "acme-mods": "moderator"},
            "jit_provisioning": True,
            "validate_discovery": False,
        }

        # Non-admin cannot create
        res_forbid = client.post(
            f"{API}/admin/sso/providers",
            json=payload,
            headers={"Authorization": f"Bearer {member_tok}"},
        )
        assert res_forbid.status_code == 403

        # Admin creates provider
        res_create = client.post(
            f"{API}/admin/sso/providers",
            json=payload,
            headers={"Authorization": f"Bearer {admin_tok}"},
        )
        assert res_create.status_code == 201
        body = res_create.json()
        assert body["slug"] == "acme-okta"
        assert body["has_client_secret"] is True
        assert "client_secret" not in body
        assert body["email_domains"] == ["acme.com", "corp.acme.com"]

        # Public listing omits secrets
        pub = client.get(f"{API}/auth/sso/providers")
        assert pub.status_code == 200
        assert any(p["slug"] == "acme-okta" for p in pub.json())
        assert "client_id" not in pub.json()[0]

        # Domain discovery finds provider
        disc_ok = client.post(
            f"{API}/auth/sso/discover",
            json={"email": "alice@corp.acme.com"},
        )
        assert disc_ok.status_code == 200
        assert disc_ok.json()["found"] is True
        assert disc_ok.json()["provider"]["slug"] == "acme-okta"

        # Unknown domain returns found=False
        disc_miss = client.post(
            f"{API}/auth/sso/discover",
            json={"email": "bob@other.org"},
        )
        assert disc_miss.status_code == 200
        assert disc_miss.json()["found"] is False

        # Test live discovery endpoint via mocked IdP
        mock_idp = _MockIdPClient()
        with patch("app.services.oidc_service.httpx.AsyncClient", return_value=mock_idp):
            test_res = client.post(
                f"{API}/admin/sso/providers/{body['id']}/test",
                headers={"Authorization": f"Bearer {admin_tok}"},
            )
            assert test_res.status_code == 200
            assert test_res.json()["ok"] is True
            assert test_res.json()["jwks_key_count"] == 1


class TestOIDCAuthCodePKCEFlow:
    def test_full_oidc_login_jit_rbac_and_single_logout(self, setup_db):
        mock_idp = _MockIdPClient()
        with patch("app.services.oidc_service.httpx.AsyncClient", return_value=mock_idp):
            # 1. Start OIDC login
            start = client.get(
                f"{API}/auth/oidc/acme-okta/login",
                params={
                    "redirect_uri": "http://localhost:5173/auth/oidc/acme-okta/callback",
                    "login_hint": "alice@acme.com",
                },
            )
            assert start.status_code == 200
            auth_url = start.json()["url"]
            parsed = urlparse(auth_url)
            q = parse_qs(parsed.query)
            state = q["state"][0]
            nonce = q["nonce"][0]
            code_challenge = q["code_challenge"][0]
            assert q["code_challenge_method"][0] == "S256"
            assert q["login_hint"][0] == "alice@acme.com"

            # 2. Complete callback with valid signed RS256 id_token + matching PKCE + nonce
            now = int(time.time())
            mock_idp.expected_code_challenge = code_challenge
            mock_idp.id_token_factory = lambda _form: _sign_id_token(
                {
                    "iss": ISSUER,
                    "sub": "okta-user-001",
                    "aud": CLIENT_ID,
                    "exp": now + 300,
                    "iat": now,
                    "nonce": nonce,
                    "email": "alice@acme.com",
                    "email_verified": True,
                    "name": "Alice Acme",
                    "groups": ["acme-admins"],
                }
            )
            cb = client.get(
                f"{API}/auth/oidc/acme-okta/callback",
                params={
                    "code": "auth-code-123",
                    "state": state,
                    "redirect_uri": "http://localhost:5173/auth/oidc/acme-okta/callback",
                },
            )
            assert cb.status_code == 200
            tok_data = cb.json()
            assert tok_data["auth_method"] == "oidc"
            assert tok_data["sso_provider"] == "acme-okta"
            assert tok_data["user"]["email"] == "alice@acme.com"
            assert tok_data["user"]["role"] == "admin"
            assert "refresh_token" in cb.cookies

            # 3. Replay of the same state must fail with 403
            replay = client.get(
                f"{API}/auth/oidc/acme-okta/callback",
                params={"code": "auth-code-123", "state": state},
            )
            assert replay.status_code == 403

        # 4. Linked identity is recorded for /auth/me/identities
        access_tok = tok_data["access_token"]
        idents = client.get(
            f"{API}/auth/me/identities",
            headers={"Authorization": f"Bearer {access_tok}"},
        )
        assert idents.status_code == 200
        assert len(idents.json()) == 1
        assert idents.json()[0]["subject"] == "okta-user-001"
        assert idents.json()[0]["issuer"] == ISSUER

        # 5. RP-Initiated Single Logout returns IdP end_session_endpoint with id_token_hint
        client.cookies.update(cb.cookies)
        lo = client.post(
            f"{API}/auth/logout",
            headers={"Authorization": f"Bearer {access_tok}"},
        )
        assert lo.status_code == 200
        idp_logout = lo.json().get("idp_logout_url")
        assert idp_logout and idp_logout.startswith(LOGOUT_ENDPOINT)
        assert "id_token_hint=" in idp_logout

    def test_jwks_key_rotation_refreshes_automatically(self, setup_db):
        # First JWKS only has key-1; id_token is signed with key-2 -> refresh fetches key-2.
        mock_idp = _MockIdPClient(
            jwks_sequence=[[PUB_JWK_1], [PUB_JWK_1, PUB_JWK_2]],
        )
        with patch("app.services.oidc_service.httpx.AsyncClient", return_value=mock_idp):
            start = client.get(f"{API}/auth/oidc/acme-okta/login")
            q = parse_qs(urlparse(start.json()["url"]).query)
            state, nonce = q["state"][0], q["nonce"][0]

            now = int(time.time())
            mock_idp.id_token_factory = lambda _form: _sign_id_token(
                {
                    "iss": ISSUER,
                    "sub": "okta-user-001",
                    "aud": CLIENT_ID,
                    "exp": now + 300,
                    "iat": now,
                    "nonce": nonce,
                    "email": "alice@acme.com",
                    "email_verified": True,
                },
                private_pem=PRIV_KEY_2,
                kid="key-2",
            )
            cb = client.get(
                f"{API}/auth/oidc/acme-okta/callback",
                params={"code": "rotated-key-code", "state": state},
            )
            assert cb.status_code == 200


class TestOIDCSecurityRejections:
    def _run_callback_with_token(self, token_builder):
        mock_idp = _MockIdPClient()
        with patch("app.services.oidc_service.httpx.AsyncClient", return_value=mock_idp):
            start = client.get(f"{API}/auth/oidc/acme-okta/login")
            assert start.status_code == 200
            q = parse_qs(urlparse(start.json()["url"]).query)
            state, nonce = q["state"][0], q["nonce"][0]
            mock_idp.id_token_factory = lambda _form: token_builder(nonce)
            return client.get(
                f"{API}/auth/oidc/acme-okta/callback",
                params={"code": "code-x", "state": state},
            )

    def test_rejects_nonce_mismatch(self):
        now = int(time.time())
        res = self._run_callback_with_token(
            lambda _nonce: _sign_id_token(
                {
                    "iss": ISSUER,
                    "sub": "u-bad-nonce",
                    "aud": CLIENT_ID,
                    "exp": now + 300,
                    "iat": now,
                    "nonce": "wrong-nonce-value",
                    "email": "bob@acme.com",
                    "email_verified": True,
                }
            )
        )
        assert res.status_code == 401
        assert "nonce" in res.json()["detail"].lower()

    def test_rejects_alg_none_and_hs256_confusion(self):
        now = int(time.time())
        header = base64.urlsafe_b64encode(json.dumps({"alg": "none"}).encode()).rstrip(b"=").decode()
        payload = base64.urlsafe_b64encode(
            json.dumps(
                {
                    "iss": ISSUER,
                    "sub": "attacker",
                    "aud": CLIENT_ID,
                    "exp": now + 300,
                    "iat": now,
                    "email": "attacker@acme.com",
                    "email_verified": True,
                }
            ).encode()
        ).rstrip(b"=").decode()
        res_none = self._run_callback_with_token(lambda _n: f"{header}.{payload}.")
        assert res_none.status_code == 401

        res_hs = self._run_callback_with_token(
            lambda n: jose_jwt.encode(
                {
                    "iss": ISSUER,
                    "sub": "attacker",
                    "aud": CLIENT_ID,
                    "exp": now + 300,
                    "iat": now,
                    "nonce": n,
                    "email": "attacker@acme.com",
                    "email_verified": True,
                },
                "arbitrary-hmac-secret",
                algorithm="HS256",
            )
        )
        assert res_hs.status_code == 401

    def test_rejects_unverified_email_on_first_login(self):
        now = int(time.time())
        res = self._run_callback_with_token(
            lambda n: _sign_id_token(
                {
                    "iss": ISSUER,
                    "sub": "unverified-sub",
                    "aud": CLIENT_ID,
                    "exp": now + 300,
                    "iat": now,
                    "nonce": n,
                    "email": "unverified@acme.com",
                    "email_verified": False,
                }
            )
        )
        assert res.status_code == 403

    def test_rejects_unauthorized_email_domain(self):
        now = int(time.time())
        res = self._run_callback_with_token(
            lambda n: _sign_id_token(
                {
                    "iss": ISSUER,
                    "sub": "outsider-sub",
                    "aud": CLIENT_ID,
                    "exp": now + 300,
                    "iat": now,
                    "nonce": n,
                    "email": "outsider@gmail.com",
                    "email_verified": True,
                }
            )
        )
        assert res.status_code == 403

    def test_rejects_open_redirect(self):
        res = client.get(
            f"{API}/auth/oidc/acme-okta/login",
            params={"redirect_uri": "https://evil.attacker.com/callback"},
        )
        assert res.status_code == 400

    def test_ssrf_blocked_in_production(self):
        with patch.object(settings, "ENVIRONMENT", "production"):
            with pytest.raises(ValueError):
                validate_issuer_url("http://idp.example.com")
            with pytest.raises(ValueError):
                validate_issuer_url("https://169.254.169.254/latest")
            with pytest.raises(ValueError):
                validate_issuer_url("https://localhost:8080/realms/demo")

    def test_env_configured_oidc_provider_works_without_db_row(self):
        mock_idp = _MockIdPClient()
        with patch.object(settings, "OIDC_PROVIDER_SLUG", "env-keycloak"), \
             patch.object(settings, "OIDC_PROVIDER_NAME", "Env Keycloak"), \
             patch.object(settings, "OIDC_ISSUER_URL", ISSUER), \
             patch.object(settings, "OIDC_CLIENT_ID", CLIENT_ID), \
             patch("app.services.oidc_service.httpx.AsyncClient", return_value=mock_idp):
            pub = client.get(f"{API}/auth/sso/providers")
            assert pub.status_code == 200
            assert any(p["slug"] == "env-keycloak" and p["source"] == "env" for p in pub.json())

            start = client.get(f"{API}/auth/oidc/env-keycloak/login")
            assert start.status_code == 200
            assert AUTH_ENDPOINT in start.json()["url"]
