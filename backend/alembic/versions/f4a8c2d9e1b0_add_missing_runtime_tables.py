"""Add missing runtime tables to Alembic history.

Revision ID: f4a8c2d9e1b0
Revises: e2f7b6a1c940
Create Date: 2026-12-06
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f4a8c2d9e1b0"
down_revision: Union[str, Sequence[str], None] = "e2f7b6a1c940"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not inspector.has_table("audit_logs"):
        op.create_table(
            "audit_logs",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("user_id", sa.String(length=36), nullable=True),
            sa.Column("event_type", sa.String(length=50), nullable=False),
            sa.Column("details", sa.JSON(), nullable=True),
            sa.Column("ip_address", sa.String(length=45), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )

    if not inspector.has_table("remote_mcp_servers"):
        op.create_table(
            "remote_mcp_servers",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("user_id", sa.String(length=36), nullable=True),
            sa.Column("name", sa.String(length=255), nullable=False),
            sa.Column("url", sa.String(length=512), nullable=False),
            sa.Column("transport_type", sa.String(length=50), server_default="http_jsonrpc", nullable=True),
            sa.Column("auth_header", sa.Text(), nullable=True),
            sa.Column("is_enabled", sa.Boolean(), server_default=sa.true(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=True),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )

    if not inspector.has_table("eval_results"):
        op.create_table(
            "eval_results",
            sa.Column("eval_id", sa.String(), nullable=False),
            sa.Column("request_id", sa.String(), server_default="", nullable=False),
            sa.Column("question", sa.Text(), server_default="", nullable=False),
            sa.Column("response", sa.Text(), server_default="", nullable=False),
            sa.Column("model_used", sa.String(), nullable=True),
            sa.Column("latency_ms", sa.Float(), nullable=True),
            sa.Column("token_estimate", sa.Integer(), nullable=True),
            sa.Column("answer_confidence", sa.Float(), nullable=True),
            sa.Column("evidence_verdict", sa.String(), nullable=True),
            sa.Column("deterministic_score", sa.Float(), nullable=True),
            sa.Column("ragas_faithfulness", sa.Float(), nullable=True),
            sa.Column("ragas_relevancy", sa.Float(), nullable=True),
            sa.Column("overall_score", sa.Float(), nullable=True),
            sa.Column("hallucination_risk", sa.String(), nullable=True),
            sa.Column("quality_gate", sa.String(), nullable=True),
            sa.Column("eval_version", sa.String(), nullable=True),
            sa.Column("chunk_count", sa.Integer(), server_default="0", nullable=True),
            sa.Column("graph_evidence_count", sa.Integer(), server_default="0", nullable=True),
            sa.Column("details_json", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Float(), nullable=False),
            sa.PrimaryKeyConstraint("eval_id"),
        )
        op.create_index("ix_eval_results_request_id", "eval_results", ["request_id"], unique=False)
        op.create_index("ix_eval_results_created_at", "eval_results", ["created_at"], unique=False)
        op.create_index("ix_eval_results_quality_gate", "eval_results", ["quality_gate"], unique=False)
        op.create_index("ix_eval_results_hallucination_risk", "eval_results", ["hallucination_risk"], unique=False)

    if not inspector.has_table("telemetry_records"):
        op.create_table(
            "telemetry_records",
            sa.Column("request_id", sa.String(), nullable=False),
            sa.Column("user_id", sa.String(), server_default="", nullable=False),
            sa.Column("chat_id", sa.String(), server_default="", nullable=False),
            sa.Column("intent", sa.String(), nullable=True),
            sa.Column("model_used", sa.String(), nullable=True),
            sa.Column("provider", sa.String(), nullable=True),
            sa.Column("model_tier", sa.String(), nullable=True),
            sa.Column("routing_version", sa.String(), nullable=True),
            sa.Column("user_override", sa.Boolean(), nullable=True),
            sa.Column("complexity_score", sa.Float(), nullable=True),
            sa.Column("needs_retrieval", sa.Boolean(), nullable=True),
            sa.Column("chunks_retrieved", sa.Integer(), nullable=True),
            sa.Column("graph_evidence_count", sa.Integer(), nullable=True),
            sa.Column("retrieval_confidence", sa.Float(), nullable=True),
            sa.Column("retrieval_retries", sa.Integer(), nullable=True),
            sa.Column("llm_latency_ms", sa.Float(), nullable=True),
            sa.Column("total_latency_ms", sa.Float(), nullable=True),
            sa.Column("token_estimate", sa.Integer(), nullable=True),
            sa.Column("estimated_cost_usd", sa.Float(), nullable=True),
            sa.Column("answer_confidence", sa.Float(), nullable=True),
            sa.Column("hallucination_risk", sa.String(), nullable=True),
            sa.Column("evidence_verdict", sa.String(), nullable=True),
            sa.Column("reflection_passed", sa.Boolean(), nullable=True),
            sa.Column("generation_mode", sa.String(), nullable=True),
            sa.Column("is_fallback", sa.Boolean(), nullable=True),
            sa.Column("prompt_version", sa.String(), nullable=True),
            sa.Column("embedding_version", sa.String(), nullable=True),
            sa.Column("created_at", sa.Float(), nullable=False),
            sa.PrimaryKeyConstraint("request_id"),
        )
        op.create_index("ix_telemetry_records_user_id", "telemetry_records", ["user_id"], unique=False)
        op.create_index("ix_telemetry_records_chat_id", "telemetry_records", ["chat_id"], unique=False)
        op.create_index("ix_telemetry_created_at", "telemetry_records", ["created_at"], unique=False)
        op.create_index("ix_telemetry_intent", "telemetry_records", ["intent"], unique=False)
        op.create_index("ix_telemetry_model_tier", "telemetry_records", ["model_tier"], unique=False)
        op.create_index("ix_telemetry_hallucination", "telemetry_records", ["hallucination_risk"], unique=False)

    if not inspector.has_table("tool_approvals"):
        op.create_table(
            "tool_approvals",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("user_id", sa.String(length=36), nullable=False),
            sa.Column("chat_id", sa.String(length=36), nullable=True),
            sa.Column("tool_name", sa.String(length=255), nullable=False),
            sa.Column("arguments", sa.JSON(), nullable=False),
            sa.Column("server_name", sa.String(length=255), nullable=False),
            sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("result", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
            sa.ForeignKeyConstraint(["chat_id"], ["chats.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_tool_approvals_user_id", "tool_approvals", ["user_id"], unique=False)
        op.create_index("ix_tool_approvals_chat_id", "tool_approvals", ["chat_id"], unique=False)
        op.create_index("ix_tool_approvals_status", "tool_approvals", ["status"], unique=False)

    if not inspector.has_table("proactive_alerts"):
        op.create_table(
            "proactive_alerts",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("alert_id", sa.String(length=64), nullable=False),
            sa.Column("user_id", sa.String(length=36), nullable=False),
            sa.Column("alert_type", sa.String(length=64), nullable=False),
            sa.Column("severity", sa.String(length=20), server_default="info", nullable=False),
            sa.Column("title", sa.String(length=200), nullable=False),
            sa.Column("message", sa.Text(), nullable=False),
            sa.Column("confidence", sa.Float(), nullable=False),
            sa.Column("entity_key", sa.String(length=256), nullable=True),
            sa.Column("source_doc_ids", sa.JSON(), nullable=True),
            sa.Column("extra_meta", sa.JSON(), nullable=True),
            sa.Column("is_read", sa.Boolean(), server_default=sa.false(), nullable=False),
            sa.Column("created_at", sa.Float(), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_proactive_alerts_alert_id", "proactive_alerts", ["alert_id"], unique=False)
        op.create_index("ix_proactive_alerts_user_id", "proactive_alerts", ["user_id"], unique=False)
        op.create_index("ix_proactive_user_created", "proactive_alerts", ["user_id", "created_at"], unique=False)
        op.create_index("ix_proactive_dedup", "proactive_alerts", ["user_id", "alert_id", "created_at"], unique=False)
        op.create_index("ix_proactive_unread", "proactive_alerts", ["user_id", "is_read"], unique=False)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for table_name in (
        "proactive_alerts",
        "tool_approvals",
        "telemetry_records",
        "eval_results",
        "remote_mcp_servers",
        "audit_logs",
    ):
        if inspector.has_table(table_name):
            op.drop_table(table_name)
