import asyncio
import json
import os
import time
import traceback
import uuid
from datetime import datetime, timezone
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, status, BackgroundTasks, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from app.core.database import get_db
from app.core.config import settings
from app.api.auth import get_current_user
from app.schemas.auth import UserOut
from app.schemas.chat import (
    ChatOut, MessageOut, MessageCreate, ChatCreate, ChatUpdate,
    ChatShareUpdate, SharedChatOut, SharedMessageOut,
)
from app.models.chat import Chat, Message, SharedLink
from app.services.chat_service import ChatService
from app.agent.graph import agent_graph
from langchain_core.messages import HumanMessage, AIMessage
from app.agent.prompts import INTENT_NORMAL_CHAT

import logging

logger = logging.getLogger("api.chat")

def resolve_provider_from_model(model: str) -> str:
    m = (model or "").lower().strip()
    if m.startswith("openrouter/"):
        return "openrouter"
    if "gemma" in m:
        return "groq"
    if "gemini" in m or "google" in m:
        return "google"
    if "llama" in m or "mixtral" in m or "groq" in m or "gpt-oss" in m or m.startswith("qwen/") or "distill-llama" in m:
        return "groq"
    if "gpt" in m or "o1-" in m or "o3-" in m or "o4-" in m:
        return "openai"
    if "claude" in m:
        return "anthropic"
    if "deepseek" in m:
        return "groq" if "distill" in m or "llama" in m else "deepseek"
    if "glm" in m:
        return "glm"
    if "qwen" in m:
        return "alibaba"
    return "google"

router = APIRouter(prefix="/chats", tags=["Chat & Messages"])

@router.get("", response_model=List[ChatOut])
async def list_chats(
    current_user: UserOut = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
  return await ChatService.get_user_chats(db, current_user.id)

@router.post("", response_model=ChatOut, status_code=status.HTTP_201_CREATED)
async def create_chat(
    schema: ChatCreate,
    current_user: UserOut = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
  return await ChatService.create_chat(db, current_user.id, schema.title)


@router.get("/shared/{share_id}", response_model=SharedChatOut)
async def get_shared_chat(
    share_id: str,
    db: AsyncSession = Depends(get_db)
):
  from sqlalchemy import select as sa_select
  from app.models.chat import SharedLink, Chat, Message

  shared_link = await ChatService.get_shared_link_by_id(db, share_id)
  if not shared_link:
    raise HTTPException(status_code=404, detail="Shared chat not found or access restricted")

  chat_res = await db.execute(sa_select(Chat).where(Chat.id == shared_link.chat_id))
  chat = chat_res.scalar_one_or_none()

  is_live = chat and getattr(chat, "is_live_share", False)

  if is_live:
    raw_msgs = await ChatService.get_chat_messages(db, shared_link.chat_id)
    messages = [
      SharedMessageOut(
        id=m.id,
        role=m.role,
        content=m.content,
        created_at=m.created_at
      )
      for m in raw_msgs
      if m.role not in ("system", "tool")
    ]
  else:
    messages = [
      SharedMessageOut(
        id=m["id"],
        role=m["role"],
        content=m["content"],
        created_at=m["created_at"]
      )
      for m in (shared_link.snapshot_messages or [])
      if isinstance(m, dict) and m.get("role") not in ("system", "tool")
    ]

  return {
    "id": share_id,
    "title": shared_link.title,
    "is_live_share": bool(is_live),
    "messages": messages
  }


@router.get("/{chat_id}", response_model=List[MessageOut])
async def get_chat_history(
    chat_id: str,
    current_user: UserOut = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
  try:
    chat = await ChatService.get_chat_by_id(db, chat_id, current_user.id)
    if not chat:
      raise HTTPException(status_code=404, detail="Conversation session not found")
    return await ChatService.get_chat_messages(db, chat_id)
  except HTTPException:
    raise
  except Exception as exc:
    logger.error(f"Error fetching chat history for chat_id={chat_id}: {exc}\n{traceback.format_exc()}")
    raise HTTPException(status_code=500, detail="Failed to retrieve conversation history. Please try again.")


@router.patch("/{chat_id}", response_model=ChatOut)
async def update_chat(
    chat_id: str,
    schema: ChatUpdate,
    current_user: UserOut = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
  """Update chat title, pin state, or favorite state (any combination)."""
  updated = await ChatService.update_chat_fields(
      db, chat_id, current_user.id,
      title=schema.title,
      is_pinned=schema.is_pinned,
      is_favorite=schema.is_favorite,
  )
  if not updated:
    raise HTTPException(status_code=404, detail="Conversation session not found")
  return updated


@router.delete("/all")
async def delete_all_chats(
    current_user: UserOut = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
  count = await ChatService.delete_all_chats(db, current_user.id)
  return {"detail": f"Successfully deleted {count} chats", "count": count}

@router.delete("/{chat_id}")
async def delete_chat(
    chat_id: str,
    current_user: UserOut = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
  success = await ChatService.delete_chat(db, chat_id, current_user.id)
  if not success:
    raise HTTPException(status_code=404, detail="Conversation session not found")
  return {"detail": "Chat deleted successfully"}

@router.delete("/{chat_id}/messages/{message_id}")
async def delete_message(
    chat_id: str,
    message_id: str,
    current_user: UserOut = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
  chat = await ChatService.get_chat_by_id(db, chat_id, current_user.id)
  if not chat:
    raise HTTPException(status_code=404, detail="Conversation session not found")
  deleted_count = await ChatService.delete_single_message(db, chat_id, message_id)
  return {"detail": "Message deleted", "deleted_count": deleted_count}

@router.post("/{chat_id}/messages")
async def stream_agent_message(
    chat_id: str,
    schema: MessageCreate,
    background_tasks: BackgroundTasks,
    request: Request,
    current_user: UserOut = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
  logger.info(f"stream_agent_message: chat_id={chat_id}")
  request_started_at = time.perf_counter()

  # ── Per-user rate limit (200 req/min per user ID) ─────────────────────────
  # Complements the per-IP limit (100/min) in the global middleware.
  # Fails open if Redis is unavailable so chat is never blocked by cache outage.
  from app.core.redis_client import rate_limit_check as _rate_limit_check
  _user_rl_key = f"ratelimit:user:{current_user.id}"
  _user_allowed = await _rate_limit_check(_user_rl_key, limit=200, window_seconds=60)
  if not _user_allowed:
      logger.warning(f"[RateLimit] User {current_user.id} exceeded 200 req/min on chat")
      raise HTTPException(
          status_code=429,
          detail="Too many requests. You have exceeded the per-user rate limit (200/min). Please slow down.",
      )

  try:
    chat = await ChatService.get_chat_by_id(db, chat_id, current_user.id)
    if not chat:
      raise HTTPException(status_code=404, detail="Conversation session not found")

    # Run input guardrails BEFORE deleting history or persisting the user message
    # so blocked prompts cannot wipe conversation state or poison later turns.
    from app.core.guardrails import check_user_input, sanitize_external_content
    _guard_result = check_user_input(schema.content, context="chat")
    if not _guard_result.allowed:
      logger.warning(
          "[Guardrails] Blocked chat request. category=%s reason=%s | user=%s chat=%s",
          _guard_result.category,
          _guard_result.reason,
          current_user.id,
          chat_id,
      )
      try:
        from app.services.audit_service import AuditService
        await AuditService.log_event(
            db,
            str(current_user.id),
            "guardrail_blocked",
            {
                "endpoint": "chats/messages",
                "chat_id": chat_id,
                "category": _guard_result.category,
                "flags": _guard_result.flags,
            },
            commit=True,
        )
      except Exception:
        pass
      _block_msg = (
          "I'm sorry, but I can't process that request. "
          "It appears to contain patterns that may violate usage policies."
      )
      async def _blocked_sse():
        yield f"data: {json.dumps({'event': 'chunk', 'text': _block_msg})}\n\n"
        yield f"data: {json.dumps({'event': 'metrics', 'metrics': {'guardrail_blocked': True, 'guardrail_category': _guard_result.category}})}\n\n"
        yield "data: [DONE]\n\n"
      return StreamingResponse(
          _blocked_sse(),
          media_type="text/event-stream",
          headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
      )

    await ChatService.delete_messages_after(db, chat_id, schema.parent_message_id)

    import re as _re
    client_time_header = request.headers.get("x-client-time")
    client_location_header = request.headers.get("x-client-location")

    # If client passed legacy [System Context: ...] in content, extract it if header is not present
    if not client_time_header and schema.content:
        sc_match = _re.search(r"\[System Context:\s*([^\]]+)\]", schema.content)
        if sc_match:
            client_time_header = sc_match.group(1).strip()

    if not client_location_header and schema.content:
        loc_match = _re.search(r"\[User Location Context:\s*([^\]]+)\]", schema.content)
        if loc_match:
            client_location_header = loc_match.group(1).strip()

    clean_save_content = _re.sub(r"\[System Context:[^\]]*\]\s*", "", schema.content or "")
    clean_save_content = _re.sub(r"\[System Context\]\s*", "", clean_save_content)
    clean_save_content = _re.sub(r"\[User Location Context:[^\]]*\]\s*", "", clean_save_content).strip()
    # NOTE: [Uploaded Document: ...] tags are intentionally kept in the saved content
    # so that file chips remain visible when the chat is reloaded from the DB.
    # They are stripped only from the LangChain message history (langchain_messages) below.

    images_payload = (
        [img.model_dump() for img in schema.images] if schema.images else None
    )

    # Guard: verify parent_message_id still exists after the delete above.
    # When the user edits the very first message, delete_messages_after removes
    # ALL messages, so parent_message_id no longer exists in the DB.
    # Passing a stale FK causes a ForeignKeyViolationError (HTTP 500).
    safe_parent_id: Optional[str] = None
    if schema.parent_message_id:
      from sqlalchemy.future import select as _select
      _ref = await db.execute(
          _select(Message.id).where(Message.id == schema.parent_message_id)
      )
      if _ref.scalar_one_or_none():
        safe_parent_id = schema.parent_message_id

    user_msg = await ChatService.save_message(
        db=db,
        chat_id=chat_id,
        role="user",
        content=clean_save_content,
        parent_id=safe_parent_id,
        images=images_payload,
    )

    is_first_message = chat.title in ("New Chat", "", None)

    from sqlalchemy.future import select
    from app.models.user import ApiKey
    from app.core.security import decrypt_api_key
    from app.services.document_service import DocumentService

    # ── Parallelize all pre-flight DB queries for minimum latency ─────────────
    db_keys_result, db_messages, memories, user_docs = await asyncio.gather(
        db.execute(select(ApiKey).where(ApiKey.user_id == current_user.id)),
        ChatService.get_chat_messages(db, chat_id),
        ChatService.get_user_memories(db, current_user.id),
        DocumentService.get_user_documents(db, current_user.id, chat_id=chat_id),
    )
    api_keys = db_keys_result.scalars().all()

    # ── Decrypt user API keys & resolve provider ──────────────────────────────
    user_keys = {}
    for k in api_keys:
      prov = (getattr(k, "provider_name", "") or "").lower()
      enc_val = getattr(k, "encrypted_api_key", None)
      if enc_val:
        try:
          user_keys[prov] = decrypt_api_key(enc_val)
        except Exception as _dec_err:
          logger.warning(f"Could not decrypt stored API key for provider '{prov}': {_dec_err}")

    # ── Merge client-supplied dynamic keys from x-api-keys header (overrides DB) ──
    x_api_keys_raw = request.headers.get("x-api-keys")
    if x_api_keys_raw:
      try:
        header_keys = json.loads(x_api_keys_raw)
        if isinstance(header_keys, dict):
          for hk, hv in header_keys.items():
            if hv and isinstance(hv, str):
              clean_prov = hk.lower().strip()
              user_keys[clean_prov] = hv
              if clean_prov == "gemini":
                user_keys["google"] = hv
              elif clean_prov == "google":
                user_keys["gemini"] = hv
      except Exception as _hdr_keys_err:
        logger.warning(f"Failed to parse x-api-keys header: {_hdr_keys_err}")

    # Bidirectional normalization for google/gemini aliases
    if "gemini" in user_keys and "google" not in user_keys:
      user_keys["google"] = user_keys["gemini"]
    elif "google" in user_keys and "gemini" not in user_keys:
      user_keys["gemini"] = user_keys["google"]

    # ── Real-time provider resolution: look up which provider owns this model ──
    from app.providers.registry import provider_registry
    schema.model = provider_registry.remap_model(schema.model)
    # MED-4 FIX: use a local variable instead of mutating the Pydantic schema object.
    # Mutating schema.model is non-idiomatic and can cause subtle bugs if FastAPI
    # re-validates the request or the value is read in a different code path.
    active_model = schema.model
    resolved_prov = None
    for k in api_keys:
        if k.status == "VERIFIED" and k.available_models:
            prov_name = (getattr(k, "provider_name", "") or "").lower()
            if prov_name == "gemini":
                prov_name = "google"
            # CRIT-3 FIX (corrected): available_models is Column(JSON), so SQLAlchemy returns
            # a Python list directly in normal operation. However, legacy rows written before
            # this fix may contain a raw JSON string. Handle both forms defensively.
            try:
                raw = k.available_models
                if isinstance(raw, list):
                    models_list = raw
                elif isinstance(raw, str):
                    models_list = json.loads(raw)
                else:
                    models_list = []
            except (json.JSONDecodeError, TypeError, ValueError):
                models_list = []
            if active_model in models_list:
                resolved_prov = prov_name
                break

    # Fallback: keyword-based inference if model not found in any provider's live list
    if not resolved_prov:
        resolved_prov = resolve_provider_from_model(active_model)

    final_key = user_keys.get(resolved_prov) or getattr(settings, f"{resolved_prov.upper()}_API_KEY", None)
    if not final_key and resolved_prov == "google":
        final_key = user_keys.get("gemini")

    key_found = bool(final_key and not str(final_key).startswith("mock_"))

    # ── Auto Key Fallback: if requested provider key missing, fallback to any valid available key ──
    if not key_found:
        available_fallback = None
        fallback_order = [
            ("google", user_keys.get("google") or user_keys.get("gemini") or settings.GEMINI_API_KEY, settings.GEMINI_MODEL),
            ("groq", user_keys.get("groq") or settings.GROQ_API_KEY, settings.GROQ_MODEL),
            ("openai", user_keys.get("openai") or settings.OPENAI_API_KEY, settings.OPENAI_MODEL or "gpt-4o-mini"),
            ("openrouter", user_keys.get("openrouter") or settings.OPENROUTER_API_KEY, settings.OPENROUTER_MODEL),
        ]
        for cand_prov, cand_key, cand_model in fallback_order:
            if cand_key and not str(cand_key).strip().startswith("mock_"):
                available_fallback = (cand_prov, cand_key, cand_model)
                break

        if available_fallback:
            resolved_prov, final_key, active_model = available_fallback   # MED-4 FIX: local var
            key_found = True
            logger.info(f"Auto-fallback active: using provider {resolved_prov} with model {active_model}")


    # ── Chat history trimming ──────────────────────────────────────
    _MAX_HISTORY_MESSAGES = 60       # 30 turn pairs
    _MAX_HISTORY_CHARS    = 60_000   # ~15k tokens at 4 chars/token

    # Step 1: apply hard turn cap — take the N most recent messages
    db_messages_trimmed = list(db_messages[-_MAX_HISTORY_MESSAGES:]) if len(db_messages) > _MAX_HISTORY_MESSAGES else list(db_messages)

    # Step 2: apply character budget — drop oldest messages until under budget
    _total_chars = sum(len(m.content or "") for m in db_messages_trimmed)
    while _total_chars > _MAX_HISTORY_CHARS and len(db_messages_trimmed) > 2:
        removed = db_messages_trimmed.pop(0)
        _total_chars -= len(removed.content or "")

    if len(db_messages_trimmed) < len(db_messages):
        logger.info(
            f"[HistoryTrim] Trimmed chat history: {len(db_messages)} → "
            f"{len(db_messages_trimmed)} messages (chars={_total_chars})"
        )

    langchain_messages = []
    for msg in db_messages_trimmed:
      c = _re.sub(r"\[System Context:[^\]]*\]\s*", "", msg.content or "")
      c = _re.sub(r"\[System Context\]\s*", "", c)
      c = _re.sub(r"\[User Location Context:[^\]]*\]\s*", "", c)
      # Strip the [Uploaded Document:] tag from history — actual content is
      # injected separately as inline_doc_context below.
      c = _re.sub(r"\[Uploaded Document:[^\]]*\]\s*", "", c).strip()
      if msg.role == "user":
        langchain_messages.append(HumanMessage(content=c))
      elif msg.role == "assistant":
        langchain_messages.append(AIMessage(content=c))

    _IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tiff", ".heic", ".heif"}

    # ── Chat-upload inline context: extract doc text directly from disk ────────
    # When a user attaches a file in chat, the background vectorisation hasn't
    # finished yet when this handler runs.  The previous approach polled the DB
    # (broken: SQLAlchemy identity-map cache returns stale objects) and checked
    # status (broken: auto-heal marks new docs 'failed' immediately).
    #
    # New approach: detect the [Uploaded Document:] tag, open a FRESH DB session,
    # find only the files attached to this message (regardless of status), and
    # extract their text directly from disk so the LLM can answer immediately
    # without waiting for vectorisation. Never inject unrelated recent files.
    import re as _chat_re
    import unicodedata as _unicodedata
    import pathlib as _pathlib

    def _sanitize_fn(raw_name: str) -> str:
        s = _unicodedata.normalize('NFKD', raw_name).encode('ascii', 'ignore').decode('ascii')
        s = _pathlib.Path(s).name
        return _chat_re.sub(r'[^a-zA-Z0-9_.\-]', '_', s) or 'upload'

    _upload_tag_match = _chat_re.search(
        r"\[Uploaded Document:\s*([^\]]+)\]", schema.content or ""
    )
    _inline_doc_context: str = ""
    _inline_parts: list = []
    _recent_docs: list = []

    from app.models.document import Document as _DocModel
    from sqlalchemy import desc as _desc
    from app.core.database import AsyncSessionLocal as _FreshSession
    from app.services.parser_service import ParserService as _PS

    # Detect files either from [Uploaded Document:] tag or from user_docs attached to this chat
    _uploaded_names_raw = []
    if _upload_tag_match:
        _uploaded_names_raw = [
            n.strip() for n in _upload_tag_match.group(1).split(",") if n.strip()
        ]
        logger.info(f"[ChatUpload] Detected upload tag — filenames: {_uploaded_names_raw}")

    # Build candidate names set (raw, sanitized, lowercase, and space↔underscore variants)
    _candidate_names = set()
    for _n in _uploaded_names_raw:
        _candidate_names.add(_n)                          # original name as sent by frontend
        _candidate_names.add(_sanitize_fn(_n))            # sanitized (underscores etc.)
        _candidate_names.add(_n.lower())
        _candidate_names.add(_sanitize_fn(_n).lower())
        # Also add space↔underscore variant for names like "My Report.pdf" → "My_Report.pdf"
        _candidate_names.add(_n.replace(" ", "_"))
        _candidate_names.add(_n.replace("_", " "))

    try:
        async with _FreshSession() as _fresh_db:
            _filters = [_DocModel.user_id == current_user.id]
            if _candidate_names:
                # Primary match is the explicit attachment list. Keep the chat
                # scope whenever it is known so a duplicate filename in another
                # conversation cannot be pulled into this request.
                _name_match = _DocModel.filename.in_(list(_candidate_names))
                if chat_id:
                    _name_match = _name_match & (_DocModel.chat_id == chat_id)

                _filters.append(_name_match)
                _fresh_result = await _fresh_db.execute(
                    select(_DocModel).where(*_filters).order_by(_desc(_DocModel.uploaded_at))
                )
                _all_matches = _fresh_result.scalars().all()
                logger.info(f"[ChatUpload] Fresh-session found {len(_all_matches)} doc(s) for targets (names={_candidate_names}, chat_id={chat_id})")

                # Deduplicate: keep only the most recent per filename
                _seen_names: set = set()
                for _d in _all_matches:
                    if _d.filename not in _seen_names:
                        _seen_names.add(_d.filename)
                        _recent_docs.append(_d)

            from app.core.storage_service import storage_service, is_s3_uri
            for _rdoc in _recent_docs:
                logger.info(
                    f"[ChatUpload] Doc '{_rdoc.filename}' status={_rdoc.status} "
                    f"path={_rdoc.storage_path}"
                )
                if not await storage_service.async_exists(_rdoc.storage_path):
                    logger.warning(f"[ChatUpload] File missing on storage: {_rdoc.storage_path}")
                    continue
                _fext = os.path.splitext(_rdoc.storage_path or _rdoc.filename or "")[1].lower()
                if _fext in _IMAGE_EXTENSIONS:
                    continue  # images handled via vision path
                try:
                    _ftype = _rdoc.file_type or _fext.lstrip(".")
                    async with storage_service.materialize_file(
                        _rdoc.storage_path, suffix=_fext
                    ) as _local_doc_path:
                        _raw_text = await asyncio.to_thread(
                            _PS.extract_text, _local_doc_path, _ftype
                        )
                    if _raw_text and _raw_text.strip():
                        _safe_text = sanitize_external_content(_raw_text.strip())
                        _truncated = _safe_text[:40_000]
                        _inline_parts.append(
                            f"=== Uploaded Document: {_rdoc.filename} ===\n{_truncated}"
                        )
                        logger.info(
                            f"[ChatUpload] ✓ Inline text extracted for '{_rdoc.filename}' "
                            f"({len(_truncated)} chars)"
                        )
                    else:
                        logger.warning(f"[ChatUpload] extract_text returned empty for '{_rdoc.filename}'")
                except Exception as _ex:
                    logger.warning(
                        f"[ChatUpload] Text extraction failed for '{_rdoc.filename}': {_ex}"
                    )
    except Exception as _fresh_err:
        logger.warning(f"[ChatUpload] Fresh-session lookup failed (non-fatal): {_fresh_err}")

    if _inline_parts:
        _inline_doc_context = "\n\n".join(_inline_parts)
        logger.info(f"[ChatUpload] inline_doc_context ready ({len(_inline_doc_context)} chars)")
    elif _upload_tag_match or (user_docs and any(d.chat_id == chat_id for d in user_docs)):
        logger.warning(f"[ChatUpload] inline_doc_context is EMPTY — LLM will get no document content")

    # Build uploaded_file_paths: include docs available in local or S3 storage
    uploaded_file_paths = []
    _all_candidate_docs = list(user_docs)
    for _d in _recent_docs:
        if not any(cd.id == _d.id for cd in _all_candidate_docs):
            _all_candidate_docs.append(_d)

    from app.core.storage_service import storage_service as _doc_storage
    for doc in _all_candidate_docs:
        if (
            doc.storage_path
            and await _doc_storage.async_exists(doc.storage_path)
            and not any(doc.storage_path.lower().endswith(ext) for ext in _IMAGE_EXTENSIONS)
        ):
            if doc.storage_path not in uploaded_file_paths:
                uploaded_file_paths.append(doc.storage_path)

    initial_state = {
        "messages": langchain_messages,
        "active_model": active_model,   # MED-4 FIX: use local variable, not mutated schema
        "user_id": current_user.id,

        "chat_id": chat_id,
        "retrieved_documents": [],
        "metrics": {},
        "response_text": "",
        "steps": [],
        "images": [{"base64": img.base64, "mimeType": img.mimeType} for img in (schema.images or [])],
        "intent":               INTENT_NORMAL_CHAT,
        "allowed_tools":        [],
        "routing_next_step":    None,
        "is_private_doc_query": False,
        "no_doc_answer":        False,
        "memory_write_content":  None,
        "memory_write_category": None,
        "uploaded_file_paths":   uploaded_file_paths,
        # Inline text extracted directly from just-uploaded docs that are still
        # being vectorised — bypasses the vector-store when RAG isn't ready yet.
        "inline_doc_context":    _inline_doc_context,
        "tool_calls":            [],
        "pending_tool_approvals": [],
        "tool_dag":              None,
        "tool_execution_results": None,
        "reflection_feedback":   None,
        "reflection_passed":     True,
        "iteration_count":       0,
        "tool_cycle_count":      0,
        "reflection_count":      0,
        "tokens_used":           0,
        "estimated_cost_usd":    0.0,
        "budget_exceeded":       False,
        "budget_reason":         None,
        "source_documents":      [],
        "detected_language":     None,
        "language_mode":         None,
        "generation_mode":       None,
        "execution_trace":       [],
        "semantic_status":       {},
        "memory_status":         {},
        "web_status":            {},
        "inconsistencies":       [],
        "client_time":           client_time_header,
        "client_location":       client_location_header,
        "resolved_query":        None,
        "original_query":        None,
        "sub_questions":         [],
        "plan":                  None,
        "current_plan_step":     0,
        "needs_retrieval":       False,
        "document_relevance":    "no_docs",
        "retrieval_retry_count": 0,
        "retrieval_confidence":  1.0,
        "is_ambiguous":          False,
        "clarification_question": None,
        "model_used":            active_model,
        "provider_used":         resolved_prov,
        "model_tier":            None,
        "is_fallback":           False,
        "verified_response":     None,
        "has_hallucination_risk": False,
        "answer_confidence":     None,
        "search_mode":           schema.search_mode,
        # Entity search task: None initially; populated by classify_intent_node
        # on first WEB_SEARCH turn and updated with constraints on follow-up turns.
        "entity_search_task":    None,
    }

  except HTTPException:
    raise
  except Exception as preflight_err:
    err_detail = str(preflight_err) or "Failed to initialize response generator"
    logger.error(f"Error during stream_agent_message preflight setup: {preflight_err}\n{traceback.format_exc()}")
    async def sse_preflight_error():
      yield f"data: {json.dumps({'event': 'error', 'detail': err_detail})}\n\n"
      yield "data: [DONE]\n\n"
    return StreamingResponse(sse_preflight_error(), media_type="text/event-stream")

  async def sse_event_stream():
    # BUG-8: use INFO not ERROR for normal lifecycle events
    logger.info("STREAM GENERATOR STARTED")
    request_tool_registry = None
    try:
      if not key_found:
          err_msg = f"Authentication failed - Missing or invalid API key for provider {(resolved_prov or 'unknown').upper()}. Configure it in Settings."
          logger.error(f"YIELDING AUTH ERROR: {err_msg}")
          try:
              from app.core.database import AsyncSessionLocal
              async with AsyncSessionLocal() as err_db:
                  await ChatService.save_message(
                      db=err_db,
                      chat_id=chat_id,
                      role="assistant",
                      content=f"⚠️ **{err_msg}**",
                      parent_id=user_msg.id,
                  )
          except Exception as _err_save_ex:
              logger.warning(f"Could not persist auth error message: {_err_save_ex}")

          yield f"data: {json.dumps({'event': 'error', 'detail': err_msg})}\n\n"
          yield "data: [DONE]\n\n"
          return

      queue = asyncio.Queue()
      metrics_store = {}

      async def on_token_callback(token: str):
        await queue.put({"event": "chunk", "text": token})

      async def on_step_callback(step_name: str):
        await queue.put({"event": "step", "step": step_name})

      async def on_metrics_callback(metrics: dict):
        metrics_store.update(metrics)
        await queue.put({"event": "metrics", "metrics": metrics})

      async def on_routing_callback(routing: dict):
        """Forward the graph's safe routing summary as a live SSE event."""
        await queue.put({"event": "routing", **routing})

      # BUG-5d FIX: Instantiate RequestTelemetry per-request and pass it through
      # config so graph nodes can call record_routing / record_llm / record_evidence.
      # finalize() is called after graph completion and emits a structured JSON log.
      _request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
      _telemetry = None
      try:
        from app.core.telemetry import RequestTelemetry
        _telemetry = RequestTelemetry(
          request_id=_request_id,
          user_id=str(current_user.id),
          chat_id=chat_id,
        )
      except Exception as _tel_init_err:
        logger.warning(f"RequestTelemetry init failed (non-fatal): {_tel_init_err}")

      config = {
          "recursion_limit": max(5, int(getattr(settings, "AGENT_RECURSION_LIMIT", 40))),
          "configurable": {
              "thread_id": f"{current_user.id}:{chat_id}",
              "user_id": current_user.id,
               "is_admin": getattr(current_user, "role", "user") == "admin",
              "chat_id": chat_id,
              "memories": memories,
              "on_token": on_token_callback,
              "on_step": on_step_callback,
               "on_routing": on_routing_callback,
              "on_metrics": on_metrics_callback,
              "telemetry": _telemetry,  # BUG-5d: nodes read this via config["configurable"]["telemetry"]
              # Always pass the primary resolved key for google/gemini (they share a key)
              "gemini_api_key": (final_key if resolved_prov in ["google", "gemini"] else None) or user_keys.get("gemini") or user_keys.get("google"),
              "google_api_key": (final_key if resolved_prov in ["google", "gemini"] else None) or user_keys.get("google") or user_keys.get("gemini"),
              # Pass the resolved key for its provider, plus all other user keys
              "groq_api_key":       (final_key if resolved_prov == "groq" else None) or user_keys.get("groq"),
              "openrouter_api_key": (final_key if resolved_prov == "openrouter" else None) or user_keys.get("openrouter"),
              "openai_api_key":     (final_key if resolved_prov == "openai" else None) or user_keys.get("openai"),
              "anthropic_api_key":  (final_key if resolved_prov == "anthropic" else None) or user_keys.get("anthropic"),
              "deepseek_api_key":   (final_key if resolved_prov == "deepseek" else None) or user_keys.get("deepseek"),
              "alibaba_api_key":    (final_key if resolved_prov == "alibaba" else None) or user_keys.get("alibaba"),
              "glm_api_key":        (final_key if resolved_prov == "glm" else None) or user_keys.get("glm"),
              "uploaded_file_paths": uploaded_file_paths,
              # ── Search provider keys ───────────────────────────────────────────────────
              # Full merged dict (DB-decrypted + x-api-keys header) so that
              # unified_web_search() in nodes.py can pick Tavily/SerpAPI/Exa.
              "api_keys": user_keys,
          }
      }

      # Ensure user's remote MCP servers are loaded and synchronized in ToolRegistry
      try:
          from app.tools.registry import ToolRegistry
          request_tool_registry = ToolRegistry()
          await request_tool_registry.sync_remote_servers(str(current_user.id))
          config["configurable"]["tool_registry"] = request_tool_registry
      except Exception as _mcp_sync_err:
          # BUG-5 FIX: Fail-open — local tools + previously cached MCP tools still work.
          # Include user_id for debugging stale MCP server records.
          logger.warning(
              f"[MCP] Failed to sync remote MCP servers for user={current_user.id} "
              f"(fail-open, local tools still available): {_mcp_sync_err}"
          )

      logger.info("STARTING GRAPH TASK...")
      async def _run_graph_with_persistence():
          # Preserve test monkeypatches on agent_graph.ainvoke while using
          # durable AsyncSqliteSaver checkpointing in normal runtime execution.
          ainvoke_fn = getattr(agent_graph, "ainvoke", None)
          is_default_graph = (
              not hasattr(agent_graph, "assert_called")
              and not hasattr(ainvoke_fn, "assert_called")
              and getattr(ainvoke_fn, "__name__", "") == "_safe_ainvoke"
          )
          if not is_default_graph:
              return await agent_graph.ainvoke(initial_state, config)
          # Separate checkpointer initialization from graph execution so a
          # runtime LLM/node failure never re-executes the turn on MemorySaver.
          sqlite_cm = None
          persistent_graph = None
          try:
              from app.agent.graph import get_agent_graph_with_sqlite
              sqlite_cm = get_agent_graph_with_sqlite()
              persistent_graph = await sqlite_cm.__aenter__()
          except Exception as sqlite_err:
              sqlite_cm = None
              logger.warning(f"[AgentGraph] SQLite checkpointer unavailable ({sqlite_err}), using MemorySaver graph")
              return await agent_graph.ainvoke(initial_state, config)
          try:
              return await persistent_graph.ainvoke(initial_state, config)
          finally:
              if sqlite_cm is not None:
                  await sqlite_cm.__aexit__(None, None, None)

      task = asyncio.create_task(_run_graph_with_persistence())

      # Send initial process step event to frontend
      yield f"data: {json.dumps({'event': 'step', 'step': 'Reading query & context...'})}\n\n"

      # ── MASTER TIMEOUT GUARD ─────────────────────────────────────────────────
      # If the LLM or any pipeline node hangs silently (no error, no chunks),
      # we must cancel the task so the frontend doesn't show "Thinking" forever.
      # 120 s is generous enough for multi-step MCP + RAG + reflection chains.
      GRAPH_TIMEOUT_SECONDS = 120
      MAX_TOTAL_SECONDS = max(
          float(GRAPH_TIMEOUT_SECONDS),
          float(getattr(settings, "AGENT_MAX_TOTAL_SECONDS", 180.0)),
      )

      # GAP-1 FIX: Check for client disconnect inside the queue loop.
      # When the browser tab closes mid-stream, cancel the graph task to avoid
      # wasting LLM tokens and compute.
      loop = asyncio.get_running_loop()
      graph_deadline = loop.time() + GRAPH_TIMEOUT_SECONDS
      hard_deadline = loop.time() + MAX_TOTAL_SECONDS
      streamed_text = ""
      timed_out = False
      while not task.done() or not queue.empty():
        try:
          # ── Hard-deadline & idle-deadline check ───────────────────────────
          remaining = min(graph_deadline - loop.time(), hard_deadline - loop.time())
          if remaining <= 0:
            is_hard_cap = (hard_deadline - loop.time()) <= 0
            logger.error(
                "Graph task exceeded %s timeout for chat_id=%s — cancelling.",
                f"{MAX_TOTAL_SECONDS}s hard wall-clock" if is_hard_cap else f"{GRAPH_TIMEOUT_SECONDS}s idle",
                chat_id,
            )
            task.cancel()
            try:
                _, pending = await asyncio.wait({task}, timeout=5.0)
                if pending:
                    logger.warning("Timed-out graph task did not stop within 5s for chat_id=%s", chat_id)
            except (asyncio.CancelledError, Exception):
                pass
            yield f"data: {json.dumps({'event': 'error', 'detail': 'Request timed out. The model took too long to respond. Please try again.'})}\n\n"
            timed_out = True
            break

          # Check if client disconnected mid-stream
          if await request.is_disconnected():
            logger.info(f"Client disconnected for chat_id={chat_id} — cancelling graph task")
            task.cancel()
            # HIGH-4 FIX: bounded wait so CancelledError propagates cleanly
            # without hanging forever on an uninterruptible dependency.
            try:
                await asyncio.wait({task}, timeout=5.0)
            except (asyncio.CancelledError, Exception):
                pass
            return

          # Event-driven queue fetch with deadline-aware timeout
          keepalive_window = max(5.0, float(getattr(settings, "SSE_KEEPALIVE_INTERVAL_SECONDS", 25.0)))
          get_task = asyncio.create_task(queue.get())
          done_set, _ = await asyncio.wait(
              [get_task, task],
              return_when=asyncio.FIRST_COMPLETED,
              timeout=min(remaining, keepalive_window),
          )

          if get_task in done_set:
            chunk = get_task.result()
            if isinstance(chunk, dict) and chunk.get("event") == "chunk":
              streamed_text += str(chunk.get("text") or "")
            yield f"data: {json.dumps(chunk)}\n\n"
            queue.task_done()
            # Batch drain any additional tokens already queued to eliminate latency
            while not queue.empty():
              extra = queue.get_nowait()
              if isinstance(extra, dict) and extra.get("event") == "chunk":
                streamed_text += str(extra.get("text") or "")
              yield f"data: {json.dumps(extra)}\n\n"
              queue.task_done()
            # Each yielded chunk refreshes the deadline (model IS responding)
            graph_deadline = loop.time() + GRAPH_TIMEOUT_SECONDS  # BUG-3 FIX: use already-captured loop, not deprecated get_event_loop()
          elif task in done_set:
            # Graph task completed — cancel pending queue get if not finished
            if not get_task.done():
              get_task.cancel()
              # MED-6 FIX: await to suppress 'Task exception was never retrieved' warnings
              try:
                  await get_task
              except (asyncio.CancelledError, Exception):
                  pass

            # Drain any remaining buffered tokens instantly
            while not queue.empty():
              chunk = queue.get_nowait()
              if isinstance(chunk, dict) and chunk.get("event") == "chunk":
                streamed_text += str(chunk.get("text") or "")
              yield f"data: {json.dumps(chunk)}\n\n"
              queue.task_done()
            break
          else:
            # asyncio.wait timed out (neither queue nor task finished in keepalive window).
            # Emit an SSE comment heartbeat so AWS ELB/ALB 60s idle timeouts never drop the stream.
            if not get_task.done():
              get_task.cancel()
              # MED-6 FIX: await to suppress warnings
              try:
                  await get_task
              except (asyncio.CancelledError, Exception):
                  pass
            yield ": keepalive\n\n"

        except Exception as err:
          logger.error(f"ERROR IN QUEUE LOOP: {err}")
          yield f"data: {json.dumps({'event': 'error', 'detail': str(err)})}\n\n"
          break

      # ── Extract graph result after the streaming loop finishes ───────────────
      # final_state and response_content must be defined before telemetry / DB save blocks.
      final_state = None
      response_content = ""
      if not timed_out:
          try:
              final_state = task.result()
          except Exception as _task_result_err:
              logger.error(f"Error retrieving graph task result: {_task_result_err}")
              final_state = {}
      if isinstance(final_state, dict):
          response_content = (
              final_state.get("response_text")
              or final_state.get("answer")
              or final_state.get("output")
              or ""
          )

      logger.info("GRAPH TASK COMPLETED, SAVING ASSISTANT MESSAGE...")
      try:
          from app.core.cache_service import get_all_cache_stats
          _telemetry.attach_cache_stats(get_all_cache_stats())
          _tel_payload = _telemetry.finalize()
          logger.debug(f"Telemetry finalized: total_latency_ms={_tel_payload.get('total_latency_ms')}ms")
      except Exception as _tel_fin_err:
          logger.warning(f"Telemetry finalize failed (non-fatal): {_tel_fin_err}")


      # ── Persist telemetry record to DB for analytics dashboard ────────────
      # Every completed request writes one TelemetryRecord so the analytics
      # endpoints can query real historical data.
      if _telemetry is not None and isinstance(final_state, dict):
        try:
          import time as _time_mod
          from app.models.telemetry import TelemetryRecord
          from app.core.database import AsyncSessionLocal
          _fs = final_state  # alias for readability
          _hal_risk = "low"
          if _fs.get("has_hallucination_risk"):
              _hal_risk = "high"
          elif _fs.get("answer_confidence", 1.0) < 0.6:
              _hal_risk = "medium"
          _ev_verdict = None
          if _fs.get("verified_response"):
              _ev_verdict = "PASS"
          elif _fs.get("has_hallucination_risk"):
              _ev_verdict = "WARN"

          # Get routing info from cost tracker
          _routing_tier = _fs.get("model_tier") or "unknown"
          _complexity = None
          try:
              from app.routing.complexity_analyzer import analyze_complexity
              _last_q = _fs.get("resolved_query") or ""
              if _last_q:
                  _cx = analyze_complexity(_last_q)
                  _complexity = _cx.complexity_score
          except Exception:
              pass

          # Estimate cost
          _tok = getattr(_telemetry, "token_estimate", 0) or 0
          _cost = 0.0
          try:
              from app.routing.model_profiles import get_profile_for_model
              _m = _fs.get("model_used") or _fs.get("active_model") or schema.model
              _prf = get_profile_for_model(_m)
              if _prf and _tok > 0:
                  _cost = round(_tok * (_prf.cost_per_1k_tokens / 1000.0), 8)
          except Exception:
              pass

          _rec = TelemetryRecord(
              request_id=getattr(_telemetry, "request_id", str(chat_id) + "_" + str(int(_time_mod.time()))),
              user_id=str(current_user.id),  # BUG-1 FIX: user_id was undefined; use current_user.id
              chat_id=str(chat_id),
              intent=_fs.get("intent"),
              model_used=_fs.get("model_used") or _fs.get("active_model") or schema.model,
              provider=_fs.get("provider_used") or resolved_prov,
              model_tier=_routing_tier,
              routing_version="1.0.0",
              user_override=True,  # model came from user selection in this version
              complexity_score=_complexity,
              needs_retrieval=_fs.get("needs_retrieval"),
              chunks_retrieved=len([x for x in (_fs.get("retrieved_documents") or []) if x.get("type") == "chunk"]),
              graph_evidence_count=_fs.get("graph_evidence_count") or 0,
              retrieval_confidence=_fs.get("retrieval_confidence"),
              retrieval_retries=_fs.get("retrieval_retry_count") or 0,
              llm_latency_ms=getattr(_telemetry, "llm_latency_ms", None),
              total_latency_ms=getattr(_telemetry, "total_latency_ms", None),
              token_estimate=_tok,
              estimated_cost_usd=_cost,
              answer_confidence=_fs.get("answer_confidence"),
              hallucination_risk=_hal_risk,
              evidence_verdict=_ev_verdict,
              reflection_passed=_fs.get("reflection_passed"),
              generation_mode=_fs.get("generation_mode"),
              is_fallback=bool(_fs.get("is_fallback", False)),
              prompt_version="3.1.0",
              embedding_version="1.0.0",
              created_at=_time_mod.time(),
          )

          async with AsyncSessionLocal() as _tel_db:
              _tel_db.add(_rec)
              await _tel_db.commit()
        except Exception as _persist_tel_err:
          logger.debug(f"[Telemetry] DB persist failed (non-fatal): {_persist_tel_err}")


      # Compile full runtime execution trace & Dev HUD metrics
      if isinstance(final_state, dict):

        metrics_store.update({
            "model_used": final_state.get("model_used") or final_state.get("active_model") or schema.model,
            "provider_used": final_state.get("provider_used") or resolved_prov,
            # Use the server-observed request duration so the chat disclosure
            # still has a real elapsed time when optional telemetry is absent.
            "latency_ms": max(1, round((time.perf_counter() - request_started_at) * 1000)),
            "cost_estimate": 0.0,
            "tokens_input": getattr(_telemetry, "token_estimate", 0) if _telemetry else 0,
            "tokens_output": len(response_content) // 4,
            "execution_trace": final_state.get("execution_trace", []),
            "semantic_status": final_state.get("semantic_status", {}),
            "memory_status": final_state.get("memory_status", {}),
            "web_status": final_state.get("web_status", {}),
            "inconsistencies": final_state.get("inconsistencies", []),
            "source_documents": final_state.get("source_documents", []),
            "retrieved_context": final_state.get("retrieved_documents", []),
            "steps": final_state.get("steps", []),
            "generation_mode": final_state.get("generation_mode"),
            "intent": final_state.get("intent"),
            "routing_next_step": final_state.get("routing_next_step"),
            "is_private_doc_query": final_state.get("is_private_doc_query", False),
            "pending_tool_approvals": final_state.get("pending_tool_approvals", []),
            "tool_cycle_count": final_state.get("tool_cycle_count", 0),
            "reflection_count": final_state.get("reflection_count", 0),
            "tokens_used": final_state.get("tokens_used", 0),
            "estimated_cost_usd": final_state.get("estimated_cost_usd", 0.0),
            "budget_exceeded": final_state.get("budget_exceeded", False),
            "budget_reason": final_state.get("budget_reason"),
        })

      if isinstance(final_state, dict):
        for approval in final_state.get("pending_tool_approvals", []) or []:
          yield f"data: {json.dumps({'event': 'tool_approval_required', 'approval': approval})}\n\n"

      # If post-stream sanitization or evidence_checker modified the answer
      # (even if stripped to empty), emit a replace event so the live UI
      # matches the verified DB message; if nothing was streamed (e.g. budget
      # stop before token output), emit chunk.
      if not timed_out:
        if streamed_text and response_content.strip() != streamed_text.strip():
          yield f"data: {json.dumps({'event': 'replace', 'text': response_content})}\n\n"
        elif not streamed_text and response_content:
          yield f"data: {json.dumps({'event': 'chunk', 'text': response_content})}\n\n"

      # Yield runtime telemetry metrics payload to frontend right before DB save
      yield f"data: {json.dumps({'event': 'metrics', 'metrics': metrics_store})}\n\n"

      try:
        from app.core.database import AsyncSessionLocal, get_db
        get_db_override = request.app.dependency_overrides.get(get_db)
        tc_payload = final_state.get("tool_calls") if isinstance(final_state, dict) else None
        if tc_payload:
          metrics_store["tool_calls"] = tc_payload

        if get_db_override:
          async for test_db in get_db_override():
            await ChatService.save_message(
                db=test_db,
                chat_id=chat_id,
                role="assistant",
                content=response_content,
                parent_id=user_msg.id,
                tool_calls=tc_payload or None,
                developer_metrics=metrics_store or None
            )
            if is_first_message:
              auto_title = ChatService.generate_short_descriptive_title(schema.content)
              await ChatService.update_chat_title(test_db, chat_id, current_user.id, auto_title)
              # BUG-8 FIX: was logger.error() — not an error
              logger.info(f"YIELDING TITLE EVENT: {auto_title}")
              yield f"data: {json.dumps({'event': 'title', 'title': auto_title})}\n\n"
            break
        else:
          async with AsyncSessionLocal() as save_db:
            await ChatService.save_message(
                db=save_db,
                chat_id=chat_id,
                role="assistant",
                content=response_content,
                parent_id=user_msg.id,
                tool_calls=tc_payload or None,
                developer_metrics=metrics_store or None
            )

            if is_first_message:
              auto_title = ChatService.generate_short_descriptive_title(schema.content)
              await ChatService.update_chat_title(save_db, chat_id, current_user.id, auto_title)
              # BUG-8 FIX: was logger.error() — not an error
              logger.info(f"YIELDING TITLE EVENT: {auto_title}")
              yield f"data: {json.dumps({'event': 'title', 'title': auto_title})}\n\n"

        from app.services.memory_service import MemoryService
        background_tasks.add_task(
            MemoryService.extract_and_save_memories,
            user_id=current_user.id,
            chat_id=chat_id,
            user_content=schema.content,
            assistant_content=response_content
        )
      except Exception as save_err:
        logger.error(f"Failed to persist assistant message or process final state: {traceback.format_exc()}")
        yield f"data: {json.dumps({'event': 'error', 'detail': str(save_err)})}\n\n"


      # BUG-8 FIX: was logger.error() — not an error
      logger.info("YIELDING DONE")
      yield "data: [DONE]\n\n"
    except Exception as stream_err:
      logger.error(f"CRITICAL UNCAUGHT EXCEPTION IN sse_event_stream: {traceback.format_exc()}")
      yield f"data: {json.dumps({'event': 'error', 'detail': str(stream_err)})}\n\n"
      yield "data: [DONE]\n\n"
    finally:
      if request_tool_registry is not None:
        try:
          await request_tool_registry.shutdown()
        except Exception as cleanup_error:
          logger.warning("[MCP] Request registry cleanup failed: %s", type(cleanup_error).__name__)

  # BUG-8 FIX: was logger.error() — not an error
  logger.info(">>> RETURNING STREAMING RESPONSE <<<")
  return StreamingResponse(sse_event_stream(), media_type="text/event-stream")


@router.post("/{chat_id}/share", response_model=ChatOut)
async def share_chat(
    chat_id: str,
    schema: ChatShareUpdate,
    current_user: UserOut = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
  chat = await ChatService.toggle_chat_share(
    db, chat_id, current_user.id,
    schema.is_shared,
    is_live=schema.is_live or False
  )
  if not chat:
    raise HTTPException(status_code=404, detail="Conversation session not found")
  return chat
