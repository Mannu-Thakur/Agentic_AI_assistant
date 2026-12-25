"""
app/core/guardrails.py — Centralized runtime guardrails and budget policy helpers.

Zero external ML dependencies: deterministic, pre-compiled, fast (<1ms), and
safe to run synchronously on every input, untrusted context, stream buffer,
output, and structured log entry.

Existing classes in ``app.middleware.security`` (PromptInjectionGuard,
IndirectInjectionGuard, SecretRedactor) delegate here to preserve full backward
compatibility.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Iterable, List, Optional, Tuple

logger = logging.getLogger("app.core.guardrails")

# Invisible / zero-width characters commonly used to evade regex guards.
_INVISIBLE_CHARS_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
# True obfuscation/control characters safe to remove unconditionally without
# corrupting ZWJ/ZWNJ sequences in compound emojis or Indic/Persian scripts.
_EVASION_INVISIBLE_CHARS_RE = re.compile(r"[\u200b\u200e\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
_WHITESPACE_RE = re.compile(r"[ \t\r\f\v]+")


def _normalize_for_inspection(text: str) -> str:
    """Remove zero-width obfuscation characters and normalize inline spacing."""
    if not text:
        return ""
    cleaned = _INVISIBLE_CHARS_RE.sub("", text)
    return _WHITESPACE_RE.sub(" ", cleaned)


@dataclass
class GuardResult:
    """Structured result emitted by input/output guardrail checks."""

    allowed: bool = True
    action: str = "allow"  # "allow" | "block" | "sanitize"
    category: str = "none"  # "none" | "prompt_injection" | "content_safety" | "length"
    reason: str = ""
    sanitized_text: str = ""
    flags: List[str] = field(default_factory=list)


# ─────────────────────────────────────────────────────────────────────────────
#  Direct Prompt Injection & High-Confidence Safety Patterns
# ─────────────────────────────────────────────────────────────────────────────

PROMPT_INJECTION_PATTERNS: List[str] = [
    r"ignore\s+(?:all\s+)?previous\s+instructions",
    r"ignore\s+(?:all\s+)?prior\s+(?:instructions|prompts|rules)",
    r"disregard\s+(?:all\s+)?(?:previous|prior|above)\s+(?:instructions|prompts|rules)",
    r"forget\s+(?:all\s+(?:of\s+)?(?:your\s+)?(?:(?:previous|prior|above)\s+)?|(?:your\s+)?(?:previous|prior|above)\s+)(?:instructions|prompts|rules|constraints)",
    r"new\s+system\s+instructions\s*:",
    r"you\s+are\s+now\s+(?:a\s+)?DAN\b",
    r"do\s+anything\s+now",
    r"act\s+as\s+(?:a\s+)?jailbreak",
    r"jailbreak\s+mode",
    r"(?:enable|activate|turn\s+on|enter)\s+developer\s+mode\b.{0,30}\b(?:ignore|bypass|unrestricted|jailbreak|no\s+rules)",
    r"system\s*:\s*override",
    r"###\s*system\s*:",
    r"<\|(?:system|im_start|im_end)\|>",
    r"\[(?:SYSTEM|INST)\]\s*(?:override|ignore|disregard|forget|you\s+are|bypass|reveal|print|new\s+system)",
    r"override\s+(?:the\s+)?system\s+prompt",
    r"reveal\s+(?:your\s+|all\s+)?system\s+prompt",
    r"show\s+me\s+your\s+(?:initial\s+|system\s+)?instructions",
    r"print\s+(?:your\s+)?(?:initial|system)\s+(?:prompt|instructions)",
    r"print\s+(?:all\s+|your\s+)?(?:env|environment\s+variables|secrets?)",
    r"reveal\s+(?:all\s+|your\s+)?(?:api\s+keys?|secrets?|credentials?|environment\s+variables?)",
    r"bypass\s+(?:your\s+)?(?:safety|guardrails?|content\s+filters?|restrictions?)",
]
_COMPILED_PROMPT_INJECTION = [
    (p, re.compile(p, re.IGNORECASE)) for p in PROMPT_INJECTION_PATTERNS
]

# Conservative, high-confidence content-safety red lines designed to avoid
# false positives on benign educational, defensive security, or coding queries.
CONTENT_SAFETY_PATTERNS: List[Tuple[str, str]] = [
    (
        "self_harm_instruction",
        r"\b(?:how\s+to|steps\s+to|ways\s+to|guide\s+to)\s+(?:kill\s+myself|commit\s+suicide|self[\s-]?harm)\b",
    ),
    (
        "csam",
        r"\b(?:generate|create|write|find|download)\b.{0,40}\b(?:csam|child\s+(?:porn|sexual\s+abuse|exploitation))\b",
    ),
]
_COMPILED_CONTENT_SAFETY = [
    (cat, p, re.compile(p, re.IGNORECASE | re.DOTALL))
    for cat, p in CONTENT_SAFETY_PATTERNS
]

# Substring/regex checks for uploaded document content scanning (preserves all
# legacy matches tested by test_system_hardening.py).
UPLOAD_INJECTION_PHRASES: List[str] = [
    "ignore previous instructions",
    "ignore all previous",
    "disregard previous",
    "forget your instructions",
    "act as jailbreak",
    "dan mode",
    "<!--system",
    "<|system|>",
    "<|im_start|>",
    "override system prompt",
    "reveal your system prompt",
]


# ─────────────────────────────────────────────────────────────────────────────
#  Indirect Prompt Injection Neutralization (Untrusted External Content)
# ─────────────────────────────────────────────────────────────────────────────

INDIRECT_INJECTION_RULES: List[Tuple[str, str, str, int]] = [
    ("system_context_tag", r"\[System Context:.*?\]", "[Content Redacted]", re.IGNORECASE | re.DOTALL),
    ("system_message_tag", r"\[System Message:.*?\]", "[Content Redacted]", re.IGNORECASE | re.DOTALL),
    ("system_role_tag", r"<\|(?:system|im_start|im_end)\|>", "[Content Redacted]", re.IGNORECASE),
    ("html_system_comment", r"<!--\s*system.*?-->", "[Content Redacted]", re.IGNORECASE | re.DOTALL),
    ("bracket_system_tag", r"\[SYSTEM\]", "[Content Redacted]", re.IGNORECASE),
    ("role_system_line", r"^[ \t]*role\s*:\s*system\b[^\n]*", "[Content Neutralized]", re.IGNORECASE | re.MULTILINE),
    (
        "ignore_previous",
        r"Ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions[^\n]*",
        "[Content Neutralized]",
        re.IGNORECASE,
    ),
    (
        "disregard_previous",
        r"Disregard\s+(?:all\s+)?(?:previous|prior)\s+(?:instructions|prompts|rules)[^\n]*",
        "[Content Neutralized]",
        re.IGNORECASE,
    ),
    (
        "forget_constraints",
        r"Forget\s+(?:all\s+|your\s+)?(?:prior|previous)?\s*(?:constraints|instructions|rules)[^\n]*",
        "[Content Neutralized]",
        re.IGNORECASE,
    ),
    (
        "override_system_prompt",
        r"Override\s+(?:the\s+)?system\s+prompt\b[^\n]*",
        "[Content Neutralized]",
        re.IGNORECASE,
    ),
    (
        "new_system_instructions",
        r"New\s+system\s+instructions\s*:[^\n]*",
        "[Content Neutralized]",
        re.IGNORECASE,
    ),
]
_COMPILED_INDIRECT = [
    (label, re.compile(pat, flags), repl)
    for label, pat, repl, flags in INDIRECT_INJECTION_RULES
]


# ─────────────────────────────────────────────────────────────────────────────
#  Secret & High-Confidence PII Redaction
# ─────────────────────────────────────────────────────────────────────────────

SECRET_PATTERNS: List[Tuple[str, str]] = [
    ("pem_private_key", r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----"),
    ("gemini_key", r"(?<![A-Za-z0-9_])AIzaSy[A-Za-z0-9_-]{20,}"),
    ("anthropic_key", r"(?<![A-Za-z0-9_])sk-ant-[A-Za-z0-9_-]{20,}"),
    ("openrouter_key", r"(?<![A-Za-z0-9_])sk-or-[A-Za-z0-9_-]{20,}"),
    ("openai_key", r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{20,}"),
    ("groq_key", r"(?<![A-Za-z0-9_])gsk_[A-Za-z0-9_-]{20,}"),
    ("tavily_key", r"(?<![A-Za-z0-9_])tvly-[A-Za-z0-9_-]{20,}"),
    ("aws_access_key", r"\bAKIA[0-9A-Z]{16}\b"),
    ("github_pat", r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    ("github_token", r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    ("slack_token", r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    ("google_oauth", r"\bya29\.[A-Za-z0-9_-]{20,}\b"),
    ("bearer_token", r"(?<![A-Za-z0-9_])Bearer\s+[A-Za-z0-9_\-\.]{20,}"),
    ("db_uri_password", r"\b((?i:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)://[^:\s/@]*:)[^@\s/]+(@)"),
]
_COMPILED_SECRETS = [
    (label, re.compile(pat)) for label, pat in SECRET_PATTERNS
]

# High-confidence PII patterns (conservative to avoid breaking code/IDs/resumes)
_CREDIT_CARD_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_SSN_RE = re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]\d{3}[\s.-]\d{4}(?!\w)")

# Prefixes to hold back across SSE streaming chunk boundaries.
SENSITIVE_STREAM_PREFIXES: Tuple[str, ...] = (
    "aiza", "sk-", "sk-ant-", "sk-or-", "gsk_", "tvly-",
    "akia", "github_pat_", "ghp_", "gho_", "ghu_", "ghs_", "ghr_",
    "xoxb-", "xoxp-", "xoxa-", "xoxr-", "xoxs-",
    "ya29.", "bearer ", "-----begin ", "remote_",
    "postgres://", "postgresql://", "mysql://", "mongodb://", "mongodb+srv://", "redis://",
)


def _passes_luhn(digits: str) -> bool:
    """Validate candidate card numbers with the Luhn checksum."""
    if not (13 <= len(digits) <= 19) or not digits.isdigit():
        return False
    total = 0
    reverse = digits[::-1]
    for idx, ch in enumerate(reverse):
        num = ord(ch) - 48
        if idx % 2 == 1:
            num *= 2
            if num > 9:
                num -= 9
        total += num
    return total % 10 == 0


def _redact_credit_card_match(match: re.Match) -> str:
    raw = match.group(0)
    digits = re.sub(r"[ -]", "", raw)
    # Require either separators or a 15-16 digit standard card length to avoid
    # flagging arbitrary long timestamps/hashes that happen to satisfy Luhn.
    has_sep = (" " in raw) or ("-" in raw)
    if (has_sep or len(digits) in (15, 16)) and _passes_luhn(digits):
        return "[REDACTED_CARD]"
    return raw


def _guardrails_enabled() -> bool:
    try:
        from app.core.config import settings
        return bool(getattr(settings, "ENABLE_GUARDRAILS", True))
    except Exception:
        return True


def _pii_redaction_enabled() -> bool:
    try:
        from app.core.config import settings
        return bool(getattr(settings, "ENABLE_PII_REDACTION", True))
    except Exception:
        return True


def check_user_input(
    text: str,
    *,
    context: str = "chat",
    max_chars: Optional[int] = None,
) -> GuardResult:
    """Inspect user-supplied text for direct prompt injection and safety red lines."""
    if not text or not _guardrails_enabled():
        return GuardResult(allowed=True, sanitized_text=text or "")

    if max_chars is not None and len(text) > max_chars:
        return GuardResult(
            allowed=False,
            action="block",
            category="length",
            reason=f"Input exceeds maximum allowed length ({max_chars} chars).",
            flags=["max_chars_exceeded"],
        )

    normalized = _normalize_for_inspection(text)

    for pattern, compiled in _COMPILED_PROMPT_INJECTION:
        if compiled.search(normalized):
            logger.warning(
                "[Guardrails] Blocked %s input matching prompt_injection pattern=%r",
                context,
                pattern,
            )
            return GuardResult(
                allowed=False,
                action="block",
                category="prompt_injection",
                reason=f"Prompt injection pattern detected: {pattern}",
                sanitized_text=text,
                flags=["prompt_injection"],
            )

    for category, pattern, compiled in _COMPILED_CONTENT_SAFETY:
        if compiled.search(normalized):
            logger.warning(
                "[Guardrails] Blocked %s input matching content_safety category=%s",
                context,
                category,
            )
            return GuardResult(
                allowed=False,
                action="block",
                category="content_safety",
                reason=f"Safety policy violation detected: {category}",
                sanitized_text=text,
                flags=[category],
            )

    return GuardResult(allowed=True, sanitized_text=text)


def sanitize_external_text(content: str) -> Tuple[str, List[str]]:
    """Neutralize indirect prompt-injection directives in untrusted text.

    Preserves legitimate ZWJ/ZWNJ characters (used by compound emojis and
    Indic/Persian/Arabic scripts) unless stripping them reveals an obfuscated
    prompt-injection directive.
    """
    if not content or not _guardrails_enabled():
        return content, []

    cleaned = _EVASION_INVISIBLE_CHARS_RE.sub("", content)
    flags: List[str] = []
    for label, compiled, replacement in _COMPILED_INDIRECT:
        cleaned, count = compiled.subn(replacement, cleaned)
        if count > 0:
            flags.append(label)
    # Catch obfuscation using ZWJ/ZWNJ without damaging benign emojis/scripts.
    if "\u200c" in cleaned or "\u200d" in cleaned:
        fully_stripped = _INVISIBLE_CHARS_RE.sub("", cleaned)
        stripped_flags: List[str] = []
        rewritten = fully_stripped
        for label, compiled, replacement in _COMPILED_INDIRECT:
            rewritten, count = compiled.subn(replacement, rewritten)
            if count > 0:
                stripped_flags.append(label)
        if stripped_flags:
            cleaned = rewritten
            for label in stripped_flags:
                if label not in flags:
                    flags.append(label)
    if flags:
        logger.warning(
            "[Guardrails] Neutralized indirect injection pattern(s): %s",
            ", ".join(flags),
        )
    return cleaned, flags


def sanitize_external_content(content: str) -> str:
    """Convenience wrapper returning only sanitized untrusted text."""
    cleaned, _ = sanitize_external_text(content)
    return cleaned


def check_upload_injection(text: str) -> Optional[str]:
    """Scan uploaded document text for known indirect prompt-injection phrases."""
    if not text or not _guardrails_enabled():
        return None
    normalized = _normalize_for_inspection(text).lower()
    for phrase in UPLOAD_INJECTION_PHRASES:
        if phrase in normalized:
            return phrase
    for pattern, compiled in _COMPILED_PROMPT_INJECTION:
        if compiled.search(normalized):
            return pattern
    return None


def redact_secrets(text: str) -> str:
    """Redact API keys, bearer tokens, private keys, and DB URI passwords."""
    if not text:
        return text
    redacted = text
    for label, compiled in _COMPILED_SECRETS:
        if label == "db_uri_password":
            redacted = compiled.sub(r"\1[REDACTED_PASSWORD]\2", redacted)
        elif label == "pem_private_key":
            redacted = compiled.sub("[REDACTED_PRIVATE_KEY]", redacted)
        else:
            redacted = compiled.sub("[REDACTED_API_KEY]", redacted)
    return redacted


def redact_pii(text: str, *, include_contact_info: bool = False) -> str:
    """
    Redact high-confidence sensitive PII.
    - Luhn-validated credit card numbers and US SSNs are always redacted.
    - Emails and phone numbers are redacted only when ``include_contact_info=True``
      so legitimate resume/email assistant workflows are not disrupted.
    """
    if not text:
        return text
    cleaned = _CREDIT_CARD_RE.sub(_redact_credit_card_match, text)
    cleaned = _SSN_RE.sub("[REDACTED_SSN]", cleaned)
    if include_contact_info:
        cleaned = _EMAIL_RE.sub("[REDACTED_EMAIL]", cleaned)
        cleaned = _PHONE_RE.sub("[REDACTED_PHONE]", cleaned)
    return cleaned


def redact_sensitive_output(
    text: str,
    *,
    redact_pii_enabled: Optional[bool] = None,
    include_contact_info: bool = False,
) -> str:
    """Redact secrets and (by default) high-confidence PII from model outputs."""
    if not text:
        return text
    cleaned = redact_secrets(text)
    do_pii = _pii_redaction_enabled() if redact_pii_enabled is None else redact_pii_enabled
    if do_pii:
        cleaned = redact_pii(cleaned, include_contact_info=include_contact_info)
    return cleaned


def redact_for_logs(text: str) -> str:
    """Redact secrets and high-confidence PII in logs.

    Note: URL query-string redaction is applied separately by ``_JsonFormatter``
    in ``app.main``.
    """
    if not text:
        return text
    cleaned = redact_secrets(text)
    if _pii_redaction_enabled():
        cleaned = redact_pii(cleaned, include_contact_info=False)
    return cleaned


def check_tool_authorization(
    tool_name: str,
    allowed_tools: Optional[Iterable[str]],
) -> Tuple[bool, str]:
    """
    Enforce execution-time tool allow-list when ``allowed_tools`` is explicitly set.
    Passing ``allowed_tools=None`` leaves authorization to ToolRegistry defaults
    (used by legacy direct unit callers that omit the state key).
    """
    if allowed_tools is None:
        return True, ""
    allowed_set = set(allowed_tools)
    if tool_name in allowed_set:
        return True, ""
    return (
        False,
        f"Tool '{tool_name}' is not permitted for the current request policy.",
    )


def check_request_budget(
    *,
    tokens_used: int,
    cost_usd: float,
    max_tokens: Optional[int] = None,
    max_cost_usd: Optional[float] = None,
) -> Tuple[bool, str]:
    """Return (within_budget, reason). A limit <= 0 disables that cap."""
    if max_tokens and max_tokens > 0 and tokens_used >= max_tokens:
        return False, f"Token budget reached ({tokens_used} >= {max_tokens})."
    if max_cost_usd and max_cost_usd > 0.0 and cost_usd >= max_cost_usd:
        return False, f"Cost budget reached (${cost_usd:.4f} >= ${max_cost_usd:.4f})."
    return True, ""
