import re
from datetime import datetime
from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,62}$")
_RESERVED_SLUGS = {"google", "github"}


def _normalize_domains(domains: Optional[List[str]]) -> List[str]:
    if not domains:
        return []
    cleaned: List[str] = []
    for raw in domains:
        d = str(raw or "").strip().lower().lstrip("@")
        if d and "." in d and " " not in d and d not in cleaned:
            cleaned.append(d)
    return cleaned


class SSOProviderPublicOut(BaseModel):
    slug: str
    display_name: str
    email_domains: List[str] = Field(default_factory=list)
    source: Literal["database", "env"] = "database"


class SSODiscoverRequest(BaseModel):
    email: EmailStr


class SSODiscoverResponse(BaseModel):
    found: bool
    provider: Optional[SSOProviderPublicOut] = None
    login_hint: Optional[str] = None


class SSOProviderCreate(BaseModel):
    slug: str
    display_name: str
    issuer_url: str
    client_id: str
    client_secret: Optional[str] = None
    scopes: str = "openid profile email"
    email_domains: List[str] = Field(default_factory=list)
    role_claim: str = "groups"
    role_mapping: Dict[str, Literal["user", "moderator", "admin"]] = Field(default_factory=dict)
    jit_provisioning: bool = True
    is_enabled: bool = True
    validate_discovery: bool = False

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, v: str) -> str:
        slug = (v or "").strip().lower()
        if not _SLUG_RE.match(slug):
            raise ValueError(
                "Slug must be 2-63 characters using lowercase letters, digits, '-' or '_'."
            )
        if slug in _RESERVED_SLUGS:
            raise ValueError(f"Slug '{slug}' is reserved for built-in OAuth providers.")
        return slug

    @field_validator("display_name", "issuer_url", "client_id")
    @classmethod
    def non_empty(cls, v: str) -> str:
        val = (v or "").strip()
        if not val:
            raise ValueError("Field cannot be empty.")
        return val

    @field_validator("scopes")
    @classmethod
    def ensure_openid_scope(cls, v: str) -> str:
        parts = [p for p in (v or "").split() if p]
        if "openid" not in parts:
            parts.insert(0, "openid")
        return " ".join(parts)

    @field_validator("email_domains")
    @classmethod
    def clean_domains(cls, v: List[str]) -> List[str]:
        return _normalize_domains(v)


class SSOProviderUpdate(BaseModel):
    display_name: Optional[str] = None
    issuer_url: Optional[str] = None
    client_id: Optional[str] = None
    client_secret: Optional[str] = None
    clear_client_secret: bool = False
    scopes: Optional[str] = None
    email_domains: Optional[List[str]] = None
    role_claim: Optional[str] = None
    role_mapping: Optional[Dict[str, Literal["user", "moderator", "admin"]]] = None
    jit_provisioning: Optional[bool] = None
    is_enabled: Optional[bool] = None

    @field_validator("scopes")
    @classmethod
    def ensure_openid_scope(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        parts = [p for p in v.split() if p]
        if "openid" not in parts:
            parts.insert(0, "openid")
        return " ".join(parts)

    @field_validator("email_domains")
    @classmethod
    def clean_domains(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return None
        return _normalize_domains(v)


class SSOProviderAdminOut(BaseModel):
    id: str
    slug: str
    display_name: str
    issuer_url: str
    client_id: str
    has_client_secret: bool
    scopes: str
    email_domains: List[str] = Field(default_factory=list)
    role_claim: str = "groups"
    role_mapping: Dict[str, str] = Field(default_factory=dict)
    jit_provisioning: bool
    is_enabled: bool
    source: Literal["database", "env"] = "database"
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class SSOProviderTestOut(BaseModel):
    ok: bool
    issuer: str
    authorization_endpoint: Optional[str] = None
    token_endpoint: Optional[str] = None
    jwks_uri: Optional[str] = None
    end_session_endpoint: Optional[str] = None
    jwks_key_count: int = 0
    supported_algorithms: List[str] = Field(default_factory=list)
    error: Optional[str] = None


class UserIdentityOut(BaseModel):
    id: str
    provider_slug: str
    issuer: str
    subject: str
    email_at_idp: Optional[str] = None
    last_login_at: Optional[datetime] = None
    created_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)
