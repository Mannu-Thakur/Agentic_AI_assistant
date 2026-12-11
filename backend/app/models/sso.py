import uuid
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from app.core.database import Base


class SSOProvider(Base):
    """Configured Enterprise OIDC / SSO Identity Provider."""

    __tablename__ = "sso_providers"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    slug = Column(String(64), unique=True, nullable=False, index=True)
    display_name = Column(String(120), nullable=False)
    issuer_url = Column(String(512), nullable=False)
    client_id = Column(String(255), nullable=False)
    encrypted_client_secret = Column(Text, nullable=True)
    scopes = Column(String(255), default="openid profile email", nullable=False)
    email_domains = Column(JSON, nullable=True)
    role_claim = Column(String(100), default="groups", nullable=False)
    role_mapping = Column(JSON, nullable=True)
    jit_provisioning = Column(Boolean, default=True, nullable=False)
    is_enabled = Column(Boolean, default=True, nullable=False)
    created_by = Column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now(), server_default=func.now())


class UserIdentity(Base):
    """Links an external OIDC/OAuth identity (issuer + immutable sub) to a local User."""

    __tablename__ = "user_identities"
    __table_args__ = (
        UniqueConstraint("issuer", "subject", name="uq_user_identities_issuer_subject"),
    )

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    provider_slug = Column(String(64), nullable=False, index=True)
    issuer = Column(String(512), nullable=False)
    subject = Column(String(255), nullable=False)
    email_at_idp = Column(String(255), nullable=True)
    last_login_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    user = relationship("User", back_populates="identities")
