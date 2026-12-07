"""
app/services/audit_service.py

Writes audit records both to PostgreSQL/SQLite and to structured JSON logs.
Pass commit=True for standalone / read-only / pre-exception handlers so audit
rows persist cleanly even without get_db() auto-commit.
"""
import inspect
import logging
import json
from typing import Optional, Any, Dict
from sqlalchemy.ext.asyncio import AsyncSession
from app.models.audit_log import AuditLog

logger = logging.getLogger("app.audit")


class AuditService:
    @staticmethod
    async def log_event(
        db: AsyncSession,
        user_id: Optional[str],
        event_type: str,
        details: Optional[Dict[str, Any]] = None,
        ip_address: Optional[str] = None,
        commit: bool = False,
    ) -> AuditLog:
        """
        Logs a security or audit event to PostgreSQL/SQLite and to structured logs.

        Uses flush() by default so the audit entry stays within an active caller
        transaction; pass commit=True when the handler does not otherwise commit.
        """
        audit = AuditLog(
            user_id=user_id,
            event_type=event_type,
            details=details or {},
            ip_address=ip_address,
        )
        db.add(audit)
        try:
            await db.flush()
            await db.refresh(audit)
            if commit:
                commit_fn = getattr(db, "commit", None)
                if callable(commit_fn):
                    res = commit_fn()
                    if inspect.isawaitable(res):
                        await res
        except Exception as e:
            # Non-fatal: log to structured output even if DB write fails
            logger.error(f"Failed to flush audit log to DB: {e}")
            import uuid
            from datetime import datetime, timezone
            audit.id = str(uuid.uuid4())
            audit.created_at = datetime.now(timezone.utc)

        # Emit structured JSON log regardless of DB outcome
        logger.info(json.dumps({
            "event":       "audit",
            "audit_id":    audit.id,
            "user_id":     user_id,
            "event_type":  event_type,
            "details":     details or {},
            "ip_address":  ip_address,
            "timestamp":   str(audit.created_at),
        }))
        return audit
