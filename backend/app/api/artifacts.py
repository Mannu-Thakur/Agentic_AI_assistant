"""
app/api/artifacts.py — Artifact Management API

Endpoints
---------
  GET  /api/v1/artifacts                     List artifacts for current user
  GET  /api/v1/artifacts/session/{session_id} List artifacts for a chat session
  GET  /api/v1/artifacts/{artifact_id}       Get artifact metadata
  GET  /api/v1/artifacts/{artifact_id}/download  Download artifact file
  DELETE /api/v1/artifacts/{artifact_id}     Delete artifact

  POST /api/v1/hitl/approve/{mission_id}    Approve pending HITL action
  POST /api/v1/hitl/reject/{mission_id}     Reject pending HITL action
  GET  /api/v1/hitl/pending                 List pending HITL requests
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.api.auth import get_current_user
from app.agents.artifacts import artifact_store, Artifact

logger = logging.getLogger("api.artifacts")
router = APIRouter(prefix="/artifacts", tags=["artifacts"])
hitl_router = APIRouter(prefix="/hitl", tags=["hitl"])

# ── Hybrid In-Memory + Redis HITL request store ────────────────────────────────
_hitl_pending: Dict[str, Dict[str, Any]] = {}
_hitl_events:  Dict[str, asyncio.Event]  = {}
_hitl_tasks:   set[asyncio.Task]         = set()
_HITL_TTL_SECONDS = 600


async def _persist_hitl_record(mission_id: str, payload: Dict[str, Any]) -> None:
    try:
        from app.core.redis_client import cache_get, cache_set
        await cache_set(f"hitl:req:{mission_id}", payload, ttl_seconds=_HITL_TTL_SECONDS)
        uid = payload.get("user_id")
        if uid:
            user_key = f"hitl:user:{uid}"
            ids = await cache_get(user_key) or []
            if mission_id not in ids:
                ids.append(mission_id)
            await cache_set(user_key, ids, ttl_seconds=_HITL_TTL_SECONDS)
    except Exception:
        pass


async def _load_hitl_record(mission_id: str) -> Optional[Dict[str, Any]]:
    local = _hitl_pending.get(mission_id)
    if local is not None:
        return local
    try:
        from app.core.redis_client import cache_get
        return await cache_get(f"hitl:req:{mission_id}")
    except Exception:
        return None


async def _delete_hitl_record(mission_id: str, user_id: Optional[str]) -> None:
    _hitl_pending.pop(mission_id, None)
    _hitl_events.pop(mission_id, None)
    try:
        from app.core.redis_client import cache_delete, cache_get, cache_set
        await cache_delete(f"hitl:req:{mission_id}")
        if user_id:
            user_key = f"hitl:user:{user_id}"
            ids = await cache_get(user_key) or []
            if mission_id in ids:
                ids = [x for x in ids if x != mission_id]
                await cache_set(user_key, ids, ttl_seconds=_HITL_TTL_SECONDS)
    except Exception:
        pass


# ─────────────────────────────────────────────────────────────────────────────
#  Artifact endpoints
# ─────────────────────────────────────────────────────────────────────────────

@router.get("")
async def list_artifacts(
    current_user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """List all artifacts for the current user."""
    user_id = str(current_user.id)
    arts = artifact_store.list_by_user(user_id)
    return {
        "artifacts": [a.to_dict() for a in arts],
        "total": len(arts),
        "stats": artifact_store.stats_for_user(user_id),
    }


@router.get("/session/{session_id}")
async def list_session_artifacts(
    session_id: str,
    current_user=Depends(get_current_user),
):
    """List all artifacts produced during a specific chat session."""
    arts = artifact_store.list_by_session(session_id)
    # Security: only return artifacts owned by this user
    user_id = str(current_user.id)
    arts = [a for a in arts if a.user_id == user_id]
    return {
        "session_id": session_id,
        "artifacts": [a.to_dict() for a in arts],
        "total": len(arts),
    }


@router.get("/{artifact_id}")
async def get_artifact(
    artifact_id: str,
    current_user=Depends(get_current_user),
):
    """Get artifact metadata by ID."""
    art = artifact_store.get(artifact_id)
    if not art:
        raise HTTPException(status_code=404, detail="Artifact not found")
    if art.user_id != str(current_user.id):
        raise HTTPException(status_code=403, detail="Access denied")
    return art.to_dict()


@router.get("/{artifact_id}/download")
async def download_artifact(
    artifact_id: str,
    presigned: bool = False,
    current_user=Depends(get_current_user),
):
    """Download the artifact file (from local store or restored from S3)."""
    art = artifact_store.get(artifact_id)
    if not art:
        raise HTTPException(status_code=404, detail="Artifact not found")
    if art.user_id != str(current_user.id):
        raise HTTPException(status_code=403, detail="Access denied")

    s3_uri = (art.metadata or {}).get("s3_uri")
    if presigned and s3_uri:
        from fastapi.responses import RedirectResponse
        from app.core.storage_service import storage_service
        url = await storage_service.generate_presigned_url(s3_uri, filename=art.filename)
        if url:
            return RedirectResponse(url=url, status_code=307)

    file_path = await artifact_store.async_get_path(artifact_id)
    if not file_path:
        raise HTTPException(status_code=404, detail="Artifact file not found on disk")

    return FileResponse(
        path=str(file_path),
        filename=art.filename,
        media_type=art.mime_type,
    )


@router.delete("/{artifact_id}", status_code=204)
async def delete_artifact(
    artifact_id: str,
    current_user=Depends(get_current_user),
):
    """Delete an artifact and its file."""
    art = artifact_store.get(artifact_id)
    if not art:
        raise HTTPException(status_code=404, detail="Artifact not found")
    if art.user_id != str(current_user.id):
        raise HTTPException(status_code=403, detail="Access denied")
    await artifact_store.delete(artifact_id)
    return None


# ─────────────────────────────────────────────────────────────────────────────
#  HITL (Human-in-the-Loop) endpoints
# ─────────────────────────────────────────────────────────────────────────────

class HITLRequest(BaseModel):
    mission_id: str
    agent_name: str
    action_type: str      # "code_execution" | "file_write" | "api_call"
    action_description: str
    risk_level: str       # "low" | "medium" | "high"
    code_preview: Optional[str] = None
    user_id: str


class HITLDecision(BaseModel):
    reason: Optional[str] = None


def register_hitl_request(request: HITLRequest) -> asyncio.Event:
    """Register a HITL request and return an Event to await approval."""
    payload = request.dict()
    _hitl_pending[request.mission_id] = payload
    event = asyncio.Event()
    _hitl_events[request.mission_id] = event
    try:
        loop = asyncio.get_running_loop()
        task = loop.create_task(_persist_hitl_record(request.mission_id, payload))
        _hitl_tasks.add(task)
        task.add_done_callback(_hitl_tasks.discard)
    except RuntimeError:
        pass
    logger.info(
        f"[HITL] Registered request for mission {request.mission_id} "
        f"action={request.action_type} risk={request.risk_level}"
    )
    return event


async def wait_for_hitl_approval(mission_id: str, timeout: float = 300.0) -> bool:
    """
    Wait for a human to approve/reject the HITL request (in-process or Redis-backed).
    Returns True if approved, False if rejected or timed out.
    """
    event = _hitl_events.get(mission_id)
    req = await _load_hitl_record(mission_id)
    if not event and not req:
        return False
    user_id = (req or {}).get("user_id")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    try:
        while loop.time() < deadline:
            cur = await _load_hitl_record(mission_id) or {}
            if cur.get("_decision") in ("approved", "rejected"):
                return cur.get("_decision") == "approved"
            if event is not None:
                wait_slice = min(1.0, max(0.05, deadline - loop.time()))
                try:
                    await asyncio.wait_for(event.wait(), timeout=wait_slice)
                    cur = await _load_hitl_record(mission_id) or {}
                    return cur.get("_decision") == "approved"
                except asyncio.TimeoutError:
                    continue
            await asyncio.sleep(min(0.5, max(0.05, deadline - loop.time())))
        logger.warning(f"[HITL] Timeout waiting for approval: mission={mission_id}")
        return False
    finally:
        await _delete_hitl_record(mission_id, user_id)


@hitl_router.get("/pending")
async def list_pending_hitl(current_user=Depends(get_current_user)):
    """List all pending HITL approval requests for this user."""
    user_id = str(current_user.id)
    merged: Dict[str, Dict[str, Any]] = {
        mid: req for mid, req in _hitl_pending.items()
        if req.get("user_id") == user_id and not req.get("_decision")
    }
    try:
        from app.core.redis_client import cache_get
        ids = await cache_get(f"hitl:user:{user_id}") or []
        for mid in ids:
            if mid not in merged:
                rec = await cache_get(f"hitl:req:{mid}")
                if rec and rec.get("user_id") == user_id and not rec.get("_decision"):
                    merged[mid] = rec
    except Exception:
        pass
    pending = list(merged.values())
    return {"pending": pending, "count": len(pending)}


@hitl_router.post("/approve/{mission_id}")
async def approve_hitl(
    mission_id: str,
    decision: HITLDecision,
    current_user=Depends(get_current_user),
):
    """Approve a pending HITL request — allows the agent to proceed."""
    req = await _load_hitl_record(mission_id)
    if not req:
        raise HTTPException(status_code=404, detail="No pending request for this mission")
    if req.get("user_id") != str(current_user.id):
        raise HTTPException(status_code=403, detail="Access denied")
    if req.get("_decision"):
        raise HTTPException(status_code=409, detail="HITL request has already been decided")

    req["_decision"] = "approved"
    req["_reason"]   = decision.reason
    _hitl_pending[mission_id] = req
    await _persist_hitl_record(mission_id, req)
    event = _hitl_events.get(mission_id)
    if event:
        event.set()
    try:
        from app.agents.job_queue import job_queue
        resumed = job_queue.schedule_resume(mission_id, approved=True, reason=decision.reason or "")
        if resumed:
            await _delete_hitl_record(mission_id, req.get("user_id"))
        elif mission_id in job_queue._jobs:
            req.pop("_decision", None)
            req.pop("_reason", None)
            _hitl_pending[mission_id] = req
            await _persist_hitl_record(mission_id, req)
            raise HTTPException(
                status_code=409,
                detail="Mission is no longer awaiting approval or is already resuming.",
            )
    except HTTPException:
        raise
    except Exception as exc:
        req.pop("_decision", None)
        req.pop("_reason", None)
        _hitl_pending[mission_id] = req
        await _persist_hitl_record(mission_id, req)
        logger.error("[HITL] Failed to schedule approval resume for mission=%s: %s", mission_id, exc)
        raise HTTPException(status_code=500, detail="Failed to resume mission after approval.")

    logger.info(f"[HITL] ✓ Approved mission={mission_id} by user={current_user.id}")
    return {"mission_id": mission_id, "status": "approved"}


@hitl_router.post("/reject/{mission_id}")
async def reject_hitl(
    mission_id: str,
    decision: HITLDecision,
    current_user=Depends(get_current_user),
):
    """Reject a pending HITL request — cancels the risky action."""
    req = await _load_hitl_record(mission_id)
    if not req:
        raise HTTPException(status_code=404, detail="No pending request for this mission")
    if req.get("user_id") != str(current_user.id):
        raise HTTPException(status_code=403, detail="Access denied")
    if req.get("_decision"):
        raise HTTPException(status_code=409, detail="HITL request has already been decided")

    req["_decision"] = "rejected"
    req["_reason"]   = decision.reason
    _hitl_pending[mission_id] = req
    await _persist_hitl_record(mission_id, req)
    event = _hitl_events.get(mission_id)
    if event:
        event.set()
    try:
        from app.agents.job_queue import job_queue
        resumed = job_queue.schedule_resume(mission_id, approved=False, reason=decision.reason or "")
        if resumed:
            await _delete_hitl_record(mission_id, req.get("user_id"))
        elif mission_id in job_queue._jobs:
            req.pop("_decision", None)
            req.pop("_reason", None)
            _hitl_pending[mission_id] = req
            await _persist_hitl_record(mission_id, req)
            raise HTTPException(
                status_code=409,
                detail="Mission is no longer awaiting approval or is already resuming.",
            )
    except HTTPException:
        raise
    except Exception as exc:
        req.pop("_decision", None)
        req.pop("_reason", None)
        _hitl_pending[mission_id] = req
        await _persist_hitl_record(mission_id, req)
        logger.error("[HITL] Failed to schedule rejection for mission=%s: %s", mission_id, exc)
        raise HTTPException(status_code=500, detail="Failed to cancel mission after rejection.")

    logger.info(f"[HITL] ✗ Rejected mission={mission_id} by user={current_user.id}")
    return {"mission_id": mission_id, "status": "rejected"}
