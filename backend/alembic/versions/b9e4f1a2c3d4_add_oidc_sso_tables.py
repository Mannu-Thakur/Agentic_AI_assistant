"""Add OIDC SSO provider and federated user identity tables.

Revision ID: b9e4f1a2c3d4
Revises: f4a8c2d9e1b0
Create Date: 2026-12-11
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b9e4f1a2c3d4"
down_revision: Union[str, Sequence[str], None] = "f4a8c2d9e1b0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not inspector.has_table("sso_providers"):
        op.create_table(
            "sso_providers",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("slug", sa.String(length=64), nullable=False),
            sa.Column("display_name", sa.String(length=120), nullable=False),
            sa.Column("issuer_url", sa.String(length=512), nullable=False),
            sa.Column("client_id", sa.String(length=255), nullable=False),
            sa.Column("encrypted_client_secret", sa.Text(), nullable=True),
            sa.Column("scopes", sa.String(length=255), server_default="openid profile email", nullable=False),
            sa.Column("email_domains", sa.JSON(), nullable=True),
            sa.Column("role_claim", sa.String(length=100), server_default="groups", nullable=False),
            sa.Column("role_mapping", sa.JSON(), nullable=True),
            sa.Column("jit_provisioning", sa.Boolean(), server_default=sa.true(), nullable=False),
            sa.Column("is_enabled", sa.Boolean(), server_default=sa.true(), nullable=False),
            sa.Column("created_by", sa.String(length=36), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
            sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_sso_providers_slug", "sso_providers", ["slug"], unique=True)

    if not inspector.has_table("user_identities"):
        op.create_table(
            "user_identities",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("user_id", sa.String(length=36), nullable=False),
            sa.Column("provider_slug", sa.String(length=64), nullable=False),
            sa.Column("issuer", sa.String(length=512), nullable=False),
            sa.Column("subject", sa.String(length=255), nullable=False),
            sa.Column("email_at_idp", sa.String(length=255), nullable=True),
            sa.Column("last_login_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("issuer", "subject", name="uq_user_identities_issuer_subject"),
        )
        op.create_index("ix_user_identities_user_id", "user_identities", ["user_id"], unique=False)
        op.create_index("ix_user_identities_provider_slug", "user_identities", ["provider_slug"], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table_name in ("user_identities", "sso_providers"):
        if inspector.has_table(table_name):
            op.drop_table(table_name)
