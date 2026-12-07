"""
app/providers/base.py — Abstract base class for all LLM provider adapters.

All concrete providers (GeminiProvider, GroqProvider, OpenRouterProvider,
OpenAIProvider) must implement generate() and generate_stream().

Backward compatibility
───────────────────────
provider_name and capabilities are provided as class-level attributes with
sensible defaults so that any existing provider subclass that does not
override them continues to work without modification.
"""

import json as _json
from abc import ABC, abstractmethod
from typing import AsyncGenerator, Dict, Any, List, Optional, Set


def format_openai_tools(tools: Optional[List[Dict[str, Any]]]) -> Optional[List[Dict[str, Any]]]:
    """Normalize local/MCP tool declarations into OpenAI Chat Completions tool schemas."""
    if not tools:
        return None
    formatted: List[Dict[str, Any]] = []
    for t in tools:
        if not isinstance(t, dict):
            continue
        if t.get("type") == "function" and isinstance(t.get("function"), dict):
            formatted.append(t)
        elif "name" in t:
            formatted.append({
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": t.get("parameters") or {"type": "object", "properties": {}},
                },
            })
    return formatted or None


def parse_429_error_message(raw_body: str, provider_label: str) -> str:
    """Extract error type/code/message from HTTP 429 JSON so quota exhaustion is surfaced."""
    detail = ""
    try:
        err_obj = (_json.loads(raw_body or "{}") or {}).get("error") or {}
        if isinstance(err_obj, dict):
            parts = [str(err_obj.get(k) or "").strip() for k in ("type", "code", "message")]
            parts = [p for p in parts if p]
            if parts:
                detail = " | ".join(parts)
    except Exception:
        detail = (raw_body or "").strip()[:300]
    if detail:
        return f"{provider_label} rate/quota limit (HTTP 429): {detail}"
    return f"{provider_label} rate limit exceeded (HTTP 429). Please wait a moment before trying again."


class BaseLLMProvider(ABC):

    # ── Optional class-level metadata ─────────────────────────────────────────
    # Subclasses should override these.  Defaults are safe no-ops.
    provider_name: str       = "unknown"
    capabilities:  Set[str]  = frozenset({"text", "streaming"})

    # ── Core abstract interface ───────────────────────────────────────────────

    @abstractmethod
    async def generate(
        self,
        messages: List[Dict[str, str]],
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 2048,
        tools: Optional[List[Dict[str, Any]]] = None,
        api_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Generate a complete text response.

        Returns a dict with keys:
          text         : str       — generated text
          input_tokens : int       — prompt token count
          output_tokens: int       — completion token count
          model        : str       — model ID used
          tool_calls   : list[dict]— parsed tool calls (empty list if none)
        """

    @abstractmethod
    async def generate_stream(
        self,
        messages: List[Dict[str, str]],
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 2048,
        tools: Optional[List[Dict[str, Any]]] = None,
        api_key: Optional[str] = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """
        Stream the response as an async generator.

        Yields dicts with keys:
          event : "chunk"      → text : str
          event : "tool_calls" → tool_calls : list[dict]
          event : "metrics"    → metrics : dict
        """
