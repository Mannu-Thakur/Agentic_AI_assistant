"""
app/agents/node_helpers.py — Shared LLM utilities for all sub-agents

Uses the same provider instances already initialised in nodes.py
to avoid re-instantiating and to reuse existing connection pooling.
Safe lazy import prevents circular import at module load time.
"""
from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("agents.helpers")


def _default_model() -> str:
    from app.core.config import settings
    return settings.GEMINI_MODEL


def _is_usable_key(key: Optional[str]) -> bool:
    return bool(key and str(key).strip() and not str(key).strip().startswith("mock_"))


def _get_provider_and_key(model: str, api_keys: Dict[str, str]):
    """
    Resolve provider + API key using the same routing logic as nodes.get_provider().
    Checks Groq model families (e.g. openai/gpt-oss-20b) before generic 'gpt'.
    """
    from app.agent.nodes import get_provider
    from app.core.config import settings

    provider = get_provider(model)
    m = (model or "").lower()

    if "openrouter/" in m or m == "openrouter":
        env_key = settings.OPENROUTER_API_KEY or os.getenv("OPENROUTER_API_KEY", "")
        user_key = api_keys.get("openrouter") or env_key
    elif any(x in m for x in ("gpt-oss", "groq", "llama", "mixtral", "gemma", "qwen")):
        env_key = settings.GROQ_API_KEY or os.getenv("GROQ_API_KEY", "")
        user_key = api_keys.get("groq") or env_key
    elif "gemini" in m or "google" in m:
        env_key = settings.GEMINI_API_KEY or os.getenv("GOOGLE_API_KEY", "")
        user_key = api_keys.get("google") or api_keys.get("gemini") or env_key
    elif "gpt" in m or "o1-" in m or "o3" in m or "o4" in m:
        env_key = settings.OPENAI_API_KEY or os.getenv("OPENAI_API_KEY", "")
        user_key = api_keys.get("openai") or env_key
    elif "claude" in m:
        env_key = os.getenv("ANTHROPIC_API_KEY", "") or settings.OPENROUTER_API_KEY or ""
        user_key = api_keys.get("anthropic") or api_keys.get("openrouter") or env_key
    else:
        env_key = settings.GEMINI_API_KEY or os.getenv("GOOGLE_API_KEY", "")
        user_key = api_keys.get("google") or api_keys.get("gemini") or env_key

    return provider, user_key or ""


def _build_candidate_chain(model: Optional[str], api_keys: Dict[str, str]) -> List[Tuple[Any, str, str]]:
    """Build ordered (provider, model_id, api_key) candidates with multi-provider fallback."""
    from app.agent.nodes import (
        gemini_provider,
        groq_provider,
        openai_provider,
        openrouter_provider,
    )
    from app.core.config import settings

    requested = model or _default_model()
    candidates: List[Tuple[Any, str, str]] = []
    req_provider, req_key = _get_provider_and_key(requested, api_keys)
    if _is_usable_key(req_key):
        candidates.append((req_provider, requested, req_key))

    fallback_specs = [
        (
            gemini_provider,
            settings.GEMINI_MODEL,
            api_keys.get("google") or api_keys.get("gemini") or settings.GEMINI_API_KEY or os.getenv("GOOGLE_API_KEY", ""),
        ),
        (
            groq_provider,
            settings.GROQ_MODEL,
            api_keys.get("groq") or settings.GROQ_API_KEY or os.getenv("GROQ_API_KEY", ""),
        ),
        (
            openai_provider,
            settings.OPENAI_MODEL or "gpt-4o-mini",
            api_keys.get("openai") or settings.OPENAI_API_KEY or os.getenv("OPENAI_API_KEY", ""),
        ),
        (
            openrouter_provider,
            settings.OPENROUTER_MODEL,
            api_keys.get("openrouter") or settings.OPENROUTER_API_KEY or os.getenv("OPENROUTER_API_KEY", ""),
        ),
    ]
    for prov, mod, key in fallback_specs:
        if _is_usable_key(key):
            candidates.append((prov, mod, key))

    seen = set()
    unique: List[Tuple[Any, str, str]] = []
    for prov, mod, key in candidates:
        sig = (type(prov).__name__, mod)
        if sig not in seen:
            seen.add(sig)
            unique.append((prov, mod, key))
    return unique


async def call_llm_simple(
    prompt: str,
    model: Optional[str] = None,
    api_keys: Optional[Dict[str, str]] = None,
    system: str = "You are a helpful AI assistant.",
    temperature: float = 0.2,
    max_tokens: int = 4096,
) -> str:
    """Call any supported LLM provider with automatic multi-provider fallback, returning text."""
    model = model or _default_model()
    keys = api_keys or {}

    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": prompt},
    ]

    candidates = _build_candidate_chain(model, keys)
    if not candidates:
        provider, api_key = _get_provider_and_key(model, keys)
        candidates = [(provider, model, api_key)]

    last_exc: Optional[Exception] = None
    for provider, cand_model, cand_key in candidates:
        try:
            resp = await provider.generate(
                messages=messages,
                model=cand_model,
                api_key=cand_key,
                temperature=temperature,
                max_tokens=max_tokens,
                tools=None,
            )

            if hasattr(resp, "content"):
                content = resp.content
            elif isinstance(resp, dict):
                content = resp.get("text") if resp.get("text") is not None else resp.get("content", str(resp))
            else:
                content = str(resp)

            if isinstance(content, list):
                content = "".join(
                    p.get("text", "") if isinstance(p, dict) else str(p)
                    for p in content
                )

            return str(content).strip()
        except Exception as exc:
            last_exc = exc
            logger.warning(f"[call_llm_simple] {type(provider).__name__}/{cand_model} failed: {exc}")
            continue

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("No LLM provider is configured for Mission Mode execution.")


async def call_llm_json(
    prompt: str,
    model: Optional[str] = None,
    api_keys: Optional[Dict[str, str]] = None,
    system: str = "Respond ONLY with valid JSON. No explanation, no markdown fences.",
    temperature: float = 0.0,
) -> Dict[str, Any]:
    """Call LLM and return parsed JSON. Returns {} on failure."""
    raw = await call_llm_simple(
        prompt=prompt,
        model=model,
        api_keys=api_keys,
        system=system,
        temperature=temperature,
    )
    cleaned = re.sub(r"^```(?:json)?\s*", "", raw.strip())
    cleaned = re.sub(r"\s*```$", "", cleaned.strip())
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as exc:
        logger.warning(f"[call_llm_json] JSON parse failed: {exc} | raw={raw[:300]!r}")
        m = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if m:
            try:
                return json.loads(m.group())
            except Exception:
                pass
        return {}
