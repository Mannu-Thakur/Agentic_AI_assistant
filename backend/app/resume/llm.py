"""
app/resume/llm.py — LLM interface for the Resume Builder.

Wraps the existing ProviderRegistry. Reuses BYOK keys.
Does NOT create any new provider connections.
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
from typing import Any, Dict, List, Optional

from app.core.config import settings

logger = logging.getLogger("app.resume.llm")

# Default model for resume operations — lightweight and fast
_DEFAULT_MODEL = settings.GEMINI_MODEL
_FALLBACK_MODELS = [settings.GROQ_MODEL, "gemini-3.6-flash"]

# Tracks the actual model that served the most recent call in the current async task
last_model_used: contextvars.ContextVar[str] = contextvars.ContextVar("resume_last_model_used", default="")


def _extract_json(text: str) -> Dict[str, Any]:
    """
    Robustly extract JSON from LLM output.
    Handles markdown code blocks, leading text, trailing garbage,
    and braces inside JSON string values.
    """
    # Strip markdown code fences
    text = re.sub(r"```(?:json)?\s*", "", text)
    text = re.sub(r"```\s*$", "", text, flags=re.MULTILINE)
    text = text.strip()

    # Try direct parse
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # Use JSONDecoder.raw_decode starting from the first '{' or '['
    decoder = json.JSONDecoder()
    for start_char in ("{", "["):
        idx = text.find(start_char)
        while idx != -1:
            try:
                obj, _ = decoder.raw_decode(text, idx)
                return obj
            except json.JSONDecodeError:
                idx = text.find(start_char, idx + 1)

    raise ValueError(f"Could not extract valid JSON from LLM response: {text[:200]}")


def _is_usable_key(key: Optional[str]) -> bool:
    return bool(key and str(key).strip() and not str(key).strip().startswith("mock_"))


def _build_llm_candidates(
    api_key: Optional[str],
    model: Optional[str],
    api_keys: Optional[Dict[str, str]] = None,
):
    """Build ordered, deduplicated (provider, model_id, api_key) fallback triples."""
    from app.providers.gemini import GeminiProvider
    from app.providers.groq import GroqProvider
    from app.providers.openai_provider import OpenAIProvider

    target_model = model or _DEFAULT_MODEL
    candidates = []
    seen: set[tuple[str, str]] = set()

    def add(provider_name: str, provider_factory, pmodel: str, pkey: Optional[str]):
        if not _is_usable_key(pkey):
            return
        clean_key = str(pkey).strip()
        sig = (provider_name, clean_key)
        if sig in seen:
            return
        seen.add(sig)
        candidates.append((provider_factory(), pmodel, clean_key))

    gemini_model = target_model if target_model.startswith("gemini") else settings.GEMINI_MODEL
    openai_model = (
        target_model
        if target_model.startswith(("gpt-", "o1", "o3", "o4"))
        else (settings.OPENAI_MODEL or "gpt-4o-mini")
    )

    if _is_usable_key(api_key):
        raw_key = str(api_key).strip()
        k_upper = raw_key.upper()
        if raw_key.startswith("gsk_") or "GROQ" in k_upper:
            add("groq", GroqProvider, settings.GROQ_MODEL, raw_key)
        elif raw_key.startswith("sk-or-") or "OPENROUTER" in k_upper:
            from app.providers.openrouter import OpenRouterProvider
            add("openrouter", OpenRouterProvider, settings.OPENROUTER_MODEL, raw_key)
        elif raw_key.startswith("sk-proj") or (raw_key.startswith("sk-") and not raw_key.startswith("sk-or")):
            add("openai", OpenAIProvider, openai_model, raw_key)
        else:
            add("gemini", GeminiProvider, gemini_model, raw_key)

    if api_keys and isinstance(api_keys, dict):
        norm_keys = {str(k).lower().strip(): v for k, v in api_keys.items() if isinstance(k, str)}
        add("gemini", GeminiProvider, gemini_model, norm_keys.get("gemini") or norm_keys.get("google"))
        add("groq", GroqProvider, settings.GROQ_MODEL, norm_keys.get("groq"))
        if _is_usable_key(norm_keys.get("openrouter")):
            from app.providers.openrouter import OpenRouterProvider
            add("openrouter", OpenRouterProvider, settings.OPENROUTER_MODEL, norm_keys.get("openrouter"))
        add("openai", OpenAIProvider, openai_model, norm_keys.get("openai"))

    add("gemini", GeminiProvider, gemini_model, settings.GEMINI_API_KEY)
    add("groq", GroqProvider, settings.GROQ_MODEL, settings.GROQ_API_KEY)
    if _is_usable_key(getattr(settings, "OPENROUTER_API_KEY", None)):
        from app.providers.openrouter import OpenRouterProvider
        add("openrouter", OpenRouterProvider, settings.OPENROUTER_MODEL, settings.OPENROUTER_API_KEY)
    add("openai", OpenAIProvider, openai_model, settings.OPENAI_API_KEY)

    return candidates


async def call_llm_json(
    system: str,
    user: str,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    max_tokens: int = 4096,
    temperature: float = 0.3,
    api_keys: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """
    Call the best available LLM provider and return parsed JSON.

    Uses the existing ProviderRegistry — no new API connections.
    Tries providers in priority order until one succeeds.
    """
    messages = [{"role": "user", "content": user}]
    candidates = _build_llm_candidates(api_key, model, api_keys=api_keys)

    if not candidates:
        raise RuntimeError(
            "No LLM provider configured. Please add GEMINI_API_KEY, GROQ_API_KEY, or OPENAI_API_KEY to your .env"
        )

    last_error = None
    for provider, pmodel, pkey in candidates:
        try:
            logger.info(f"[ResumeLLM] Calling {pmodel} for JSON generation")
            result = await provider.generate(
                messages=[{"role": "system", "content": system}, *messages],
                model=pmodel,
                temperature=temperature,
                max_tokens=max_tokens,
                api_key=pkey,
            )
            raw_text = result.get("text", "")
            parsed = _extract_json(raw_text)
            if not isinstance(parsed, dict):
                raise ValueError(f"Expected JSON object from {pmodel}, got {type(parsed).__name__}")
            last_model_used.set(pmodel)
            logger.info(f"[ResumeLLM] Successfully parsed JSON from {pmodel}")
            return parsed
        except Exception as e:
            logger.warning(f"[ResumeLLM] Provider {pmodel} failed: {e}")
            last_error = e
            continue

    raise RuntimeError(f"All LLM providers failed. Last error: {last_error}")


async def call_llm_text(
    system: str,
    user: str,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    max_tokens: int = 2048,
    temperature: float = 0.5,
    api_keys: Optional[Dict[str, str]] = None,
) -> str:
    """
    Call LLM and return raw text (for explanations, not JSON) with multi-provider fallback.
    """
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]

    for provider, pmodel, pkey in _build_llm_candidates(api_key, model, api_keys=api_keys):
        try:
            result = await provider.generate(
                messages=messages,
                model=pmodel,
                temperature=temperature,
                max_tokens=max_tokens,
                api_key=pkey,
            )
            text = (result.get("text") or "").strip()
            if text:
                last_model_used.set(pmodel)
                return text
        except Exception as e:
            logger.warning(f"[ResumeLLM] Text call on {pmodel} failed: {e}")

    return ""
