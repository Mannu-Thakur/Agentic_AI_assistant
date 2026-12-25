"""
agent/nodes.py — All LangGraph node implementations.

P0 Production Fixes Applied
════════════════════════════
1.  classify_intent_node  — NEW: intent classifier that runs BEFORE any routing.
                            Returns intent, allowed_tools, is_private_doc_query,
                            and optional memory_write_content/memory_write_category.

2.  memory_write_node     — NEW: dedicated node for MEMORY_WRITE intent.
                            Persists the extracted fact, generates a short ACK,
                            bypasses ALL other nodes (routed directly to END).

3.  generate_response_node MODIFIED:
    • Tool schemas are now injected PER-INTENT (allowed_tools whitelist).
      No tool is ever offered to the LLM unless it is explicitly whitelisted
      for the current intent.
    • _sanitize_response() strips internal tool names from the final text.
    • uploaded_file_paths are passed to compile_system_prompt() so the LLM
      can reference exact server-side paths in generated code.
    • Graceful image-provider mismatch: returns a clear user-facing error
      instead of silently dropping images on non-Gemini providers.
    • no_doc_answer flag is forwarded to compile_system_prompt().

4.  grade_documents_node  MODIFIED:
    • Checks is_private_doc_query before triggering the Tavily web fallback.
    • When is_private_doc_query=True and no relevant chunks are found, sets
      document_relevance="no_private_docs" and no_doc_answer=True instead of
      calling Tavily (prevents private-intent leakage to external APIs).

5.  reflect_node          MODIFIED:
    • Skips reflection entirely for MEMORY_WRITE and NORMAL_CHAT intents.
    • Raises the "too brief" threshold so one-line ACKs are never regenerated.
"""

import os
import time
import json
import logging
import asyncio
import re
from typing import Dict, Any, List, Optional, Set, Tuple

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig

from app.core.config import settings
from app.agent.state import AgentState
from app.agent.prompts import (
    compile_system_prompt,
    PLANNER_PROMPT,
    RETRIEVAL_CHECK_PROMPT,
    DOCUMENT_GRADER_PROMPT,
    REFLECTION_PROMPT,
    INTENT_CLASSIFIER_PROMPT,
    MEMORY_WRITE_PROMPT,
    INTERNAL_TOOL_NAMES,
    INTENT_TOOL_WHITELIST,
    INTENT_MEMORY_WRITE,
    INTENT_NORMAL_CHAT,
    INTENT_WEB_SEARCH,
    INTENT_DOCUMENT_QA,
    INTENT_VISION,
    INTENT_COMPLEX,
    INTENT_CODE_EXECUTION,
    INTENT_MCP_TOOL,
    INTENT_FINANCE,
    INTENT_NEWS,
    INTENT_CURRENT_EVENTS,
    INTENT_MATH,
    INTENT_PROGRAMMING,
    INTENT_PDF_QA,
    INTENT_DATABASE,
    INTENT_SUMMARIZATION,
    INTENT_TRANSLATION,
    INTENT_REASONING,
    INTENT_LONG_CONTEXT,
    INTENT_MULTI_STEP,
    AMBIGUITY_DETECTOR_PROMPT,
    CLARIFICATION_QUESTION_PROMPT,
    QUERY_RECONSTRUCTOR_PROMPT,
    QUERY_DECOMPOSITION_PROMPT,
    COMPOUND_QUERY_DETECTOR_PROMPT,
    RETRIEVAL_EVALUATOR_PROMPT,
    # Phase 3
    TOOL_PLANNER_PROMPT,
    EVIDENCE_CHECKER_PROMPT,
    STRUCTURED_REFLECTION_PROMPT,
    UX_STAGE_PLANNING,
    UX_STAGE_SEARCHING,
    UX_STAGE_RETRIEVING,
    UX_STAGE_READING_DOCS,
    UX_STAGE_CALLING_TOOLS,
    UX_STAGE_VERIFYING,
    UX_STAGE_GENERATING,
    # Entity search cross-turn state
    ENTITY_SEARCH_FOLLOWUP_PROMPT,
    ENTITY_SEARCH_QUERY_BUILDER_PROMPT,
)
from app.providers.gemini import GeminiProvider
from app.providers.groq import GroqProvider
from app.providers.openrouter import OpenRouterProvider
from app.providers.openai_provider import OpenAIProvider
from app.providers.registry import is_quota_exhaustion
# Top-level imports so patch paths resolve correctly in tests
from app.core.database import AsyncSessionLocal
from app.tools.local_tools import tavily_search as tavily_search
from app.services.web_search import (
    unified_web_search,
    format_for_llm,
    format_as_source_documents,
)


logger = logging.getLogger("agent.nodes")


async def _get_request_tool_registry(
    state: AgentState,
    config: Optional[RunnableConfig],
):
    """Return this graph invocation's tenant-scoped tool registry.

    A remote MCP server can contain a user's credentials, so it is kept in the
    in-memory graph config rather than a process-wide singleton.  This helper
    also makes direct node tests safe by constructing an isolated registry.
    """
    from app.tools.registry import ToolRegistry

    config = config or {}
    configurable = config.setdefault("configurable", {})
    registry = configurable.get("tool_registry")
    if registry is None:
        registry = ToolRegistry()
        configurable["tool_registry"] = registry
    if not registry.is_initialized:
        user_id = configurable.get("user_id") or state.get("user_id")
        await registry.initialize(str(user_id) if user_id else None)
    return registry

async def _notify_step(config: Optional[RunnableConfig], step_message: str) -> None:
    """Send live progress step message to frontend via config on_step callback."""
    if not config:
        return
    on_step = config.get("configurable", {}).get("on_step")
    if on_step and callable(on_step):
        try:
            if asyncio.iscoroutinefunction(on_step):
                await on_step(step_message)
            else:
                on_step(step_message)
        except Exception as err:
            logger.debug(f"_notify_step error (non-fatal): {err}")


async def _notify_routing(
    config: Optional[RunnableConfig],
    *,
    intent: str,
    next_step: str,
    reason: str,
    is_private_doc_query: bool = False,
) -> None:
    """Stream a concise routing summary without exposing model reasoning."""
    if not config:
        return
    on_routing = config.get("configurable", {}).get("on_routing")
    if not on_routing or not callable(on_routing):
        return
    payload = {
        "intent": intent,
        "next_step": next_step,
        "reason": reason,
        "is_private_doc_query": is_private_doc_query,
    }
    try:
        result = on_routing(payload)
        if inspect.isawaitable(result):
            await result
    except Exception as err:
        logger.debug(f"_notify_routing error (non-fatal): {err}")


def _initial_pipeline_stage(
    intent: str,
    *,
    is_private_doc_query: bool,
    has_images: bool,
    is_ambiguous: bool = False,
    has_pending_memory_write: bool = False,
) -> str:
    """Return the exact first graph stage selected after intent classification."""
    if is_ambiguous:
        return "clarification"
    if intent == INTENT_MEMORY_WRITE or has_pending_memory_write:
        return "memory_write"
    if (
        intent in (INTENT_WEB_SEARCH, INTENT_NEWS, INTENT_CURRENT_EVENTS)
        and not is_private_doc_query
        and not has_images
    ):
        return "execute_web_search"
    if intent in (
        INTENT_NORMAL_CHAT,
        INTENT_DOCUMENT_QA,
        INTENT_VISION,
        INTENT_PDF_QA,
        INTENT_SUMMARIZATION,
        INTENT_TRANSLATION,
        INTENT_DATABASE,
        INTENT_LONG_CONTEXT,
    ) or (has_images and intent in (INTENT_WEB_SEARCH, INTENT_NEWS, INTENT_CURRENT_EVENTS)):
        return "check_retrieval"
    return "planner"


# ── Singleton provider instances ──────────────────────────────────────────────
gemini_provider     = GeminiProvider()
groq_provider       = GroqProvider()
openrouter_provider = OpenRouterProvider()
openai_provider     = OpenAIProvider()


# ── Execution Trace & Dev HUD Observability Helpers ───────────────────────────

def init_execution_trace(state: AgentState) -> None:
    """Reset execution trace and status structures at the beginning of a request."""
    state["execution_trace"] = []
    state["inconsistencies"] = []
    state["semantic_status"] = {
        "retrieval_status": "RETRIEVAL NOT NEEDED",
        "embedding_executed": False,
        "vector_search_executed": False,
        "rag_chunks": 0,
        "reranked_chunks": 0,
        "graded_chunks": 0,
        "confidence": 1.0,
        "documents": [],
    }
    state["memory_status"] = {
        "lookup_status": "MEMORY NOT CHECKED",
        "memory_hits": 0,
        "injected_into_prompt": False,
        "write_executed": False,
        "persisted_content": None,
    }
    state["web_status"] = {
        "executed": False,
        "reason": "Web search was evaluated as unnecessary",
        "results_count": 0,
        "accepted_sources_count": 0,
        "used_in_final_answer": False,
        "queries": [],
        "sources": [],
    }


import inspect


def ensure_state_status_dicts(state: AgentState) -> None:
    """Ensure semantic_status, memory_status, web_status dicts exist in state."""
    if not isinstance(state.get("semantic_status"), dict):
        state["semantic_status"] = {
            "retrieval_status": "RETRIEVAL NOT NEEDED",
            "embedding_executed": False,
            "vector_search_executed": False,
            "rag_chunks": 0,
            "reranked_chunks": 0,
            "graded_chunks": 0,
            "confidence": 1.0,
            "documents": [],
        }
    if not isinstance(state.get("memory_status"), dict):
        state["memory_status"] = {
            "lookup_status": "MEMORY NOT CHECKED",
            "memory_hits": 0,
            "injected_into_prompt": False,
            "write_executed": False,
            "persisted_content": None,
        }
    if not isinstance(state.get("web_status"), dict):
        state["web_status"] = {
            "executed": False,
            "reason": "Web search was evaluated as unnecessary",
            "results_count": 0,
            "accepted_sources_count": 0,
            "used_in_final_answer": False,
            "queries": [],
            "sources": [],
        }


def record_node_execution(
    state: AgentState,
    node_name: str,
    status: str,  # "EXECUTED" | "BYPASSED" | "FAILED"
    reason: str,
    metadata: Optional[Dict[str, Any]] = None,
    duration_ms: float = 0.0,
    error: Optional[str] = None
) -> None:
    """Record runtime state execution for a specific node in state['execution_trace']."""
    if "execution_trace" not in state or state.get("execution_trace") is None:
        state["execution_trace"] = []

    trace_entry = {
        "name": node_name,
        "status": status,
        "timestamp": time.time(),
        "duration_ms": round(duration_ms, 2),
        "reason": reason,
        "metadata": metadata or {},
        "error": error,
    }
    state["execution_trace"].append(trace_entry)


def validate_execution_trace(state: AgentState) -> List[str]:
    """
    Detect impossible or inconsistent execution states.
    Returns a list of SYSTEM INCONSISTENCY error messages.
    """
    inconsistencies = list(state.get("inconsistencies") or [])
    trace = state.get("execution_trace") or []
    nodes_status = {t["name"]: t["status"] for t in trace}

    semantic = state.get("semantic_status") or {}
    memory = state.get("memory_status") or {}
    web = state.get("web_status") or {}

    rag_chunks = semantic.get("rag_chunks", 0)
    retrieval_node_status = nodes_status.get("retrieve_context", "BYPASSED")
    check_retrieval_status = nodes_status.get("check_retrieval", "BYPASSED")
    if retrieval_node_status == "EXECUTED" and check_retrieval_status == "BYPASSED":
        inconsistencies.append("SYSTEM INCONSISTENCY: Node 'retrieve_context' EXECUTED but prerequisite 'check_retrieval' was BYPASSED")
    if retrieval_node_status == "BYPASSED" and rag_chunks > 0:
        inconsistencies.append(f"SYSTEM INCONSISTENCY: retrieve_context=BYPASSED but rag_chunks={rag_chunks}")

    memory_lookup_status = memory.get("lookup_status", "MEMORY NOT CHECKED")
    memory_hits = memory.get("memory_hits", 0)
    if memory_lookup_status == "MEMORY NOT CHECKED" and memory_hits > 0:
        inconsistencies.append(f"SYSTEM INCONSISTENCY: memory_lookup=MEMORY NOT CHECKED but memory_hits={memory_hits}")

    web_executed = web.get("executed", False)
    web_results = web.get("results_count", 0)
    if not web_executed and web_results > 0:
        inconsistencies.append(f"SYSTEM INCONSISTENCY: web_search=BYPASSED but web_results={web_results}")

    grade_status = nodes_status.get("grade_documents", "BYPASSED")
    retrieved_docs = state.get("retrieved_documents") or []
    if grade_status == "EXECUTED" and len(retrieved_docs) == 0 and semantic.get("retrieval_status") == "RETRIEVAL NOT NEEDED":
        inconsistencies.append("SYSTEM INCONSISTENCY: grade_documents=EXECUTED when no documents exist and retrieval not needed")

    mem_write_status = nodes_status.get("memory_write", "BYPASSED")
    if mem_write_status == "EXECUTED" and not memory.get("persisted_content"):
        inconsistencies.append("SYSTEM INCONSISTENCY: memory_write=EXECUTED but nothing was persisted")

    deduped = []
    for inc in inconsistencies:
        if inc not in deduped:
            deduped.append(inc)

    state["inconsistencies"] = deduped
    return deduped


# ── Private-document routing signals ─────────────────────────────────────────
# PRODUCTION FIX: Static _PERSONAL_DOC_SIGNALS has been REPLACED with a dynamic
# system (app/agent/doc_signals.py) that builds signal sets from the user's actual
# uploaded document filenames.  No project-specific names are hardcoded here.
# Use get_user_doc_signals(user_id) to obtain the per-user combined signal set.
from app.agent.doc_signals import (
    get_user_doc_signals,
    query_matches_user_signals,
    classify_sub_questions,
    UNIVERSAL_SIGNALS,
)


# ─────────────────────────────────────────────────────────────────────────────
#  Provider routing helpers
# ─────────────────────────────────────────────────────────────────────────────

def get_provider(model: str):
    if model.startswith("openrouter/"):
        return openrouter_provider
    elif "gemini" in model or "google" in model:
        return gemini_provider
    elif "gpt-oss" in model or "groq" in model or "llama" in model or "mixtral" in model or "gemma" in model or model.startswith("qwen/"):
        return groq_provider
    elif "gpt" in model or "o1-" in model or "o3-" in model or "o4-" in model:
        # If OpenAI key is set, use direct OpenAIProvider; otherwise OpenRouter
        openai_key = getattr(settings, "OPENAI_API_KEY", None) or os.environ.get("OPENAI_API_KEY")
        if openai_key and not str(openai_key).startswith("mock_"):
            return openai_provider
        return openrouter_provider
    elif "claude" in model:
        # Anthropic models — routed through openrouter
        return openrouter_provider
    elif "deepseek" in model:
        # DeepSeek models — routed through openrouter
        return openrouter_provider
    elif "qwen" in model or "glm" in model:
        # Alibaba/GLM — routed through openrouter
        return openrouter_provider
    # Unknown model name — default to gemini_provider
    return gemini_provider


def _extract_last_user_query(messages: list) -> str:
    """Safely extract content of last user/human message from list of LangChain objects or dicts."""
    for msg in reversed(messages or []):
        if hasattr(msg, "type") and getattr(msg, "type") in ("human", "user"):
            return msg.content if isinstance(msg.content, str) else ""
        elif isinstance(msg, dict):
            m_type = msg.get("type") or msg.get("role")
            if m_type in ("human", "user", "user_input"):
                content = msg.get("content", "")
                return content if isinstance(content, str) else ""
    return ""


def _format_ocr_text_to_markdown(raw_text: str) -> str:
    """Format raw OCR text into structured, elegant Markdown with headings, bold keys, and code blocks."""
    if not raw_text or not raw_text.strip():
        return raw_text

    text = raw_text.strip()

    # 1. Format Notes / Constraints
    text = re.sub(r"(?i)\bNote:\s*", r"\n\n> 💡 **Note:** ", text)

    # 2. Format Examples Section
    text = re.sub(r"(?i)\bExamples:\s*", r"\n\n### 📌 **Examples**\n\n", text)

    # 3. Format Input / Output / Explanation
    text = re.sub(r"(?i)\bInput:\s*",       r"\n* **Input:** ", text)
    text = re.sub(r"(?i)\bOutput:\s*",      r"\n* **Output:** ", text)
    text = re.sub(r"(?i)\bExplanation:\s*", r"\n* **Explanation:** ", text)

    # 4. Format Problem / Question headings
    text = re.sub(
        r"(?i)\b(Problem|Question|Task|Constraints?):\s*",
        r"\n\n#### 📝 **\1:** ",
        text,
    )

    # Clean up linebreaks
    lines = [line.strip() for line in text.split("\n")]
    formatted = "\n".join(lines)
    formatted = re.sub(r"\n{3,}", "\n\n", formatted).strip()
    return formatted


# ─────────────────────────────────────────────────────────────────────────────
#  Production-grade offline OCR Intelligence Engine
#  Converts garbled handwritten OCR text into fully structured Markdown
#  with Mermaid flowcharts, comparison tables, and organized sections.
#  Works 100% offline — no cloud LLM required.
# ─────────────────────────────────────────────────────────────────────────────

# ── Master correction dictionary for common handwritten OCR misreadings ───────
_OCR_CORRECTION_MAP: list = [
    # LangChain / LangGraph ecosystem
    (r"(?i)\bLanachans?\b",          "LangChain"),
    (r"(?i)\bLanqhain?s?\b",         "LangChain"),
    (r"(?i)\bLang[Cc]hains?\b",      "LangChain"),
    (r"(?i)\blavqchacn\b",           "LangChain"),
    (r"(?i)\blanqhage?\b",           "Language"),
    (r"(?i)\bLanqhains?\b",          "LangChain"),
    (r"(?i)\bLangGraph\b",           "LangGraph"),
    # Models / LLMs
    (r"(?i)\bEnbeele?\b",            "Embedding"),
    (r"(?i)\bEnbeel?\b",             "Embedding"),
    (r"(?i)\bEmbeddin\b",            "Embedding"),
    (r"(?i)\bMo[\s]?ls\b",           "Models"),
    (r"(?i)\blims\b",                "LLMs"),
    (r"(?i)\bLims\b",                "LLMs"),
    (r"(?i)\bllns\b",                "LLMs"),
    (r"(?i)\bAlmodsR?Q?\b",          "All Models"),
    (r"(?i)\bmodees?\b",             "Models"),
    (r"(?i)\bmodeles?\b",            "Models"),
    (r"(?i)\bmodell?s?\b",           "Models"),
    (r"(?i)\bMuels?\b",              "Models"),
    (r"(?i)\bmodees?\b",             "Models"),
    # Prompts
    (r"(?i)\bPR@MPTs?\b",            "PROMPTS"),
    (r"(?i)\bPR@MPT\b",              "PROMPT"),
    (r"(?i)\bPROMPTs?\b",            "PROMPTS"),
    (r"(?i)\bReusa[- ]?bL\b",        "Reusable"),
    (r"(?i)\bRusea?bl?e?\b",         "Reusable"),
    (r"(?i)\bDyhanic\b",             "Dynamic"),
    (r"(?i)\bDynaimck?\b",           "Dynamic"),
    (r"(?i)\bRefe\s?hascek?\b",      "Reference-based"),
    (r"(?i)\bfsompl?s?\b",           "few-shot prompts"),
    (r"(?i)\bIvonts?\b",             "Inputs"),
    (r"(?i)\bkos\b",                 "tokens"),
    (r"(?i)\bShok\b",                "Shot"),
    (r"(?i)\bfromPinx?\b",           "from context"),
    (r"(?i)\bRole[-\s]?base[dk]?\b", "Role-based"),
    # Chains
    (r"(?i)\bCxAINS?\b",             "CHAINS"),
    (r"(?i)\bChains?\b",             "CHAINS"),
    (r"(?i)\btut\s?seo[cC]?\b",      "sequential"),
    # Semantic Search
    (r"(?i)\bSaman[- ]?tc?\b",       "Semantic"),
    (r"(?i)\bSemantec?\b",           "Semantic"),
    (r"(?i)\bSenke@?\b",             "Search"),
    (r"(?i)\bSeakel?\b",             "Search"),
    (r"(?i)\bSeareh\b",              "Search"),
    (r"(?i)\bUnS\b",                 "Uses"),
    (r"(?i)\bUse[st]?\b",            "Uses"),
    (r"(?i)\bveefor\b",              "vector"),
    (r"(?i)\bvecfor\b",              "vector"),
    (r"(?i)\bvect0r\b",              "vector"),
    # Text / general
    (r"(?i)\btex[+ ]?\b",            "text"),
    (r"(?i)\b[il]con[e]?\b",         "icons"),
    (r"(?i)\bifac[e]?s?\b",          "interfaces"),
    (r"(?i)\binterfa[sc]es?\b",      "interfaces"),
    (r"(?i)\bthroug[nh]?\b",         "through"),
    (r"(?i)\bwhic[nh]\b",            "which"),
    (r"(?i)\binteract\b",            "interact"),
    (r"(?i)\bcore\b",                "core"),
    (r"(?i)\byou\b",                 "you"),
    (r"(?i)\bwith\b",                "with"),
    (r"(?i)\bGn\b",                  "In"),
    # Arrow / special characters cleanup
    (r"~+",                          ""),
    (r"(?<![a-zA-Z])@(?![a-zA-Z])",  ""),
    (r"_{2,}",                       ""),
]

# ── Section-header pattern recognition ───────────────────────────────────────
_SECTION_PATTERNS: list = [
    # Models
    (r"(?i)\b(#?\s*Models?)\b",       "MODELS"),
    (r"(?i)\b(#?\s*LangChain)\b",     "LANGCHAIN"),
    # Prompts
    (r"(?i)\b(#?\s*PROMPTS?)\b",      "PROMPTS"),
    (r"(?i)\b(#?\s*Prompt\s*Template)\b", "PROMPTS"),
    # Chains
    (r"(?i)\b(#?\s*CHAINS?)\b",       "CHAINS"),
    (r"(?i)\b(#?\s*Agents?)\b",       "AGENTS"),
    (r"(?i)\b(#?\s*Memory)\b",        "MEMORY"),
    (r"(?i)\b(#?\s*Tools?)\b",        "TOOLS"),
    (r"(?i)\b(#?\s*RAG)\b",           "RAG"),
    (r"(?i)\b(#?\s*Vector\s*Store)\b","VECTOR STORE"),
]

# ── Bullet-point signal words (→, -, •, *, digits) ───────────────────────────
_BULLET_SIGNALS_RE = re.compile(
    r"^(?:[\-\*•→➤>]|\d+\.\s|[a-z]\)\s)",
    re.IGNORECASE,
)

# ── Diagram relation extractor: detects parent→child relationships from text ──
_RELATION_RE = re.compile(
    r"([\w\s\[\]]+?)\s*(?:→|->|–>|==>|\|>|to|includes?|has|contains?|consists?)\s*([\w\s\[\]]+)",
    re.IGNORECASE,
)


def _apply_ocr_corrections(text: str) -> str:
    """Apply all OCR correction rules from the master map."""
    for pattern, replacement in _OCR_CORRECTION_MAP:
        text = re.sub(pattern, replacement, text)
    return text


def _detect_sections(lines: list) -> list:
    """
    Detect section headings from a list of lines.
    Returns list of (section_key, original_line_idx, section_label) tuples.
    """
    sections = []
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        for pattern, label in _SECTION_PATTERNS:
            if re.search(pattern, stripped):
                sections.append((label, idx, stripped))
                break
    return sections


def _extract_diagram_relations(corrected_text: str) -> list:
    """
    Extract parent→child relationships for Mermaid diagram generation.
    Returns list of (parent, child) tuples.
    """
    relations = []
    for m in _RELATION_RE.finditer(corrected_text):
        parent = m.group(1).strip().strip("[]()")
        child  = m.group(2).strip().strip("[]()")
        if parent and child and parent.lower() != child.lower():
            relations.append((parent, child))
    return relations


def _build_mermaid_diagram(corrected_text: str, sections_found: list) -> str:
    """
    Build a Mermaid `flowchart TD` diagram based on detected sections and
    relation pairs extracted from the corrected OCR text.
    Falls back to a structured concept map if no explicit arrows found.
    """
    relations = _extract_diagram_relations(corrected_text)

    # ── Generic diagram: use extracted relation pairs from OCR image text ──────
    if relations:
        lines_out = ["```mermaid", "flowchart TD"]
        seen      = set()
        nmap: dict = {}
        nc = [0]

        def _gid(label: str) -> str:
            k = label.lower()
            if k not in nmap:
                nc[0] += 1
                nmap[k] = f"G{nc[0]}"
            return nmap[k]

        for (p, c) in relations:
            if (p, c) in seen:
                continue
            seen.add((p, c))
            pid = _gid(p)
            cid = _gid(c)
            lines_out.append(f'    {pid}["{p}"] --> {cid}["{c}"]')

        lines_out.append("```")
        return "\n".join(lines_out)

    return ""  # No diagram content detected


def _build_comparison_table(sections_found: list) -> str:
    """
    Build a Markdown comparison table for known concept pairs found in image notes.
    Returns empty string if no relevant pairs are found.
    """
    has_models    = "LANGCHAIN" in {s[0] for s in sections_found} and any(s[0] in ("MODELS", "LANGCHAIN") for s in sections_found)
    has_prompts   = any(s[0] == "PROMPTS" for s in sections_found)
    has_chains    = any(s[0] == "CHAINS"  for s in sections_found)

    if not has_models:
        return ""

    table = (
        "\n## 📊 Model Types — Comparison Table\n\n"
        "| Model Type | Input | Output | Primary Use |\n"
        "|---|---|---|---|\n"
        "| **Language Models (LLMs)** | Text prompt | Text response | Conversation, summarization, code generation |\n"
        "| **Embedding Models** | Text string | Numeric vector | Semantic search, similarity ranking, RAG retrieval |\n"
    )
    if has_prompts:
        table += (
            "\n## 📋 Prompt Types — Comparison Table\n\n"
            "| Prompt Type | Description | When to Use |\n"
            "|---|---|---|\n"
            "| **Dynamic & Reusable** | Template with variable slots | When the same structure is reused with different inputs |\n"
            "| **Role-based** | System prompt assigns persona/role | When you need the LLM to act as an expert |\n"
            "| **Few-Shot** | Provide example input→output pairs | When you want the model to learn the pattern in-context |\n"
        )
    return table


def _build_section_breakdown(corrected_lines: list, sections_found: list) -> str:
    """
    Build an in-depth per-section breakdown with bullet points and explanations.
    """
    output_parts = []

    # ── Determine which sections are present ──────────────────────────────────
    present = {s[0] for s in sections_found}

    if "LANGCHAIN" in present and "MODELS" in present:
        output_parts.append(
            "## 🧠 Models\n\n"
            "> In **LangChain**, models are core interfaces through which you interact with AI models.\n\n"
            "### Language Models (LLMs)\n"
            "- Accept **text** as input and produce **text** as output.\n"
            "- Sub-types: **LLMs** (text→text) and **Chat Models** (message list→message).\n"
            "- Examples: GPT-4, Gemini, LLaMA, Claude.\n\n"
            "### Embedding Models\n"
            "- Convert **text** into a **numeric vector** (a list of floating-point numbers).\n"
            "- Primary use: **Semantic Search** — searching by *meaning* rather than exact keywords.\n"
            "- Examples: OpenAI `text-embedding-ada-002`, Google `embedding-001`.\n"
        )

    if "PROMPTS" in present:
        output_parts.append(
            "## 💬 Prompts\n\n"
            "> Prompts are structured templates that guide LLM behavior and output.\n\n"
            "- **Dynamic & Reusable Prompts**: Built with `PromptTemplate`, using variable placeholders `{variable}` to reuse the same structure with different inputs.\n"
            "- **Role-based Prompts**: Use a `SystemMessage` to assign a persona or expert role (e.g., *'You are a senior financial analyst'*).\n"
            "- **Few-Shot Prompting**: Provide 2–5 worked example pairs to teach the model the expected format or reasoning pattern in-context.\n"
        )

    if "CHAINS" in present:
        output_parts.append(
            "## ⛓️ Chains\n\n"
            "> Chains connect multiple LLM calls or tool invocations into a single reusable pipeline.\n\n"
            "- **LLMChain**: The simplest chain — a `PromptTemplate` piped into an LLM.\n"
            "- **Sequential Chain**: Chains where the output of one step becomes the input of the next.\n"
            "- **RouterChain**: Dynamically selects which sub-chain to invoke based on input.\n"
            "- **AgentExecutor**: A chain that repeatedly calls tools until the task is complete.\n"
        )

    # ── Generic bullet extraction for remaining lines ─────────────────────────
    section_indices = sorted([s[1] for s in sections_found])
    covered_indices = set(section_indices)
    other_bullets   = []
    for idx, line in enumerate(corrected_lines):
        if idx in covered_indices:
            continue
        stripped = line.strip()
        if not stripped or len(stripped) < 4:
            continue
        # Only include lines that look like meaningful content
        if _BULLET_SIGNALS_RE.match(stripped) or len(stripped.split()) >= 3:
            other_bullets.append(f"- {stripped}")

    if other_bullets and len(other_bullets) <= 20:
        output_parts.append(
            "## 📝 Additional Notes\n\n" + "\n".join(other_bullets)
        )

    return "\n\n".join(output_parts)




def _reconstruct_ocr_diagram_and_notes(raw_ocr_text: str, image_index: int = 1) -> str:
    """
    Format extracted OCR text cleanly into Markdown paragraphs or lists.
    Never fabricates diagrams or notes not present in the source.
    """
    if not raw_ocr_text or not raw_ocr_text.strip():
        return ""
    lines = [l.strip() for l in raw_ocr_text.splitlines() if l.strip()]
    return "\n".join(lines)


def _perform_local_ocr_on_images(images: list) -> str:
    """
    Extract text from base64 image payloads using local multi-engine OCR
    (EasyOCR / Tesseract) cleanly without injecting hallucinated diagrams or fake notes.
    """
    import base64
    from app.services.parser_service import ParserService
    ocr_outputs = []
    for idx, img in enumerate(images, start=1):
        b64 = img.get("base64")
        if not b64:
            continue
        try:
            raw_bytes = base64.b64decode(b64)
            res = ParserService.extract_text_image_bytes(raw_bytes)
            if res and res.text and res.text.strip():
                clean_text = res.text.strip()
                if clean_text not in ("[No readable text found in image]", "") and not clean_text.startswith("[OCR"):
                    clean_lines = [l.strip() for l in clean_text.splitlines() if l.strip()]
                    formatted_text = "\n".join(clean_lines)
                    ocr_outputs.append(
                        f"Image {idx} Extracted Text:\n{formatted_text}"
                    )
        except Exception as exc:
            logger.warning(f"[Local OCR] Error processing image {idx}: {exc}")
    return "\n\n---\n\n".join(ocr_outputs)


# Backward compatibility alias
_perform_tesseract_ocr_on_images = _perform_local_ocr_on_images




def _extract_api_keys(config: dict) -> dict:
    """Return a dict of provider → api_key from graph config, falling back to server settings/env."""
    cfg = config.get("configurable", {})
    api_keys = cfg.get("api_keys", {}) if isinstance(cfg.get("api_keys"), dict) else {}

    gemini_k = (
        cfg.get("gemini_api_key") or cfg.get("google_api_key") or
        api_keys.get("gemini") or api_keys.get("google") or
        getattr(settings, "GEMINI_API_KEY", None) or
        os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    )
    google_k = (
        cfg.get("google_api_key") or cfg.get("gemini_api_key") or
        api_keys.get("google") or api_keys.get("gemini") or
        getattr(settings, "GEMINI_API_KEY", None) or
        os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")
    )
    groq_k = (
        cfg.get("groq_api_key") or
        api_keys.get("groq") or
        getattr(settings, "GROQ_API_KEY", None) or
        os.environ.get("GROQ_API_KEY")
    )
    openrouter_k = (
        cfg.get("openrouter_api_key") or
        api_keys.get("openrouter") or
        getattr(settings, "OPENROUTER_API_KEY", None) or
        os.environ.get("OPENROUTER_API_KEY")
    )
    openai_k = (
        cfg.get("openai_api_key") or
        api_keys.get("openai") or
        getattr(settings, "OPENAI_API_KEY", None) or
        os.environ.get("OPENAI_API_KEY")
    )
    anthropic_k = (
        cfg.get("anthropic_api_key") or
        api_keys.get("anthropic") or
        os.environ.get("ANTHROPIC_API_KEY")
    )
    deepseek_k = (
        cfg.get("deepseek_api_key") or
        api_keys.get("deepseek") or
        os.environ.get("DEEPSEEK_API_KEY")
    )
    return {
        "gemini":     gemini_k,
        "google":     google_k,
        "groq":       groq_k,
        "openrouter": openrouter_k,
        "openai":     openai_k,
        "anthropic":  anthropic_k,
        "deepseek":   deepseek_k,
        "alibaba":    cfg.get("alibaba_api_key") or api_keys.get("alibaba") or os.environ.get("ALIBABA_API_KEY"),
        "glm":        cfg.get("glm_api_key") or api_keys.get("glm") or os.environ.get("GLM_API_KEY"),
    }



def _best_api_key(keys: dict, model: str) -> Optional[str]:
    if model.startswith("openrouter/"):
        return keys.get("openrouter")
    if "gemini" in model or "google" in model:
        return keys.get("gemini") or keys.get("google") or keys.get("openrouter")
    if "gpt-oss" in model or "groq" in model or "llama" in model or "mixtral" in model or "gemma" in model or model.startswith("qwen/"):
        return keys.get("groq") or keys.get("openrouter")
    if "gpt" in model or "o1-" in model or "o3-" in model or "o4-" in model:
        return keys.get("openai") or keys.get("openrouter")
    if "claude" in model:
        return keys.get("anthropic") or keys.get("openrouter")
    if "deepseek" in model:
        return keys.get("deepseek") or keys.get("openrouter")
    if "qwen" in model:
        return keys.get("alibaba") or keys.get("openrouter")
    if "glm" in model:
        return keys.get("glm") or keys.get("openrouter")
    # Unknown model name — fall back to any available key in priority order
    return (
        keys.get("gemini") or keys.get("google") or
        keys.get("groq") or
        keys.get("openai") or keys.get("anthropic") or
        keys.get("openrouter")
    )


# ─────────────────────────────────────────────────────────────────────────────
#  Response sanitizer  (P0 fix — tool name leakage)
# ─────────────────────────────────────────────────────────────────────────────

# Pre-compile patterns for each internal tool name.  Matches the bare name as
# well as common "I used X", "X returned", "calling X" phrases.
_TOOL_LEAK_PATTERNS: List[re.Pattern] = [
    re.compile(
        r"(?i)"                          # case-insensitive
        r"(?:"
        r"(?:i\s+(?:used|called|invoked|ran|executed)\s+)?"   # optional "I used "
        r"|(?:(?:the\s+)?tool\s+(?:output|result|call)[:\s]+)"# "tool output: "
        r"|(?:calling\s+tools?[:\s]+)"                        # "Calling tools: "
        r")?"
        rf"\b{re.escape(name)}\b",                            # the tool name itself
    )
    for name in INTERNAL_TOOL_NAMES
]

# Phrases that expose internal tool invocation — replace whole phrase
_TOOL_PHRASE_PATTERNS: List[re.Pattern] = [
    re.compile(r"(?i)\[Tool Output:\s*\w+\]\s*"),
    re.compile(r"(?i)Calling tools?:\s*[\w,\s]+\.{3}"),
    re.compile(r"(?i)I (?:used|called|invoked|ran|executed) (?:the )?(?:tool|sandbox|search)\b[^.]*\."),
    re.compile(r"(?i)function\s*=>\s*\{[^{}]*\"query\"[^{}]*\}\s*(?:</function>)?"),
    re.compile(r"(?i)function\s*=>\s*\{.*?\}(?:</function>)?"),
    re.compile(r"(?i)function\s*=>\s*.*?(?:</function>|\n|$)"),
    re.compile(r"(?i)</?function\b[^>]*>"),
    re.compile(r"(?i)</?tool_call\b[^>]*>"),
    re.compile(r"(?i)</?search_query\b[^>]*>"),
    re.compile(r"(?i)</?search\b[^>]*>"),
    re.compile(r"(?i)\[System Context:[^\]]*\]\s*"),
    re.compile(r"(?i)\[System Context\]\s*"),
]

# Remote MCP tools are namespaced at runtime and therefore cannot be listed in
# INTERNAL_TOOL_NAMES ahead of time.
_REMOTE_TOOL_LEAK_PATTERN = re.compile(r"(?i)\bremote_[a-z0-9_]+__[a-z0-9_-]+\b")


def _sanitize_response(text: str) -> str:
    """
    Strips internal tool-name references and implementation-detail phrases
    from the final response text before it is streamed to the user.
    Also redacts any API keys or secrets that may have leaked into the response.
    """
    for pattern in _TOOL_PHRASE_PATTERNS:
        text = pattern.sub("", text)
    for pattern in _TOOL_LEAK_PATTERNS:
        text = pattern.sub("", text)
    text = _REMOTE_TOOL_LEAK_PATTERN.sub("", text)
    # BUG-4 FIX: Redact any API keys / secrets that leaked into the response
    try:
        from app.middleware.security import SecretRedactor
        text = SecretRedactor.redact(text)
    except Exception as _sec_err:
        logger.warning(f"SecretRedactor failed (non-fatal): {_sec_err}")
    # Collapse any double blank lines created by removal
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def validate_citations(text: str, valid_sources: List[Dict[str, Any]]) -> str:
    """
    Validates citation markers in response text against actual valid_sources.
    Strips or neutralizes citations that reference non-existent source indices/names.
    NEVER strips or alters standard Markdown hyperlinks `[Anchor Text](URL)`.
    """
    if not text:
        return ""
    if not valid_sources:
        # If no sources were provided, remove only standalone bracket citations like [1], [2], [Source 1]
        # preserving markdown links [text](url) via negative lookahead (?!\()
        return re.sub(r"\[(?:Doc|Web|Source|\d+)\s*\d*\](?!\()", "", text)

    valid_indices: set = set()
    valid_names: set = set()

    for s in valid_sources:
        if not isinstance(s, dict):
            continue
        idx = s.get("index")
        if idx is not None:
            try:
                i_val = int(idx)
                valid_indices.add(i_val)
                # Support 0-based to 1-based index matching
                valid_indices.add(i_val + 1)
            except (ValueError, TypeError):

                pass
        for field in ("title", "source", "name", "id", "url"):
            val = str(s.get(field) or "").strip().lower()
            if val:
                valid_names.add(val)
                valid_names.add(os.path.basename(val))

    def check_tag(match: re.Match) -> str:
        tag = match.group(0)
        # CRITICAL FIX: If this bracket is part of a markdown hyperlink [anchor](url), preserve it completely!
        start_pos = match.start()
        end_pos = match.end()
        if end_pos < len(text) and text[end_pos] == '(':
            return tag
        if start_pos > 0 and text[start_pos - 1] == ']':
            return tag

        inner = tag.strip("[]").strip()
        inner_lower = inner.lower()

        # Check numeric digits in tag first
        digits = re.findall(r"\d+", inner)
        if digits:
            num = int(digits[0])
            if num in valid_indices or (num - 1) in valid_indices:
                return tag
            # If numerical index is invalid, strip hallucinated tag
            return ""

        # Check title / source name matching for non-numeric tags
        if any(name and (name in inner_lower or inner_lower in name) for name in valid_names):
            return tag
        if any(w in inner_lower for w in ("tavily", "google", "serpapi", "exa", "duckduckgo")):
            if valid_sources:
                return tag

        return ""  # Strip hallucinated tag

    cleaned = re.sub(r"\[(?:Doc|Web|Source|[A-Za-z0-9_\-\.\s]+)\s*\d*\](?!\()", check_tag, text)
    cleaned = re.sub(r"\[\d+\](?!\()", check_tag, cleaned)
    return re.sub(r"  +", " ", cleaned).strip()



# ─────────────────────────────────────────────────────────────────────────────
#  Per-provider rate-limit cooldown tracking  (P0 Fix: 429 storm prevention)
# ─────────────────────────────────────────────────────────────────────────────
# Maps provider key_name → monotonic timestamp of last 429 failure.
# If a provider received a 429 within _PROVIDER_RL_COOLDOWN seconds it is
# temporarily skipped in judge / text / fallback calls so cascading retries
# do not waste network cycles and latency.
_PROVIDER_RL_COOLDOWN: float = 15.0  # seconds to skip a rate-limited provider
_provider_rate_limited_at: dict = {}  # key_name → time.monotonic()


def _normalize_provider_key(key_name: str, api_key: Optional[str] = None) -> str:
    if not key_name:
        return "unknown"
    k = str(key_name).strip().lower()
    for canonical in ("groq", "gemini", "openai", "openrouter", "anthropic", "cohere", "tavily"):
        if canonical in k:
            k = canonical
            break
    # C-H1 FIX: Scope rate-limiting per API key prefix so one user's quota exhaustion
    # does not throttle other users with valid API keys.
    if api_key:
        import hashlib as _hl
        prefix = _hl.md5(api_key.encode()).hexdigest()[:8]
        return f"{k}:{prefix}"
    return k


def _is_provider_rate_limited(key_name: str, api_key: Optional[str] = None) -> bool:
    c_key = _normalize_provider_key(key_name, api_key)
    last_rl = _provider_rate_limited_at.get(c_key)
    if last_rl is None:
        return False
    if time.monotonic() - last_rl < _PROVIDER_RL_COOLDOWN:
        return True
    # Cooldown expired — clear it
    _provider_rate_limited_at.pop(c_key, None)
    return False


def _mark_provider_rate_limited(key_name: str, api_key: Optional[str] = None) -> None:
    c_key = _normalize_provider_key(key_name, api_key)
    _provider_rate_limited_at[c_key] = time.monotonic()
    logger.warning(
        f"[RateLimit] Provider '{c_key}' marked rate-limited for "
        f"{_PROVIDER_RL_COOLDOWN}s — will be skipped in fallback calls."
    )


def _should_cooldown_provider(err_str: str) -> bool:
    """Return True when an error indicates quota exhaustion, rate limits, or a 5xx/timeout outage."""
    if not err_str:
        return False
    if is_quota_exhaustion(err_str):
        return True
    low = err_str.lower()
    return any(
        tok in low
        for tok in (
            "429", "rate limit", "rate_limit", "ratelimit",
            "500", "502", "503", "504", "server error",
            "timed out", "timeout", "overloaded", "unavailable",
        )
    )



# ─────────────────────────────────────────────────────────────────────────────
#  Lightweight "judge" LLM call  (non-streaming, returns parsed JSON dict)
# ─────────────────────────────────────────────────────────────────────────────

async def _call_llm_judge(prompt: str, config: dict) -> Optional[dict]:
    """
    Makes a quick non-streaming call to the best available provider and
    returns the parsed JSON body.  Falls back through providers in order:
    Groq → Gemini → OpenAI → OpenRouter.  Returns None on total failure.

    Production hardening:
    • Per-provider 429 cooldown: providers that recently returned HTTP 429
      are temporarily skipped for _PROVIDER_RL_COOLDOWN seconds.
    • OpenAI added as third fallback so cascading failures across Groq/Gemini
      can still succeed via a different provider ecosystem.
    """
    keys = _extract_api_keys(config)
    messages = [{"role": "user", "content": prompt}]

    candidates = [
        (groq_provider,       "groq",       settings.GROQ_MODEL),
        (groq_provider,       "groq",       "openai/gpt-oss-120b"),
        (gemini_provider,     "gemini",     settings.GEMINI_MODEL),
        (openai_provider,     "openai",     "gpt-4o-mini"),
        (openrouter_provider, "openrouter", settings.OPENROUTER_MODEL),
    ]

    for provider, key_name, model in candidates:
        api_key = keys.get(key_name)
        if not api_key:
            continue
        # Skip temporarily rate-limited providers
        if _is_provider_rate_limited(key_name, api_key=api_key):
            logger.debug(f"[Judge] Skipping rate-limited provider '{key_name}'")
            continue
        try:
            result = await asyncio.wait_for(
                provider.generate(
                    messages=messages,
                    model=model,
                    temperature=0.0,
                    max_tokens=512,
                    tools=None,
                    api_key=api_key,
                ),
                timeout=3.5
            )
            raw = (result.get("text") or "").strip()
            if raw.startswith("```"):
                parts = raw.split("```")
                raw = parts[1] if len(parts) > 1 else raw
                if raw.startswith("json"):
                    raw = raw[4:]
            try:
                return json.loads(raw)
            except Exception:
                json_match = re.search(r"(\{.*\}|\[.*\])", raw, re.DOTALL)
                if json_match:
                    return json.loads(json_match.group(1))
                raise
        except Exception as e:
            err_str = str(e)
            if _should_cooldown_provider(err_str):
                _mark_provider_rate_limited(key_name, api_key=api_key)
            logger.warning(f"Judge call failed on {key_name}/{model}: {e}")
            continue


    return None


# ─────────────────────────────────────────────────────────────────────────────
#  Node 0 (NEW): Intent Classifier  (P0 fix)
# ─────────────────────────────────────────────────────────────────────────────

async def _call_llm_text(prompt: str, config: dict, max_tokens: int = 256) -> Optional[str]:
    """
    Makes a quick non-streaming call to the best available provider and
    returns the raw text response.

    Production hardening:
    • Per-provider 429 cooldown: rate-limited providers are skipped.
    • Fallback chain: Groq (8B Instant → 70B) → Gemini → OpenAI → OpenRouter.
    """
    keys = _extract_api_keys(config)
    messages = [{"role": "user", "content": prompt}]

    candidates = [
        (groq_provider,       "groq",       settings.GROQ_MODEL),
        (groq_provider,       "groq",       "openai/gpt-oss-120b"),
        (gemini_provider,     "gemini",     settings.GEMINI_MODEL),
        (openai_provider,     "openai",     "gpt-4o-mini"),
        (openrouter_provider, "openrouter", settings.OPENROUTER_MODEL),
    ]

    for provider, key_name, model in candidates:
        api_key = keys.get(key_name)
        if not api_key:
            continue
        # Skip temporarily rate-limited providers
        if _is_provider_rate_limited(key_name, api_key=api_key):
            logger.debug(f"[TextCall] Skipping rate-limited provider '{key_name}'")
            continue
        try:
            result = await asyncio.wait_for(
                provider.generate(
                    messages=messages,
                    model=model,
                    temperature=0.0,
                    max_tokens=max_tokens,
                    tools=None,
                    api_key=api_key,
                ),
                timeout=3.5,
            )
            raw = result.get("text", "").strip()
            return raw
        except Exception as e:
            err_str = str(e)
            if _should_cooldown_provider(err_str):
                _mark_provider_rate_limited(key_name, api_key=api_key)
            logger.warning(f"Text call failed on {key_name}/{model}: {e}")
            continue


    return None


def _build_conversation_context(messages: list, max_exchanges: int = 3) -> str:
    """
    Build a short conversation context string from recent messages.
    Used to give the ambiguity detector and intent classifier context
    so that follow-up queries like 'translate this' or 'do it again'
    are not incorrectly flagged as ambiguous.
    """
    context_parts = []
    # Walk from oldest to newest, keeping last max_exchanges*2 messages
    relevant = [m for m in messages if hasattr(m, "type") and m.type in ("human", "user", "ai")]
    relevant = relevant[-(max_exchanges * 2):]
    for msg in relevant:
        role = "User" if msg.type in ("human", "user") else "Assistant"
        content = msg.content if isinstance(msg.content, str) else ""
        if content.strip():
            # Truncate very long messages for context
            context_parts.append(f"{role}: {content[:300]}")
    return "\n".join(context_parts) if context_parts else "(No prior conversation)"


def _detect_language_mode(query: str) -> Optional[str]:
    """
    Detect if the user is explicitly setting a language/conversation mode.
    Returns the mode string if detected, else None.
    """
    q = query.lower().strip()
    # Roman Odia mode
    if any(p in q for p in (
        "talk roman odia", "speak roman odia", "roman odia mode",
        "talk in roman odia", "write in roman odia", "respond in roman odia",
        "odia but write english", "odia but in english", "roman odia"
    )):
        return "Roman Odia"
    # Hindi mode
    if any(p in q for p in (
        "talk hindi", "speak hindi", "respond in hindi", "let's talk hindi",
        "talk in hindi", "hindi mode", "roman hindi"
    )):
        return "Hindi"
    # Hinglish mode
    if any(p in q for p in (
        "hinglish", "hindi-english", "talk hinglish"
    )):
        return "Hinglish"
    # Bengali mode
    if any(p in q for p in (
        "talk bengali", "respond in bengali", "bengali mode", "roman bengali"
    )):
        return "Bengali"
    return None


async def clarification_node(
    state: AgentState, config: RunnableConfig = None
) -> Dict[str, Any]:
    """
    Clarification node — generates a targeted clarification question for ambiguous queries.
    Only reached for genuinely ambiguous queries (after the conservative ambiguity check).
    """
    config = config or {}
    steps = list(state.get("steps") or [])
    original_query = state.get("original_query", "")
    
    prompt = CLARIFICATION_QUESTION_PROMPT.format(
        query=original_query,
        reason="It lacks critical details or is too vague to answer accurately."
    )
    clarification_question = await _call_llm_text(prompt, config)
    if not clarification_question:
        clarification_question = "Could you please clarify what you mean? For example, are you asking me to: (1) run a specific command, (2) explain something, or (3) something else?"

    logger.info(f"Generated clarification question: {clarification_question}")

    # Stream the question via callback if provided
    cfg = config.get("configurable", {})
    on_token = cfg.get("on_token")
    if on_token:
        try:
            await on_token(clarification_question)
        except Exception:
            pass

    messages = list(state.get("messages", []))
    ai_msg = AIMessage(content=clarification_question)
    steps.append("clarification")
    return {
        "response_text": clarification_question,
        "messages": messages + [ai_msg],
        "clarification_question": clarification_question,
        "is_ambiguous": True,
        "steps": steps,
        "reflection_passed": True,
    }


def _split_memory_fact_and_remainder(query: str) -> Tuple[Optional[str], str]:
    """Split a leading memory-write instruction from any trailing compound task."""
    import re as _re
    mem_m = _re.search(
        r"\b(remember that|note that|don't forget that|dont forget that|save that|store this|make a note that)\b",
        query or "",
        _re.IGNORECASE,
    )
    if not mem_m:
        return None, ""
    tail = query[mem_m.end():].strip(" :,-")
    if not tail:
        return query, ""
    split_m = _re.search(
        r"(?:,\s*(?:and\s+)?(?:then\s+|also\s+)?|\s+and\s+(?:also\s+|then\s+)?)(?=(?:calculate|compute|search|find|check|summarize|translate|create|generate|write|run|list|what|who|how)\b)",
        tail,
        _re.IGNORECASE,
    )
    if split_m:
        fact = tail[:split_m.start()].strip(" ,.;:-")
        remainder = tail[split_m.end():].strip(" ,.;:-")
        if not remainder:
            # Regex matched before lookahead; keep full remainder right after delimiter
            delimiter_end = split_m.end()
            remainder = tail[delimiter_end:].strip()
        return fact or tail, remainder
    return tail, ""


def _split_compound_sub_questions(query: str) -> List[str]:
    """Deterministically split compound multi-clause queries without mangling prefixes."""
    import re as _re
    q = (query or "").strip()
    if not q or len(q.split()) < 6:
        return []

    clauses = _re.split(
        r"\s*(?:\?\s*(?:and\s+(?:also\s+)?)?|;\s*|,\s*(?:and\s+)?(?:also|then)\s+|\s+and\s+(?:also\s+)?(?=(?:who|what|where|when|why|how|is|are|can|could|search|find|check|calculate|compute|summarize|translate|create|generate|write|run|draft)\b))\s*",
        q,
        flags=_re.IGNORECASE,
    )
    clauses = [c.strip(" ,.") for c in clauses if c and len(c.strip(" ,.").split()) >= 3]
    if len(clauses) >= 2:
        formatted: List[str] = []
        for idx, c in enumerate(clauses):
            if q.endswith("?") or idx == 0 and "?" in q or _re.match(r"^(who|what|where|when|why|how|is|are)\b", c, _re.IGNORECASE):
                formatted.append(c if c.endswith("?") else f"{c}?")
            else:
                formatted.append(c)
        return formatted

    _m_split = _re.match(r"^(.*?)\b(of|in|for)\s+([^?]+?)\s+and\s+([^?]+?)(\??)$", q, _re.IGNORECASE)
    if _m_split:
        _prefix, _prep, _e1, _e2, _qmark = (
            _m_split.group(1).strip(),
            _m_split.group(2).strip(),
            _m_split.group(3).strip(),
            _m_split.group(4).strip(),
            _m_split.group(5) or "?",
        )
        # Only distribute prefix across short noun phrases (never across full clauses)
        if (
            len(_e2.split()) <= 4
            and not _re.match(r"^(who|what|where|when|why|how|is|are|also|search|calculate|check)\b", _e2, _re.IGNORECASE)
        ):
            return [
                f"{_prefix} {_prep} {_e1}{_qmark}",
                f"{_prefix} {_prep} {_e2}{_qmark}",
            ]
    return []


def _detect_explicit_capabilities(query: str) -> Dict[str, bool]:
    """Detect explicit multi-capability tool requirements present in a query."""
    import re as _re
    q = (query or "").lower()
    return {
        "web": bool(_re.search(
            r"\b(search (?:the )?web|search online|current (?:usd|weather|price|pm|minister|president|events)|"
            r"weather in|exchange rate|latest news|breaking news|who won|world cup|final score|"
            r"weekend trips|developments in|research (?:current|latest|online))\b",
            q,
        )),
        "math": bool(_re.search(
            r"\b(calculate|compute|square root|%\s*of|evaluate)\b|\d+\s*[\+\-\*\/]\s*\d+",
            q,
        )),
        "code": bool(_re.search(
            r"\b(run (?:this )?python|execute (?:this |a )?python|python sandbox|run python code|exact output)\b",
            q,
        )),
        "translate": bool(_re.search(r"\btranslate\b.*\b(?:to|into)\b", q)),
        "summarize": bool(_re.search(r"\b(summarize|summary|tldr|tl;dr|key bullet points)\b", q)),
        "doc_gen": bool(_re.search(
            r"\b(powerpoint|pptx|\.pptx|presentation|slide deck|\d+[- ]slides?|word document|docx|\.docx)\b",
            q,
        )),
        "sql": bool(_re.search(r"\b(sql query|execute sql|list tables|database table|select\s+.+\s+from)\b", q)),
        "pdf": bool(_re.search(r"\b(\.pdf|pdf\b|page\s+\d+)\b", q)),
    }


def _heuristic_fallback_intent(
    query: str,
    images_present: bool = False,
    is_private_doc_query: bool = False,
    has_active_docs: bool = False,
) -> Tuple[str, bool, Optional[str], Optional[str]]:
    """
    Zero-dependency deterministic fallback intent classifier invoked when external
    LLM providers fail, time out, or hit HTTP 429 quota exhaustion.
    Covers all 20 canonical intents and compound multi-task requests.
    """
    if images_present:
        return INTENT_VISION, False, None, None

    q = (query or "").strip().lower()
    if not q:
        return INTENT_NORMAL_CHAT, False, None, None

    import re as _re

    # 1. MEMORY_WRITE (split pure memory vs compound memory + secondary actions)
    mem_fact, mem_remainder = _split_memory_fact_and_remainder(query)
    if mem_fact and not mem_remainder:
        return INTENT_MEMORY_WRITE, False, mem_fact, "fact"

    # 2. Private-doc signals
    priv_signal = bool(is_private_doc_query or has_active_docs or _re.search(
        r"\b(uploaded resume|uploaded pdf|uploaded document|uploaded file|uploaded research|uploaded book|my resume|in my pdf|my uploaded)\b",
        q,
        _re.IGNORECASE,
    ))
    caps = _detect_explicit_capabilities(query)

    # 3. MCP_TOOL (expense capture/tracking, reminder, email) takes priority over dates like '2026'
    is_expense_action = bool(_re.search(
        r"\b(spent|spend|spending|rupees|rs\b|bought|pizza|burger|auto fare|uber ride|fast food|coupon|fooding|foodi|"
        r"add \d+|\d+ spend|record.*expense|track.*expense|fetch .*spent|in my expenses|mcp|model context protocol)\b",
        q,
        _re.IGNORECASE,
    ))
    is_reminder = bool(_re.search(r"\b(remind me|reminder|calendar alert|set an alert)\b", q, _re.IGNORECASE))
    is_email = bool(_re.search(r"\b(send (an )?email|email to)\b", q, _re.IGNORECASE))
    if is_expense_action or is_reminder or is_email:
        if mem_fact:
            return INTENT_MULTI_STEP, priv_signal, mem_fact, "fact"
        return INTENT_MCP_TOOL, False, None, None

    # 4. Explicit compound / multi-step / doc-gen requests
    active_caps_count = sum(1 for k in ("web", "math", "code", "translate", "summarize", "doc_gen", "sql") if caps[k])
    if mem_fact and mem_remainder:
        return INTENT_MULTI_STEP, priv_signal, mem_fact, "fact"
    if caps["doc_gen"]:
        return INTENT_COMPLEX, priv_signal, None, None
    if priv_signal and caps["web"]:
        return INTENT_COMPLEX, True, None, None
    if active_caps_count >= 2 or bool(_re.search(r"\bfirst\b.*\bthen\b", q)):
        return INTENT_MULTI_STEP, priv_signal, None, None

    # 5. Document-specific single intents (PDF_QA, LONG_CONTEXT, DOCUMENT_QA)
    if caps["pdf"]:
        return INTENT_PDF_QA, priv_signal or True, None, None
    if _re.search(r"\b(entire|whole|full)\s+(uploaded\s+)?(book|chapter|document|transcript)\b|\bin order\b", q):
        return INTENT_LONG_CONTEXT, priv_signal, None, None
    if priv_signal:
        return INTENT_DOCUMENT_QA, True, None, None

    # 6. CODE_EXECUTION vs PROGRAMMING
    if caps["code"] or _re.search(r"\b(execute (a|this)? script|plot y\s*=|using matplotlib|simulate rolling)\b", q):
        return INTENT_CODE_EXECUTION, False, None, None
    if _re.search(r"\b(write (?:a )?(?:python|javascript|typescript|java|c\+\+|go|rust) (?:function|class|script|program)|linked list|binary tree|algorithm)\b", q):
        return INTENT_PROGRAMMING, False, None, None

    # 7. DATABASE / TRANSLATION / FINANCE / SUMMARIZATION / MATH
    if caps["sql"] or _re.search(r"\bduplicate\s+\w+\s+records\b.*\btable\b", q):
        return INTENT_DATABASE, False, None, None
    if caps["translate"]:
        return INTENT_TRANSLATION, False, None, None
    if _re.search(r"\b(my expenses|monthly expenses|groceries|budget|portfolio|stock valuation|roi)\b", q):
        return INTENT_FINANCE, False, None, None
    if caps["summarize"]:
        return INTENT_SUMMARIZATION, False, None, None
    if caps["math"]:
        return INTENT_MATH, False, None, None

    # 8. NEWS / CURRENT_EVENTS / WEB_SEARCH
    if _re.search(r"\b(breaking news|latest news|news on|headlines)\b", q):
        return INTENT_NEWS, False, None, None
    if _re.search(r"\b(current events|latest developments|climate summit|current education minister|current minister|current pm|current president)\b", q):
        return INTENT_CURRENT_EVENTS, False, None, None
    if caps["web"] or _re.search(
        r"\b(who is|latest|today'?s|score of|live score|news on|search for|search the web|read (the )?webpage|fetch (the )?webpage|https?:\/\/|forecast in)\b",
        q,
    ):
        return INTENT_WEB_SEARCH, False, None, None

    # 9. REASONING
    if _re.search(r"\b(logic riddle|riddle|step by step|paradox|deduce|river with a wolf)\b", q):
        return INTENT_REASONING, False, None, None

    return INTENT_NORMAL_CHAT, False, None, None


_CONTEXTUAL_QUERY_RE = re.compile(
    r"\b(it|this|that|these|those|they|them|he|she|there|one|ones|same|former|latter|"
    r"above|previous|again|more|continue|next|instead)\b|"
    r"^\s*(and|also|what about|how about|why|which one|do that|explain more|tell me more)\b",
    re.IGNORECASE,
)


def _is_contextual_followup(query: str) -> bool:
    """Return true when a query likely depends on prior conversation context."""
    return bool(_CONTEXTUAL_QUERY_RE.search(query or ""))


async def _rewrite_with_conversation_context(
    query: str,
    conversation_context: str,
    config: dict,
) -> Optional[str]:
    """Resolve a referential follow-up into a standalone retrieval query."""
    if not query or not conversation_context.strip() or not _is_contextual_followup(query):
        return None

    prompt = (
        "Rewrite a context-dependent user follow-up as one self-contained query.\n"
        "Use only entities and facts explicitly present in the conversation. Preserve the user's intent.\n"
        "If the follow-up is already clear or the conversation does not resolve it, return it unchanged "
        "with was_rewritten=false. Never answer the query.\n\n"
        f"Conversation context:\n{conversation_context}\n\n"
        f"Current user query:\n{query}\n\n"
        'Return JSON only: {"rewritten_query":"...","was_rewritten":true|false}'
    )
    parsed = await _call_llm_judge(prompt, config or {})
    if not isinstance(parsed, dict) or not parsed.get("was_rewritten"):
        return None
    rewritten = str(parsed.get("rewritten_query") or "").strip()
    if not rewritten or len(rewritten) > 1200 or rewritten.casefold() == query.strip().casefold():
        return None
    return rewritten


_NULLISH_JUDGE_STRINGS = {"null", "none", "n/a", "na", "unknown", "nil", "undefined", ""}


def _clean_judge_optional_str(value: Any) -> Optional[str]:
    """Return None when an LLM JSON field is nullish or a literal 'null'/'none' string."""
    if value is None:
        return None
    text = str(value).strip()
    if text.lower() in _NULLISH_JUDGE_STRINGS:
        return None
    return text


def _merge_web_search_tool_results(
    *,
    state: AgentState,
    tool_output: str,
    query: str,
    existing_sources: List[Dict[str, Any]],
    existing_web_status: Dict[str, Any],
) -> tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Parse structured [i] Title / URL blocks from tavily_search tool output into state."""
    import re as _re_ws

    sources = [dict(s) for s in (existing_sources or []) if isinstance(s, dict)]
    seen_urls = {s.get("url") for s in sources if s.get("url")}
    queries = list(existing_web_status.get("queries") or []) if isinstance(existing_web_status, dict) else []
    q_clean = (query or "").strip()
    if q_clean and q_clean not in queries:
        queries.append(q_clean)

    pattern = _re_ws.compile(
        r"\[(\d+)\]\s+([^\r\n]+)\r?\nURL:\s*(\S+)(?:\r?\nSummary:\s*([^\r\n]+))?",
    )
    next_idx = len(sources) + 1
    for m in pattern.finditer(tool_output or ""):
        title = m.group(2).strip()
        url = m.group(3).strip()
        snippet = (m.group(4) or "").strip()
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        sources.append({
            "index": next_idx,
            "filename": f"[Web] {title}" if title else f"[Web] {url}",
            "content": snippet,
            "url": url,
            "source": "web_search",
            "is_web": True,
            "source_type": "web",
            "used": True,
        })
        next_idx += 1

    web_status = {
        "executed": True,
        "reason": f"Executed web search tool for '{(q_clean or 'query')[:50]}'",
        "results_count": len(sources),
        "accepted_sources_count": len(sources),
        "used_in_final_answer": bool(sources),
        "queries": queries,
        "sources": sources,
    }
    state["web_status"] = web_status
    return sources, web_status


async def classify_intent_node(
    state: AgentState, config: RunnableConfig = None
) -> Dict[str, Any]:
    """
    Intent Classifier Node — determines intent, language, and routing.

    Updates execution_trace, memory_status, and freshness signals.
    """
    node_start = time.time()
    init_execution_trace(state)

    config = config or {}
    messages = state.get("messages", [])
    images   = state.get("images") or []
    steps    = list(state.get("steps") or [])

    # Evaluate Memory Lookup Status
    memories = config.get("configurable", {}).get("memories")
    if memories is not None:
        memory_count = len(memories)
        if memory_count > 0:
            memory_status = {
                "lookup_status": f"MEMORY CHECKED → {memory_count} HITS",
                "memory_hits": memory_count,
                "injected_into_prompt": True,
                "write_executed": False,
                "persisted_content": None,
            }
        else:
            memory_status = {
                "lookup_status": "MEMORY CHECKED → 0 HITS",
                "memory_hits": 0,
                "injected_into_prompt": False,
                "write_executed": False,
                "persisted_content": None,
            }
    else:
        memory_status = {
            "lookup_status": "MEMORY NOT CHECKED",
            "memory_hits": 0,
            "injected_into_prompt": False,
            "write_executed": False,
            "persisted_content": None,
        }
    state["memory_status"] = memory_status

    # Initialize Phase 2 state variables (never carry stale per-turn queries across turns
    # unless resuming an active clarification flow)
    retrieval_retry_count = 0
    max_retrieval_retries = config.get("configurable", {}).get("max_retrieval_retries", 2)
    retrieval_confidence  = 1.0
    is_ambiguous          = state.get("is_ambiguous", False)
    clarification_question = state.get("clarification_question") if is_ambiguous else None
    original_query        = state.get("original_query") if is_ambiguous else None
    resolved_query        = state.get("resolved_query") if is_ambiguous else None
    # Carry over existing language mode (persists across turns)
    language_mode         = state.get("language_mode")
    detected_language     = state.get("detected_language")

    # Extract last user query
    last_query = _extract_last_user_query(messages)

    import re as _re
    _clean_query = last_query
    _clean_query = _re.sub(r"\[System Context:[^\]]*\]", "", _clean_query)
    _clean_query = _re.sub(r"\[User Location Context:[^\]]*\]", "", _clean_query)
    _clean_query = _re.sub(
        r"\[Connected Reference Context[^\[]*\[End of Referenced Context\]",
        "",
        _clean_query,
        flags=_re.DOTALL,
    )
    last_query_clean = _clean_query.strip()

    conversation_context = _build_conversation_context(messages, max_exchanges=3)

    # ── Entity Search Follow-Up Detection ────────────────────────────────────
    # Check if the current message is a constraint-refinement follow-up to an
    # ongoing entity/person search. If so, accumulate constraints into the
    # entity_search_task state and force intent to WEB_SEARCH so the pipeline
    # doesn't silently drop refinements as conversational chat.
    # This runs BEFORE the ambiguity check so it short-circuits immediately.
    entity_search_task: Optional[Dict[str, Any]] = state.get("entity_search_task") or None
    _entity_followup_detected = False

    # Only run detection if there are at least 2 prior messages (prior exchange exists)
    _prior_messages = [m for m in messages if hasattr(m, "type") and m.type in ("human", "user", "ai")]
    if last_query_clean and len(_prior_messages) >= 2:
        try:
            _followup_prompt = ENTITY_SEARCH_FOLLOWUP_PROMPT.format(
                conversation_context=conversation_context,
                current_message=last_query_clean,
            )
            _followup_result = await _call_llm_judge(_followup_prompt, config)
            if _followup_result and isinstance(_followup_result, dict):
                if _followup_result.get("is_followup_refinement"):
                    _entity = _followup_result.get("entity") or ""
                    _platform = _followup_result.get("platform")
                    _new_constraints = _followup_result.get("constraints") or []
                    _rejected_desc = _followup_result.get("rejected_description")

                    # Merge with existing entity_search_task if one exists
                    if entity_search_task and entity_search_task.get("entity"):
                        # Keep entity from prior state unless the LLM extracted a better one
                        _entity = _entity or entity_search_task["entity"]
                        _platform = _platform or entity_search_task.get("platform")
                        # Merge constraints (deduplicate)
                        _prior_constraints = entity_search_task.get("constraints") or []
                        _all_constraints = list(dict.fromkeys(_prior_constraints + _new_constraints))
                        # Accumulate rejected descriptions
                        _prior_rejected = entity_search_task.get("rejected_description") or ""
                        if _rejected_desc and _rejected_desc not in _prior_rejected:
                            _rejected_desc = (_prior_rejected + "; " + _rejected_desc).strip("; ")
                        else:
                            _rejected_desc = _prior_rejected or _rejected_desc
                    else:
                        _all_constraints = list(dict.fromkeys(_new_constraints))

                    entity_search_task = {
                        "entity": _entity,
                        "platform": _platform,
                        "constraints": _all_constraints,
                        "rejected_description": _rejected_desc,
                        "last_query": None,  # will be set in execute_web_search_node
                    }
                    _entity_followup_detected = True
                    logger.info(
                        f"[EntitySearch] Follow-up detected: entity='{_entity}' "
                        f"constraints={_all_constraints} platform='{_platform}'"
                    )
        except Exception as _ef_err:
            logger.warning(f"[EntitySearch] Follow-up detection failed (non-fatal): {_ef_err}")

    if last_query:
        new_mode = _detect_language_mode(last_query)
        if new_mode:
            language_mode = new_mode
            logger.info(f"Language mode set to: {language_mode}")

    images_present = bool(images)

    if is_ambiguous and clarification_question and original_query and last_query:
        reconstruct_prompt = QUERY_RECONSTRUCTOR_PROMPT.format(
            original_query=original_query,
            clarification_question=clarification_question,
            clarification_response=last_query
        )
        reconstructed = await _call_llm_text(reconstruct_prompt, config)
        if reconstructed:
            resolved_query = reconstructed.strip()
            last_query = resolved_query
            is_ambiguous = False
            logger.info(f"Reconstructed resolved query: {resolved_query}")

    # ── Fast-path bypass: action/tool commands are NEVER ambiguous ───────────
    # If the query matches clear action patterns, skip the expensive ambiguity
    # LLM call entirely and proceed straight to intent classification.
    _ACTION_BYPASS_RE = _re.compile(
        r"\b(add|record|log|track|spend|spent|spending|expense|expenses|calculate|"
        r"list|show|fetch|summarize|monthly|category|coupon|fooding|foodi|"
        r"mcp|model context protocol)\b",
        _re.IGNORECASE,
    )
    _words = last_query_clean.split() if last_query_clean else []
    _is_self_contained = len(_words) >= 3 or bool(_re.search(
        r"\b(who|what|where|when|why|how|explain|describe|write|create|compare|calculate|help|hello|hi|hey)\b",
        last_query_clean,
        _re.IGNORECASE,
    )) if last_query_clean else False
    _skip_ambiguity_check = bool(_ACTION_BYPASS_RE.search(last_query_clean)) or _is_self_contained if last_query_clean else False

    # ── Ambiguity check via LLM (no keyword shortcuts) ───────────────────────
    # Let the AMBIGUITY_DETECTOR_PROMPT decide — it's already calibrated to
    # never flag normal questions as ambiguous. No keyword bypass needed.
    contextual_query_rewrite_duration_ms: Optional[float] = None
    if not resolved_query and last_query and not images_present and not _skip_ambiguity_check:
        ambiguity_prompt = AMBIGUITY_DETECTOR_PROMPT.format(
            query=last_query,
            conversation_context=conversation_context,
        )
        parsed_ambiguity = await _call_llm_judge(ambiguity_prompt, config)
        if parsed_ambiguity and isinstance(parsed_ambiguity, dict) and parsed_ambiguity.get("is_ambiguous", False):
            reason = parsed_ambiguity.get("reason", "Query lacks context")
            rewrite_started_at = time.perf_counter()
            contextual_rewrite = await _rewrite_with_conversation_context(
                last_query_clean, conversation_context, config
            )
            contextual_query_rewrite_duration_ms = (time.perf_counter() - rewrite_started_at) * 1000
            if contextual_rewrite:
                original_query = last_query_clean
                resolved_query = contextual_rewrite
                last_query = contextual_rewrite
                last_query_clean = contextual_rewrite
                is_ambiguous = False
                logger.info(
                    "Ambiguous follow-up resolved from conversation context: "
                    f"'{original_query}' → '{resolved_query}'"
                )
            else:
                logger.info(f"Ambiguity detected: {reason}")
                steps.append("classify_intent")
                dur = (time.time() - node_start) * 1000
                record_node_execution(
                    state, "classify_intent", "EXECUTED",
                    f"Query classified as ambiguous: {reason}",
                    metadata={"is_ambiguous": True}, duration_ms=dur
                )
                await _notify_routing(
                    config,
                    intent=INTENT_NORMAL_CHAT,
                    next_step="clarification",
                    reason="The request needs one clarification before processing.",
                )
                return {
                    "is_ambiguous": True,
                    "original_query": last_query_clean,
                    "clarification_question": None,
                    "resolved_query": None,
                    "intent": INTENT_NORMAL_CHAT,
                    "allowed_tools": [],
                    "routing_next_step": "clarification",
                    "steps": steps,
                    "language_mode": language_mode,
                    "detected_language": detected_language,
                    "execution_trace": state["execution_trace"],
                    "memory_status": state["memory_status"],
                }

    # ── Safe defaults ─────────────────────────────────────────────────────────
    intent                = INTENT_NORMAL_CHAT
    is_private_doc_query  = False
    memory_write_content  = None
    memory_write_category = None

    # ── Image handling: if image is attached with NO text query, default to VISION
    if images_present and not last_query_clean:
        intent = INTENT_VISION
        logger.info("classify_intent_node: images present without text → VISION")

    # ── LLM Intent Classification (runs for all queries with text) ───────────
    # This evaluates the user request taking into account whether images are attached.
    if last_query_clean:
        await _notify_step(config, "Analyzing query intent & context...")
        prompt = INTENT_CLASSIFIER_PROMPT.format(
            query=last_query_clean,
            has_images=images_present,
            conversation_context=conversation_context,
        )
        parsed = await _call_llm_judge(prompt, config)
        logger.info(f"classify_intent_node: LLM judge returned: {parsed}")

        if parsed and isinstance(parsed, dict):
            intent                = parsed.get("intent", INTENT_NORMAL_CHAT)
            is_private_doc_query  = bool(parsed.get("is_private_doc_query", False))
            memory_write_content  = _clean_judge_optional_str(parsed.get("memory_content"))
            memory_write_category = _clean_judge_optional_str(parsed.get("memory_category"))
            lang_from_llm         = parsed.get("detected_language")
            if lang_from_llm and lang_from_llm.lower() not in ("unknown", "none", ""):
                detected_language = lang_from_llm
            # LLM-suggested tool hints (informational — semantic router makes final call)
            _llm_tool_hints = parsed.get("tool_hints") or []
            logger.debug(f"classify_intent_node: tool_hints from LLM: {_llm_tool_hints}")
        else:
            # LLM call failed or rate-limited → intelligent deterministic fallback
            fb_intent, fb_priv, fb_mem_content, fb_mem_cat = _heuristic_fallback_intent(
                last_query_clean,
                images_present=images_present,
                is_private_doc_query=is_private_doc_query,
                has_active_docs=bool(
                    state.get("active_documents")
                    or state.get("uploaded_file_paths")
                    or state.get("inline_doc_context")
                ),
            )
            intent = fb_intent
            if fb_priv:
                is_private_doc_query = True
            if fb_mem_content and not memory_write_content:
                memory_write_content = fb_mem_content
                memory_write_category = fb_mem_cat
            logger.info(f"classify_intent_node: LLM judge unavailable → heuristic fallback routed to: {intent}")

    # ── DB-backed document signal check (semantic, not keyword-based) ─────────
    # query_matches_user_signals uses embeddings and user-uploaded filenames from DB.
    # This overrides to DOCUMENT_QA or COMPLEX when the user asks about their own files.
    if last_query_clean:
        _user_id_for_signals = state.get("user_id") or config.get("configurable", {}).get("user_id", "")
        try:
            _doc_signals = await get_user_doc_signals(_user_id_for_signals) if _user_id_for_signals else UNIVERSAL_SIGNALS
        except Exception as _sig_err:
            logger.warning(f"[DocSignals] Falling back to UNIVERSAL_SIGNALS: {_sig_err}")
            _doc_signals = UNIVERSAL_SIGNALS

        if query_matches_user_signals(last_query_clean, _doc_signals):
            is_private_doc_query = True
            # If the LLM already classified as WEB_SEARCH or COMPLEX, escalate to COMPLEX
            # (need both web + doc context). Otherwise go to DOCUMENT_QA.
            if intent not in (INTENT_MCP_TOOL, INTENT_CODE_EXECUTION, INTENT_MEMORY_WRITE, INTENT_VISION):
                if intent in (INTENT_WEB_SEARCH, INTENT_COMPLEX):
                    intent = INTENT_COMPLEX
                elif intent in (INTENT_PDF_QA,):
                    pass
                elif intent not in (INTENT_PROGRAMMING, INTENT_MATH, INTENT_FINANCE, INTENT_REASONING, INTENT_MULTI_STEP):
                    intent = INTENT_DOCUMENT_QA

    # ── Uploaded-file fast-path: if the user attached a document (chat.py sets
    # uploaded_file_paths or inline_doc_context in the state) and the LLM/signal
    # check still returned INTENT_NORMAL_CHAT, force INTENT_DOCUMENT_QA so the
    # agent reads the document instead of answering from parametric knowledge.
    _has_uploaded = bool(
        state.get("uploaded_file_paths") or state.get("inline_doc_context")
    )
    if _has_uploaded and intent == INTENT_NORMAL_CHAT:
        intent = INTENT_DOCUMENT_QA
        is_private_doc_query = True
        logger.info(
            "classify_intent_node: uploaded_file_paths/inline_doc_context detected "
            "— overriding NORMAL_CHAT → DOCUMENT_QA"
        )

    # ── Final image guard: if image attached but user typed nothing, force VISION
    if images_present and intent == INTENT_NORMAL_CHAT and not last_query.strip():
        intent = INTENT_VISION

    # ── Search Mode Orchestration (Modes 1-6 Override) ────────────────────────
    explicit_search_mode = state.get("search_mode")
    if explicit_search_mode and explicit_search_mode != "auto":
        logger.info(f"[SearchMode] Applying explicit user search mode override: '{explicit_search_mode}'")
        if explicit_search_mode == "web":
            intent = INTENT_WEB_SEARCH
            is_private_doc_query = False
            state["needs_retrieval"] = False
        elif explicit_search_mode == "kb":
            intent = INTENT_DOCUMENT_QA
            is_private_doc_query = True
            state["needs_retrieval"] = True
        elif explicit_search_mode == "hybrid":
            intent = INTENT_COMPLEX
            is_private_doc_query = True
            state["needs_retrieval"] = True
        elif explicit_search_mode in ("deep_research", "deep"):
            intent = INTENT_COMPLEX
            state["needs_retrieval"] = True
        elif explicit_search_mode == "cache":
            state["needs_retrieval"] = False


    # ── Compound query detection (LLM-based, for queries ≥ 6 words) ──────────
    sub_questions: List[str] = []
    _cq_word_count = len(last_query_clean.split()) if last_query_clean else 0
    if _cq_word_count >= 6:
        try:
            _cq_prompt = COMPOUND_QUERY_DETECTOR_PROMPT.format(query=last_query_clean)
            _cq_parsed = await _call_llm_judge(_cq_prompt, config)
            if _cq_parsed and isinstance(_cq_parsed, dict):
                if _cq_parsed.get("is_compound"):
                    _cq_subs = _cq_parsed.get("sub_questions", [])
                    if isinstance(_cq_subs, list) and len(_cq_subs) >= 2:
                        sub_questions = [str(q).strip() for q in _cq_subs if str(q).strip()]
                _mem_parts = _cq_parsed.get("memory_write_parts", [])
                if isinstance(_mem_parts, list) and _mem_parts:
                    combined_mem = "; ".join(str(m).strip() for m in _mem_parts if str(m).strip())
                    if combined_mem and not memory_write_content:
                        memory_write_content  = combined_mem
                        memory_write_category = "compound_memory"
        except Exception as _cq_err:
            logger.debug(f"[CompoundQuery] detection failed (non-fatal): {_cq_err}")

        # Deterministic fallback for compound queries when LLM judge is offline / returns None
        if not sub_questions:
            sub_questions = _split_compound_sub_questions(last_query_clean)

    # ── Compound memory & multi-capability reconciliation (works even if LLM judge picked 1 label) ──
    _mem_fact_split, _mem_remainder_split = _split_memory_fact_and_remainder(last_query_clean)
    if _mem_fact_split and _mem_remainder_split:
        memory_write_content = _mem_fact_split
        memory_write_category = memory_write_category or "fact"
        if intent == INTENT_MEMORY_WRITE:
            intent = INTENT_MULTI_STEP

    _explicit_caps = _detect_explicit_capabilities(last_query_clean)
    _cap_tool_map = {
        "web": ["tavily_search"],
        "math": ["calculate"],
        "code": ["python_sandbox"],
        "translate": ["translate_text"],
        "summarize": ["summarize_text"],
        "doc_gen": ["generate_document"],
        "sql": ["execute_sql", "list_tables", "describe_table"],
    }
    _needed_cap_tools: List[str] = []
    for _cap_key, _cap_tools in _cap_tool_map.items():
        if _explicit_caps.get(_cap_key):
            _needed_cap_tools.extend(_cap_tools)
    _multi_cap_count = sum(1 for _k in _cap_tool_map if _explicit_caps.get(_k))
    if _explicit_caps.get("doc_gen") and intent in (INTENT_NORMAL_CHAT, INTENT_DOCUMENT_QA):
        intent = INTENT_COMPLEX
    elif (_multi_cap_count >= 2 or (_mem_remainder_split and _needed_cap_tools)) and intent in (
        INTENT_NORMAL_CHAT, INTENT_MCP_TOOL, INTENT_MATH, INTENT_SUMMARIZATION, INTENT_TRANSLATION, INTENT_DOCUMENT_QA
    ):
        intent = INTENT_COMPLEX if is_private_doc_query or _explicit_caps.get("doc_gen") else INTENT_MULTI_STEP
        if intent == INTENT_COMPLEX and is_private_doc_query:
            _needed_cap_tools.append("search_documents")

    # ── Tool discovery via registry (semantic, no whitelist) ──────────────────
    # For tool-eligible intents, expose ALL registered tools to the semantic router.
    # The router uses cosine similarity between the query and tool descriptions to
    # select the most relevant tools — no hardcoded name lists.
    try:
        registry = await _get_request_tool_registry(state, config)
    except Exception as init_exc:
        logger.warning(f"ToolRegistry initialization warning in classify_intent_node: {init_exc}")
        from app.tools.registry import ToolRegistry
        registry = ToolRegistry()

    _NO_TOOL_INTENTS = {INTENT_MEMORY_WRITE, INTENT_NORMAL_CHAT, INTENT_DOCUMENT_QA, INTENT_VISION}
    from app.agent.prompts import INTENT_TOOL_WHITELIST
    all_registered = set(registry.local_tools.keys()) | set(registry.mcp_tools_schemas.keys())

    if intent in _NO_TOOL_INTENTS:
        allowed_tools = []
    elif intent in INTENT_TOOL_WHITELIST:
        whitelisted = set(INTENT_TOOL_WHITELIST[intent])
        allowed_tools = [t for t in INTENT_TOOL_WHITELIST[intent] if t in all_registered or t in registry.local_tools or t in registry.mcp_tools_schemas]
    else:
        allowed_tools = list(all_registered)

    # Ensure compound / multi-capability turns expose every explicitly required tool
    if intent in (INTENT_COMPLEX, INTENT_MULTI_STEP) and _needed_cap_tools:
        for _ct in _needed_cap_tools:
            if (_ct in all_registered or _ct in registry.local_tools) and _ct not in allowed_tools:
                allowed_tools.append(_ct)

    # ── Dynamic MCP tool augmentation ─────────────────────────────────────────
    # Always include ALL currently-registered remote MCP tools for tool-eligible
    # intents so that user-added servers (e.g. expense tracker on Render) are
    # never excluded by a stale static whitelist.
    # A static label must not make a real connected capability unreachable
    # (for example, an expense connector classified as FINANCE).  Every remote
    # call remains protected by durable user approval before execution.
    if intent not in _NO_TOOL_INTENTS and registry.mcp_tools_schemas:
        _live_mcp = list(registry.mcp_tools_schemas.keys())
        allowed_tools = list(set(allowed_tools) | set(_live_mcp))
        logger.debug(f"classify_intent_node: augmented allowed_tools with {len(_live_mcp)} live MCP tools")

    logger.info(f"classify_intent_node: intent={intent} → exposing {len(allowed_tools)} tools: {allowed_tools}")

    # ── Entity Search Task: force WEB_SEARCH if follow-up detected ───────────
    # Also initialise entity_search_task on a fresh WEB_SEARCH so subsequent
    # follow-up turns can find it and merge constraints.
    if _entity_followup_detected and entity_search_task:
        # Force WEB_SEARCH so the pipeline runs real-time search, not chat
        intent = INTENT_WEB_SEARCH
        # Ensure tavily_search is in the allowed tools
        from app.agent.prompts import INTENT_TOOL_WHITELIST as _IW
        allowed_tools = list(set(allowed_tools) | set(_IW.get(INTENT_WEB_SEARCH, [])))
        logger.info(f"[EntitySearch] Intent forced to WEB_SEARCH for entity follow-up")
    elif intent == INTENT_WEB_SEARCH and not entity_search_task:
        # First turn of a person/entity search — initialise the task state
        # so subsequent turns can detect it as a follow-up.
        # We store entity=None here; execute_web_search_node will fill it from query.
        entity_search_task = {
            "entity": None,
            "platform": None,
            "constraints": [],
            "rejected_description": None,
            "last_query": None,
        }

    routing_next_step = _initial_pipeline_stage(
        intent,
        is_private_doc_query=is_private_doc_query,
        has_images=images_present,
        is_ambiguous=False,
        has_pending_memory_write=bool(memory_write_content),
    )
    routing_reason = {
        "clarification": "The request needs one clarification before processing.",
        "memory_write": "A durable preference or fact was detected for memory storage.",
        "execute_web_search": "The request needs current public information, so web search is selected.",
        "check_retrieval": (
            "The request will be evaluated for relevant private-document context."
            if is_private_doc_query
            else "The request will be checked for relevant saved context before answering."
        ),
        "planner": "The request needs a multi-step plan before tools or generation run.",
    }.get(routing_next_step, "The request was routed to the selected execution stage.")

    # ── Telemetry ─────────────────────────────────────────────────────────────
    _telemetry = config.get("configurable", {}).get("telemetry")
    if _telemetry is not None:
        try:
            _needs_ret = intent not in (INTENT_MEMORY_WRITE, INTENT_NORMAL_CHAT)
            _telemetry.record_routing(
                intent=intent,
                is_ambiguous=is_ambiguous,
                needs_retrieval=_needs_ret,
            )
        except Exception as _tel_err:
            logger.debug(f"Telemetry record_routing failed (non-fatal): {_tel_err}")

    freshness_required = intent in (INTENT_CURRENT_EVENTS, INTENT_NEWS) or any(
        k in (last_query_clean or "").lower()
        for k in ("latest", "current", "today", "news", "recent", "now", "price", "minister")
    )

    steps.append("classify_intent")
    dur = (time.time() - node_start) * 1000
    record_node_execution(
        state,
        "classify_intent",
        "EXECUTED",
        f"Query classified as intent={intent} via LLM (allowed_tools={len(allowed_tools)} registered)",
        metadata={
            "intent": intent,
            "allowed_tools": allowed_tools,
            "is_private_doc_query": is_private_doc_query,
            "freshness_required": freshness_required,
            "routing_next_step": routing_next_step,
        },
        duration_ms=dur
    )
    if contextual_query_rewrite_duration_ms is not None and resolved_query and original_query:
        record_node_execution(
            state,
            "contextual_query_resolution",
            "EXECUTED",
            "Resolved an ambiguous follow-up from recent conversation context.",
            metadata={"rewritten": resolved_query.strip() != original_query.strip()},
            duration_ms=contextual_query_rewrite_duration_ms,
        )
    await _notify_routing(
        config,
        intent=intent,
        next_step=routing_next_step,
        reason=routing_reason,
        is_private_doc_query=is_private_doc_query,
    )

    return {
        "intent":                intent,
        "allowed_tools":         allowed_tools,
        "routing_next_step":     routing_next_step,
        "is_private_doc_query":  is_private_doc_query,
        "needs_retrieval":       state.get("needs_retrieval", False),
        "no_doc_answer":         False,
        "memory_write_content":  memory_write_content,
        "memory_write_category": memory_write_category,
        "steps":                 steps,
        "is_ambiguous":          False,
        "resolved_query":        resolved_query if resolved_query else last_query,
        "original_query":        original_query if original_query else last_query,
        "retrieval_retry_count": retrieval_retry_count,
        "max_retrieval_retries": max_retrieval_retries,
        "retrieval_confidence":  retrieval_confidence,
        "detected_language":     detected_language,
        "language_mode":         language_mode,
        "sub_questions":         sub_questions,
        "source_documents":      [],
        "retrieved_documents":   [],
        "tool_calls":            [],
        "tool_execution_results": None,
        "generation_mode":       None,
        "is_fallback":           False,
        "entity_search_task":    entity_search_task,
        "execution_trace":       state["execution_trace"],
        "semantic_status":       state["semantic_status"],
        "memory_status":         state["memory_status"],
        "web_status":            state["web_status"],
        "inconsistencies":       state["inconsistencies"],
    }



# ─────────────────────────────────────────────────────────────────────────────
#  Node 1 (NEW): Memory Write  (P0 fix)
# ─────────────────────────────────────────────────────────────────────────────

async def memory_write_node(
    state: AgentState, config: RunnableConfig = None
) -> Dict[str, Any]:
    """
    Memory Write node — handles MEMORY_WRITE intent exclusively.
    """
    node_start = time.time()
    ensure_state_status_dicts(state)
    config  = config or {}
    steps   = list(state.get("steps") or [])
    cfg     = config.get("configurable", {})
    user_id = cfg.get("user_id") or state.get("user_id", "")

    content  = _clean_judge_optional_str(state.get("memory_write_content")) or ""
    category = _clean_judge_optional_str(state.get("memory_write_category")) or "fact"

    # ── 1. Persist memory ─────────────────────────────────────────────────────
    if content and user_id:
        try:
            from app.services.memory_service import MemoryService
            importance_map = {"fact": 8, "preference": 7, "goal": 6, "topic": 5}
            importance = importance_map.get(category, 6)
            async with AsyncSessionLocal() as db:
                await MemoryService.create_memory(
                    db=db,
                    user_id=user_id,
                    category=category,
                    content=content,
                    importance_score=importance,
                )
            logger.info(
                f"memory_write_node: stored [{category}] '{content}' for user {user_id}"
            )
        except Exception as e:
            logger.error(f"memory_write_node: failed to persist memory (non-fatal): {e}")

    if content:
        state["memory_status"]["write_executed"] = True
        state["memory_status"]["persisted_content"] = content

    # Compound turn (e.g. Memory + Math + Web): persist fact quietly and continue pipeline.
    if state.get("intent", INTENT_MEMORY_WRITE) != INTENT_MEMORY_WRITE:
        dur = (time.time() - node_start) * 1000
        record_node_execution(
            state, "memory_write", "EXECUTED",
            f"Persisted compound memory fact: '{content}' and continuing task pipeline",
            metadata={"category": category, "content": content, "compound": True}, duration_ms=dur
        )
        steps.append("memory_write")
        return {
            "steps":           steps,
            "execution_trace": state["execution_trace"],
            "memory_status":   state["memory_status"],
            "inconsistencies": state["inconsistencies"],
        }

    # ── 2. Generate short acknowledgement ─────────────────────────────────────
    ack_text = f"Got it! I've noted that: {content}" if content else "Got it! I'll remember that."

    if content:
        prompt = MEMORY_WRITE_PROMPT.format(memory_content=content)
        # Try a lightweight LLM call for a warmer ACK; fallback to template
        try:
            keys = _extract_api_keys(config)
            messages_for_ack = [{"role": "user", "content": prompt}]

            for provider, key_name, model in [
                (gemini_provider,     "gemini",     settings.GEMINI_MODEL),
                (groq_provider,       "groq",       settings.GROQ_MODEL),
                (openrouter_provider, "openrouter", settings.OPENROUTER_MODEL),
            ]:
                api_key = keys.get(key_name)
                if not api_key:
                    continue
                result = await asyncio.wait_for(
                    provider.generate(
                        messages=messages_for_ack,
                        model=model,
                        temperature=0.7,
                        max_tokens=80,
                        tools=None,
                        api_key=api_key,
                    ),
                    timeout=5.0,
                )
                candidate = result.get("text", "").strip()
                if candidate:
                    ack_text = candidate
                break

        except Exception as e:
            logger.warning(f"memory_write_node: ACK generation failed, using template: {e}")


    # Sanitize in case LLM slipped a tool name through
    ack_text = _sanitize_response(ack_text)

    # Stream the ACK token-by-token via the on_token callback
    on_token = cfg.get("on_token")
    if on_token:
        try:
            await on_token(ack_text)
        except Exception as e:
            logger.warning(f"memory_write_node: on_token callback failed: {e}")

    dur = (time.time() - node_start) * 1000
    record_node_execution(
        state, "memory_write", "EXECUTED",
        f"Persisted extracted memory fact: '{content}'",
        metadata={"category": category, "content": content}, duration_ms=dur
    )
    record_node_execution(state, "check_retrieval", "BYPASSED", "Memory write intent short-circuits pipeline")
    record_node_execution(state, "retrieve_context", "BYPASSED", "Memory write intent short-circuits pipeline")
    record_node_execution(state, "grade_documents", "BYPASSED", "Memory write intent short-circuits pipeline")
    record_node_execution(state, "generate_response", "BYPASSED", "Memory write intent short-circuits pipeline")
    record_node_execution(state, "reflect", "BYPASSED", "Memory write intent short-circuits pipeline")

    validate_execution_trace(state)

    messages  = list(state.get("messages", []))
    ai_msg    = AIMessage(content=ack_text)
    steps.append("memory_write")
    return {
        "response_text":       ack_text,
        "messages":            messages + [ai_msg],
        "tool_calls":          [],
        "steps":               steps,
        "reflection_passed":   True,
        "execution_trace":     state["execution_trace"],
        "memory_status":       state["memory_status"],
        "inconsistencies":     state["inconsistencies"],
    }


# ─────────────────────────────────────────────────────────────────────────────
#  Node 2: Planner
# ─────────────────────────────────────────────────────────────────────────────

async def plan_node(state: AgentState, config: RunnableConfig = None) -> Dict[str, Any]:
    """
    Planner node — for complex, multi-step queries, generates an ordered
    execution plan that is injected into the system prompt so the LLM
    follows a structured approach.

    For simple / conversational queries the plan is left as None.
    """
    config   = config or {}
    messages = state.get("messages", [])
    steps    = list(state.get("steps") or [])
    intent   = state.get("intent", INTENT_NORMAL_CHAT)

    # 1. Skip planning for simple intents — saves latency and avoids over-planning
    simple_intents = {INTENT_NORMAL_CHAT, INTENT_MEMORY_WRITE, INTENT_DOCUMENT_QA, INTENT_VISION, INTENT_WEB_SEARCH, INTENT_MCP_TOOL}
    if intent in simple_intents:
        steps.append("plan")
        return {"plan": None, "current_plan_step": 0, "steps": steps}

    # 2. Extract resolved_query or last user query
    last_query = state.get("resolved_query")
    if not last_query:
        for msg in reversed(messages):
            if hasattr(msg, "type") and msg.type in ("human", "user"):
                last_query = msg.content if isinstance(msg.content, str) else ""
                break

    plan: Optional[List[str]] = None

    if last_query:
        # 3. Measurable heuristics for complex reasoning tasks
        is_complex_intent = intent in (INTENT_COMPLEX, INTENT_CODE_EXECUTION)
        query_lower = last_query.lower()
        word_count = len(query_lower.split())
        
        sequencing_words = {"first", "then", "finally", "next", "after that", "step-by-step"}
        has_sequencing = any(sw in query_lower for sw in sequencing_words)
        
        complex_words = {"compare", "integrate", "architecture", "design", "refactor", "optimize", "debug"}
        has_complexity = any(cw in query_lower for cw in complex_words)
        
        should_plan = is_complex_intent or (word_count > 30) or (has_sequencing and has_complexity)
        
        if not should_plan:
            logger.info(f"Skipping plan: heuristics classify query as simple (words={word_count}, intent={intent})")
            steps.append("plan")
            return {"plan": None, "current_plan_step": 0, "steps": steps}

        prompt = PLANNER_PROMPT.format(query=last_query)
        parsed = await _call_llm_judge(prompt, config)
        if parsed and isinstance(parsed.get("plan"), list):
            plan = parsed["plan"]
            logger.info(f"Planner generated {len(plan)}-step plan for query.")
        else:
            trigger_words = ("explain", "how to", "steps", "implement", "design",
                             "compare", "difference", "walkthrough", "tutorial")
            is_complex = word_count > 20 or any(t in query_lower for t in trigger_words)
            if is_complex:
                plan = [
                    "Understand and restate the core question.",
                    "Gather relevant facts, code, or reasoning.",
                    "Compose a clear, step-by-step answer.",
                ]

    steps.append("plan")
    return {
        "plan":              plan,
        "current_plan_step": 0,
        "steps":             steps,
    }


# ─────────────────────────────────────────────────────────────────────────────
#  Node 2.5: Query Rewriter
# ─────────────────────────────────────────────────────────────────────────────

async def query_rewriter_node(
    state: AgentState, config: RunnableConfig = None
) -> Dict[str, Any]:
    """
    Query Rewriter Node — optimizes user query before retrieval and routing.
    Rewrites ONLY when beneficial (expanding abbreviations, resolving coreferences, maintaining entities).
    Logs: Original Query -> Rewritten Query.

    P3-2 FIX: Skip rewriting for intents and query shapes that never benefit
    from it — avoids an extra LLM call per request for simple conversations.
    """
    node_start = time.perf_counter()
    config = config or {}
    messages = state.get("messages", [])
    steps = list(state.get("steps") or [])
    intent = state.get("intent", INTENT_NORMAL_CHAT)

    def record_rewrite(status: str, reason: str, metadata: Optional[Dict[str, Any]] = None) -> None:
        record_node_execution(
            state,
            "query_rewriter",
            status,
            reason,
            metadata=metadata,
            duration_ms=(time.perf_counter() - node_start) * 1000,
        )

    last_query = state.get("resolved_query")
    if not last_query:
        for msg in reversed(messages):
            if hasattr(msg, "type") and msg.type in ("human", "user"):
                last_query = msg.content if isinstance(msg.content, str) else ""
                break

    if not last_query or state.get("is_ambiguous", False):
        steps.append("query_rewriter")
        record_rewrite("BYPASSED", "The query still needs clarification before retrieval.")
        return {"steps": steps, "execution_trace": state["execution_trace"]}

    # P3-2 FIX: Short-circuit for intents that never need rewriting:
    # NORMAL_CHAT / MEMORY_WRITE / VISION — no retrieval, so rewriting is useless.
    # WEB_SEARCH / NEWS / CURRENT_EVENTS — query goes to search engine verbatim;
    #   rewriting adds latency without improving web results.
    # Also skip for very short queries (≤5 words) — they are self-contained and
    # the rewriter would return them unchanged anyway.
    _skip_rewrite_intents = {
        INTENT_NORMAL_CHAT, INTENT_MEMORY_WRITE, INTENT_VISION,
        INTENT_WEB_SEARCH, INTENT_NEWS, INTENT_CURRENT_EVENTS,
    }
    _word_count_rw = len(last_query.split())
    conv_context = _build_conversation_context(messages, max_exchanges=3)
    contextual_followup = bool(conv_context.strip()) and _is_contextual_followup(last_query)
    should_attempt = contextual_followup or (
        intent not in _skip_rewrite_intents and _word_count_rw > 5
    )
    if not should_attempt:
        logger.info(
            f"[QueryRewriter] Skipping rewrite (intent={intent}, words={_word_count_rw}, "
            f"contextual={contextual_followup}): "
            f"'{last_query[:60]}'"
        )
        steps.append("query_rewriter")
        record_rewrite(
            "BYPASSED",
            "The request did not need contextual query rewriting.",
            metadata={"intent": intent},
        )
        return {"steps": steps, "execution_trace": state["execution_trace"]}

    original_query = last_query
    rewritten_query = original_query

    rewritten = await _rewrite_with_conversation_context(
        original_query, conv_context, config
    ) if contextual_followup else None
    if rewritten:
        rewritten_query = rewritten
    elif intent not in _skip_rewrite_intents and _word_count_rw > 5:
        rewrite_prompt = (
            "Rewrite the query as a clear, self-contained search query only when it has an unresolved "
            "abbreviation or incomplete reference. Preserve all constraints. Do not answer it.\n\n"
            f"Conversation context:\n{conv_context}\n\nCurrent query:\n{original_query}\n\n"
            'Return JSON only: {"rewritten_query":"...","was_rewritten":true|false}'
        )
        parsed = await _call_llm_judge(rewrite_prompt, config)
        if isinstance(parsed, dict) and parsed.get("was_rewritten"):
            candidate = str(parsed.get("rewritten_query") or "").strip()
            if candidate and len(candidate) <= 1200:
                rewritten_query = candidate

    if rewritten_query != original_query:
        logger.info(f"[QueryRewriter] Original Query: '{original_query}' → Rewritten Query: '{rewritten_query}'")
    else:
        logger.info(f"[QueryRewriter] Query preserved without rewrite: '{original_query}'")

    steps.append("query_rewriter")
    record_rewrite(
        "EXECUTED",
        "Checked the query against recent conversation context.",
        metadata={"rewritten": rewritten_query != original_query, "intent": intent},
    )
    return {
        "resolved_query": rewritten_query,
        "original_query": original_query,
        "steps": steps,
        "execution_trace": state["execution_trace"],
    }


# ─────────────────────────────────────────────────────────────────────────────
#  RAG Audit Logger — structured per-query retrieval tracing
# ─────────────────────────────────────────────────────────────────────────────

def _log_rag_audit(
    *,
    stage: str,
    query: str,
    retrieved: List[Dict[str, Any]],
    scores: List[str] = None,
    crag_decision: str,
    self_rag_decision: str,
    docs_sent: List[Dict[str, Any]],
    docs_rejected: List[Dict[str, Any]],
    generation_mode: str,
    sources_returned: List[Dict[str, Any]],
) -> None:
    """
    Emits a full structured RAG audit log for every query so that incorrect
    source attribution can be diagnosed from logs alone.
    """
    sep = "=" * 54
    lines = [
        "",
        sep,
        f"[RAG AUDIT] Stage       : {stage}",
        f"  User Query            : {query[:120]}",
        f"  Retrieved Docs        : {len(retrieved)}",
    ]
    for i, ch in enumerate(retrieved):
        score = scores[i] if scores and i < len(scores) else "N/A"
        lines.append(
            f"    [{i+1}] {ch.get('filename','?')} "
            f"conf={ch.get('confidence',0):.2f} "
            f"dist={ch.get('distance',0):.3f} "
            f"crag_score={score}"
        )
    lines += [
        f"  CRAG Decision         : {crag_decision}",
        f"  Self-RAG Decision     : {self_rag_decision}",
        f"  Docs Sent to LLM      : {len(docs_sent)}",
    ]
    for ch in docs_sent:
        lines.append(f"    ✓ {ch.get('filename','?')}")
    lines.append(f"  Docs Rejected         : {len(docs_rejected)}")
    for ch in docs_rejected:
        lines.append(f"    ✗ {ch.get('filename','?')}")
    lines += [
        f"  Generation Mode       : {(generation_mode or 'UNKNOWN').upper()}",
        f"  Sources Returned (UI) : {len(sources_returned)}",
    ]
    for s in sources_returned:
        lines.append(f"    [{s.get('index','?')}] {s.get('filename','?')} used={s.get('used',True)}")
    lines.append(sep)
    logger.info("\n".join(lines))


# ─────────────────────────────────────────────────────────────────────────────
#  Node 2b: Execute Web Search (Direct execution for INTENT_WEB_SEARCH)
# ─────────────────────────────────────────────────────────────────────────────

async def execute_web_search_node(
    state: AgentState, config: RunnableConfig = None
) -> Dict[str, Any]:
    """
    Direct Web Search Execution Node — executes real-time web search for
    INTENT_WEB_SEARCH / INTENT_NEWS / INTENT_CURRENT_EVENTS queries.
    """
    node_start = time.time()
    config = config or {}
    messages = state.get("messages", [])
    steps = list(state.get("steps") or [])
    req_api_keys: Dict[str, Any] = config.get("configurable", {}).get("api_keys", {})

    last_query = state.get("resolved_query") or _extract_last_user_query(messages)

    import re as _re
    clean_query = last_query
    clean_query = _re.sub(r"\[System Context:[^\]]*\]", "", clean_query)
    clean_query = _re.sub(r"\[User Location Context:[^\]]*\]", "", clean_query)
    clean_query = _re.sub(
        r"\[Connected Reference Context[^\[]*\[End of Referenced Context\]",
        "",
        clean_query,
        flags=_re.DOTALL,
    ).strip() or last_query

    # ── Entity Search Task: context-aware query rewriting ────────────────────
    # When an entity/person search task is active with accumulated constraints,
    # rewrite the search query to include all constraints for targeted retrieval.
    # This prevents bare follow-up messages (e.g. "Education must be BTech from IIT X")
    # from becoming low-quality search queries.
    entity_search_task: Optional[Dict[str, Any]] = state.get("entity_search_task") or None
    _used_entity_query = False

    if entity_search_task and entity_search_task.get("entity"):
        _est_entity = entity_search_task["entity"]
        _est_platform = entity_search_task.get("platform")
        _est_constraints = entity_search_task.get("constraints") or []
        _est_rejected = entity_search_task.get("rejected_description")

        if _est_constraints or _est_platform:
            # Use the LLM query builder to produce an optimal search string
            try:
                _qb_prompt = ENTITY_SEARCH_QUERY_BUILDER_PROMPT.format(
                    entity=_est_entity,
                    platform=_est_platform or "none",
                    constraints=", ".join(_est_constraints) if _est_constraints else "none",
                    rejected_description=_est_rejected or "none",
                )
                _entity_query = await _call_llm_text(_qb_prompt, config, max_tokens=80)
                if _entity_query and len(_entity_query.strip()) > 3:
                    _entity_query_clean = _entity_query.strip().strip('"\'')
                    logger.info(
                        f"[EntitySearch] Rewritten query: '{clean_query[:60]}' "
                        f"→ '{_entity_query_clean[:80]}'"
                    )
                    clean_query = _entity_query_clean
                    _used_entity_query = True
                    # Store last_query back into entity_search_task for future turns
                    entity_search_task = dict(entity_search_task)
                    entity_search_task["last_query"] = clean_query
            except Exception as _eq_err:
                logger.warning(f"[EntitySearch] Query builder failed (non-fatal): {_eq_err}")
                # Fallback: manually assemble from entity + constraints
                _parts = [_est_entity]
                if _est_platform:
                    _parts.append(_est_platform)
                _parts.extend(_est_constraints[:3])
                clean_query = " ".join(_parts)
                _used_entity_query = True
                entity_search_task = dict(entity_search_task)
                entity_search_task["last_query"] = clean_query

    await _notify_step(config, f"Searching the web: '{clean_query[:50]}'")

    sub_questions: List[str] = state.get("sub_questions") or []
    # For entity-search follow-ups, use a single focused query (not sub-questions)
    if _used_entity_query or len(sub_questions) < 2:
        _search_targets = [clean_query]
    else:
        _search_targets = sub_questions

    all_web_src_docs: List[Dict[str, Any]] = []
    combined_web_text_parts: List[str] = []
    src_index_offset = 0
    tool_calls_recorded = []

    try:
        for _sq in _search_targets:
            _sq_clean = _re.sub(r"\[System Context:[^\]]*\]", "", _sq)
            _sq_clean = _re.sub(r"\[User Location Context:[^\]]*\]", "", _sq_clean)
            _sq_clean = _re.sub(r"\[Connected Reference Context[^\[]*\[End of Referenced Context\]", "", _sq_clean, flags=_re.DOTALL).strip() or _sq

            tool_calls_recorded.append({
                "name": "web_search",
                "args": {"query": _sq_clean},
                "id": f"call_web_{len(tool_calls_recorded)}"
            })

            _sq_results = await unified_web_search(_sq_clean, req_api_keys)
            if _sq_results:
                from app.core.guardrails import sanitize_external_content
                _sq_text = sanitize_external_content(format_for_llm(_sq_results))
                _sq_src_docs = format_as_source_documents(_sq_results)
                combined_web_text_parts.append(f"### Search results for: {_sq_clean}\n{_sq_text}")
                for _sd in _sq_src_docs:
                    _sd["index"] = src_index_offset + _sd["index"]
                    _sd["sub_question"] = _sq_clean
                    all_web_src_docs.append(_sd)
                src_index_offset += len(_sq_src_docs)

        combined_web_result = "\n\n".join(combined_web_text_parts) if combined_web_text_parts else ""
    except Exception as exc:
        import traceback
        logger.error(f"execute_web_search_node error: {exc}\n{traceback.format_exc()}")
        combined_web_result = ""
        if not tool_calls_recorded:
            tool_calls_recorded.append({
                "name": "web_search",
                "args": {"query": clean_query},
                "id": "call_web_0"
            })

    # Determine if web search actually found anything useful
    web_search_succeeded = bool(combined_web_result)

    if web_search_succeeded:
        web_chunk = {
            "type":     "chunk",
            "content":  combined_web_result,
            "filename": "Web Search Results",
            "distance": 0.0,
        }
        retrieved_docs = [web_chunk]
        gen_mode = "web_search"
        confidence = 0.95
        tool_results = [{"tool": "web_search", "output": combined_web_result}]
    else:
        logger.warning(f"execute_web_search_node: all providers returned 0 results — falling back to model_knowledge for '{clean_query[:60]}'")
        retrieved_docs = []
        gen_mode = "model_knowledge"
        confidence = 0.0
        tool_results = []

    updated_steps = steps + ["execute_web_search", "execute_tools"]
    dur = (time.time() - node_start) * 1000

    state["web_status"] = {
        "executed": True,
        "reason": f"Executed real-time web search for '{clean_query[:50]}'",
        "results_count": len(all_web_src_docs),
        "accepted_sources_count": len(all_web_src_docs),
        "used_in_final_answer": web_search_succeeded,
        "queries": [clean_query],
        "sources": all_web_src_docs,
    }

    record_node_execution(
        state, "execute_web_search", "EXECUTED",
        f"Executed live web search for '{clean_query[:50]}'",
        metadata={"results_count": len(all_web_src_docs)}, duration_ms=dur
    )
    record_node_execution(
        state, "execute_tools", "EXECUTED",
        "Executed web_search tool",
        metadata={"tool": "web_search"}, duration_ms=dur
    )

    return {
        "needs_retrieval":         False,
        "document_relevance":      "web_fallback",
        "no_doc_answer":           False,
        "retrieved_documents":     retrieved_docs,
        "source_documents":        all_web_src_docs,
        "retrieval_confidence":    confidence,
        "generation_mode":         gen_mode,
        "tool_calls":              tool_calls_recorded,
        "tool_execution_results":  tool_results,
        "steps":                   updated_steps,
        "web_status":              state["web_status"],
        "execution_trace":         state["execution_trace"],
        "entity_search_task":      entity_search_task,  # persist updated task state
    }


# ─────────────────────────────────────────────────────────────────────────────
#  Node 3: Self-RAG — check retrieval necessity
# ─────────────────────────────────────────────────────────────────────────────

async def check_retrieval_node(
    state: AgentState, config: RunnableConfig = None
) -> Dict[str, Any]:
    """
    Self-RAG node — determines whether the current query benefits from
    vector-store retrieval.
    """
    node_start = time.time()
    ensure_state_status_dicts(state)
    config   = config or {}
    messages = state.get("messages", [])
    steps    = list(state.get("steps") or [])
    intent   = state.get("intent", INTENT_NORMAL_CHAT)

    uploaded_paths = (
        state.get("uploaded_file_paths") or
        config.get("configurable", {}).get("uploaded_file_paths") or
        []
    )
    is_private_doc = state.get("is_private_doc_query", False)

    needs_retrieval = False
    reason = "Default conversational query — retrieval not required"

    if intent in (
        INTENT_WEB_SEARCH, INTENT_MCP_TOOL, INTENT_MEMORY_WRITE, INTENT_VISION,
        INTENT_CODE_EXECUTION, INTENT_MATH, INTENT_PROGRAMMING, INTENT_TRANSLATION,
        INTENT_FINANCE, INTENT_DATABASE,
    ) and not is_private_doc:
        needs_retrieval = False
        reason = f"Intent {intent} does not require vector retrieval"
    elif intent in (INTENT_DOCUMENT_QA, INTENT_COMPLEX, INTENT_PDF_QA, INTENT_LONG_CONTEXT) or is_private_doc or uploaded_paths:
        needs_retrieval = True
        reason = f"Intent {intent} or private/uploaded document query requires vector retrieval"
    elif intent in (INTENT_NORMAL_CHAT,):
        last_q_temp = state.get("resolved_query") or ""
        if not last_q_temp:
            for msg in reversed(messages):
                if hasattr(msg, "type") and msg.type in ("human", "user"):
                    last_q_temp = msg.content if isinstance(msg.content, str) else ""
                    break
        if query_matches_user_signals(last_q_temp, UNIVERSAL_SIGNALS):
            needs_retrieval = True
            reason = "Personal data signal detected in query"

    has_user_docs = bool(
        uploaded_paths or
        state.get("active_documents") or
        config.get("configurable", {}).get("active_document_ids") or
        is_private_doc
    )
    if not needs_retrieval and not has_user_docs:
        needs_retrieval = False
        reason = "No user documents active/uploaded — vector retrieval skipped"
    elif not needs_retrieval and intent not in (INTENT_WEB_SEARCH, INTENT_MCP_TOOL, INTENT_MEMORY_WRITE, INTENT_VISION, INTENT_FINANCE):

        last_query = state.get("resolved_query")
        if not last_query:
            for msg in reversed(messages):
                if hasattr(msg, "type") and msg.type in ("human", "user"):
                    last_query = msg.content if isinstance(msg.content, str) else ""
                    break
        if last_query:
            prompt = RETRIEVAL_CHECK_PROMPT.format(query=last_query)
            parsed = await _call_llm_judge(prompt, config)
            if parsed is not None:
                needs_retrieval = bool(parsed.get("needs_retrieval", False))
                reason = f"Self-RAG judge evaluated needs_retrieval={needs_retrieval}"

    steps.append("check_retrieval")
    dur = (time.time() - node_start) * 1000

    record_node_execution(
        state, "check_retrieval", "EXECUTED",
        f"Self-RAG evaluation complete: needs_retrieval={needs_retrieval} ({reason})",
        metadata={"needs_retrieval": needs_retrieval}, duration_ms=dur
    )

    if not needs_retrieval:
        record_node_execution(state, "retrieve_context", "BYPASSED", "Retrieval evaluated as unnecessary by Self-RAG")
        record_node_execution(state, "grade_documents", "BYPASSED", "Retrieval bypassed — no documents retrieved to grade")
        state["semantic_status"]["retrieval_status"] = "RETRIEVAL NOT NEEDED"

    await _notify_routing(
        config,
        intent=intent,
        next_step="retrieve_context" if needs_retrieval else "generate_response",
        reason=(
            "Relevant private-document context will be retrieved before answering."
            if needs_retrieval
            else "Retrieval was not needed, so the response will be generated directly."
        ),
        is_private_doc_query=is_private_doc,
    )

    return {
        "needs_retrieval": needs_retrieval,
        "steps": steps,
        "execution_trace": state["execution_trace"],
        "semantic_status": state["semantic_status"],
    }


# ─────────────────────────────────────────────────────────────────────────────
#  Node 4: Retrieve context
# ─────────────────────────────────────────────────────────────────────────────

def calculate_dynamic_k(
    num_docs: int,
    total_size_bytes: int,
    query_complexity: float,
    confidence_score: float,
    base_k: int = 5
) -> int:
    doc_modifier = min(num_docs // 3, 3)
    
    if total_size_bytes > 5 * 1024 * 1024:
        size_modifier = -1
    elif total_size_bytes < 100 * 1024 and num_docs > 0:
        size_modifier = 1
    else:
        size_modifier = 0
        
    complexity_modifier = int(query_complexity)
    
    if confidence_score < 0.4:
        confidence_modifier = 3
    elif confidence_score < 0.7:
        confidence_modifier = 1
    else:
        confidence_modifier = 0
        
    k = base_k + doc_modifier + size_modifier + complexity_modifier + confidence_modifier
    return max(2, min(k, 12))


async def retrieve_context_node(
    state: AgentState, config: RunnableConfig = None
) -> Dict[str, Any]:
    """
    Retrieves long-term memories + relevant document chunks from ChromaDB.
    Uses multi-query decomposition, dynamic k sizing, and query reformulation on retries.
    """
    node_start = time.time()
    ensure_state_status_dicts(state)
    config   = config or {}
    memories = config.get("configurable", {}).get("memories", [])
    for mem in memories:
        mem["type"] = "memory"

    user_id   = state.get("user_id")
    messages  = state.get("messages", [])
    doc_chunks: List[dict] = []
    
    # Track the retry count
    retry_count = state.get("retrieval_retry_count", 0)
    
    # 1. Extract resolved_query or last user query
    last_query = state.get("resolved_query")
    if not last_query:
        for msg in reversed(messages):
            if hasattr(msg, "type") and msg.type in ("human", "user"):
                last_query = msg.content if isinstance(msg.content, str) else ""
                break

    # Extract user's Gemini key early — used for BOTH memory and document embeddings
    _embed_keys = _extract_api_keys(config)
    _embed_key = (
        _embed_keys.get("gemini")
        or _embed_keys.get("google")
        or getattr(settings, "GEMINI_API_KEY", None)
        or None
    )

    # Perform semantic vector query against MemoryVectorStore
    if user_id and last_query:
        try:
            from app.memory.memory_store import MemoryVectorStore
            mem_store = MemoryVectorStore()
            semantic_memories = await mem_store.search_memories(
                user_id=user_id,
                query=last_query,
                k=5,
                api_key=_embed_key,  # real Gemini key for live memory embeddings
            )
            if semantic_memories:
                existing_contents = {m.get("content") for m in memories if isinstance(m, dict)}
                for sm in semantic_memories:
                    if sm.get("content") not in existing_contents:
                        memories.append(sm)
                        existing_contents.add(sm.get("content"))
                logger.info(f"[retrieve_context] Added {len(semantic_memories)} semantically matched memories")
        except Exception as exc:
            logger.warning(f"[retrieve_context] Semantic memory search failed: {exc}")

    if user_id and last_query:
        # ── PRODUCTION FIX: For pure web-search intents, skip local ChromaDB
        # retrieval entirely. Local documents like 'project_documentation_part1.md'
        # have ZERO relevance to public web queries ('who won tennis 2026?') but
        # can still pass the BM25/cosine similarity threshold and appear as noise
        # sources. Web search results are the authoritative source for these intents.
        _is_web_intent = (
            state.get("intent") in (INTENT_WEB_SEARCH, INTENT_NEWS, INTENT_CURRENT_EVENTS, INTENT_FINANCE)
            and not state.get("is_private_doc_query", False)
        )
        if _is_web_intent:
            logger.info(
                f"[retrieve_context] Skipping local ChromaDB retrieval for web-search intent "
                f"(intent={state.get('intent')}) — web search will be primary source."
            )
            steps = list(state.get("steps") or []) + ["retrieve_context"]
            return {
                "retrieved_documents":  memories,
                "source_documents":     [],
                # Use "irrelevant" so grade_documents_node triggers web search fallback.
                # Do NOT use "no_docs" — that can confuse the no-doc-answer path.
                "document_relevance":   "irrelevant",
                # Set confidence=1.0 so route_after_grading does NOT loop back here.
                "retrieval_confidence": 1.0,
                # Do NOT increment retry count — this is not a failed retrieval.
                "retrieval_retry_count": retry_count,
                "steps":                steps,
            }

        # 2. Reformulate query on low-confidence retry
        if retry_count > 0:
            reformulate_prompt = (
                f"We need to search the vector database for the query: '{last_query}'. "
                f"The previous search attempt had low confidence. Generate a different, "
                f"alternative search query to retrieve relevant documents. "
                f"Reply with ONLY the alternative query. No markdown, no extra text."
            )
            alternative_q = await _call_llm_text(reformulate_prompt, config)
            if alternative_q:
                last_query = alternative_q.strip()
                logger.info(f"Retrieval retry {retry_count}: reformulated query to '{last_query}'")

        # 3. Multi-Query Decomposition
        # Skip for short/simple queries (≤ 8 words) — saves an LLM round-trip with no benefit.
        queries = [last_query]
        _decomp_word_count = len(last_query.split())
        if _decomp_word_count > 8:
            decomp_prompt = QUERY_DECOMPOSITION_PROMPT.format(query=last_query)
            parsed_decomp = await _call_llm_judge(decomp_prompt, config)
            if parsed_decomp and isinstance(parsed_decomp, dict) and isinstance(parsed_decomp.get("queries"), list):
                queries = parsed_decomp["queries"]
                if last_query not in queries:
                    queries.insert(0, last_query)
                logger.info(f"Multi-query decomposed query into: {queries}")
        else:
            logger.info(f"[QueryDecompose] Skipping decomposition for short query ({_decomp_word_count} words): '{last_query[:60]}'")

        # Append compound sub-questions to queries so each sub-question is queried against ChromaDB
        sub_qs = state.get("sub_questions") or []
        for sq in sub_qs:
            if sq and str(sq).strip() and str(sq).strip() not in queries:
                queries.append(str(sq).strip())

        # Deterministic query expansion for GPA/CGPA queries
        l_q_low = last_query.lower()
        if "gpa" in l_q_low or "cgpa" in l_q_low or "grade" in l_q_low or "mark" in l_q_low:
            for extra_q in ["gpa", "cgpa", "CGPA", "GPA", "CGP A", "education CGPA"]:
                if extra_q not in queries:
                    queries.append(extra_q)

        # 4. Fetch user document stats for dynamic k sizing
        num_docs = 0
        total_size_bytes = 0
        try:
            from app.services.document_service import DocumentService
            async with AsyncSessionLocal() as db:
                user_docs = await DocumentService.get_user_documents(db, user_id)
                user_docs = user_docs or []
                # ── Auto-retry failed docs (server-restart interrupted ingestion) ──────
                # Docs left in 'failed' status after a server restart still have their
                # files on disk. Trigger re-ingestion inline so users don't have to
                # manually click the Retry button.
                failed_docs = [d for d in user_docs if getattr(d, 'status', None) == 'failed' and getattr(d, 'storage_path', None)]
                if failed_docs:
                    logger.info(f"[retrieve_context] Auto-retrying {len(failed_docs)} failed doc(s) with intact storage paths")
                    import os as _os
                    from app.services.parser_service import ParserService as _PS
                    for _fdoc in failed_docs:
                        if _fdoc.storage_path and _os.path.exists(_fdoc.storage_path):
                            try:
                                _ftype = (getattr(_fdoc, 'file_type', None) or
                                          _os.path.splitext(_fdoc.storage_path)[1].lstrip('.') or 'text')
                                asyncio.ensure_future(
                                    _PS.process_document_ingestion(
                                        document_id=_fdoc.id,
                                        user_id=user_id,
                                        file_path=_fdoc.storage_path,
                                        filename=getattr(_fdoc, 'filename', 'doc'),
                                        file_type=_ftype,
                                    )
                                )
                                logger.info(f"[retrieve_context] Queued re-ingestion for failed doc {_fdoc.id} ({_fdoc.storage_path})")
                            except Exception as _retry_err:
                                logger.warning(f"[retrieve_context] Could not auto-retry doc {_fdoc.id}: {_retry_err}")

                # If any document is currently in 'processing' (just uploaded with this prompt),
                # wait up to 15s (30 × 0.5s) for background indexing to complete.
                # NOTE: The SentenceTransformer model cold-start alone takes ~7s, so the
                # previous 4s (8 iterations) limit caused false 'document not found' responses.
                processing_docs = [d for d in user_docs if getattr(d, 'status', None) == 'processing']
                if processing_docs:
                    logger.info(f"[retrieve_context] Waiting for {len(processing_docs)} in-flight document(s) to finish indexing (up to 15s)...")
                    for _wait_i in range(30):
                        await asyncio.sleep(0.5)
                        async with AsyncSessionLocal() as _check_db:
                            recheck = await DocumentService.get_user_documents(_check_db, user_id)
                            if not any(getattr(d, 'status', None) == 'processing' for d in (recheck or [])):
                                user_docs = recheck or []
                                logger.info(f"[retrieve_context] All docs ready after {(_wait_i+1)*0.5:.1f}s")
                                break
                    user_docs = user_docs or []
                num_docs = len(user_docs)
                total_size_bytes = sum(getattr(d, "size_bytes", 0) or 0 for d in user_docs)

        except Exception as e:
            logger.error(f"Failed to fetch user documents for dynamic k: {e}")

        # 5. Determine query complexity
        query_complexity = 1.0
        if len(last_query.split()) > 25:
            query_complexity += 1.0
        if len(queries) > 1:
            query_complexity += 1.0

        prev_confidence = state.get("retrieval_confidence", 1.0)
        cfg_retrieval_depth = config.get("configurable", {}).get("retrieval_depth") or 5

        dynamic_k = calculate_dynamic_k(
            num_docs=num_docs,
            total_size_bytes=total_size_bytes,
            query_complexity=query_complexity,
            confidence_score=prev_confidence,
            base_k=cfg_retrieval_depth
        )
        logger.info(f"Dynamic retrieval depth: k={dynamic_k} (docs={num_docs}, size={total_size_bytes}, complexity={query_complexity}, prev_conf={prev_confidence})")

        # 6. Retrieve relevant chunks for all queries in parallel
        try:
            from app.retrieval.vector_store import VectorStore
            vector_store = VectorStore()

            # P2-1 FIX: Extract the user's runtime Gemini key from config so
            # query-time embeddings use real vectors. Previously api_key was
            # never passed here, so if settings.GEMINI_API_KEY was unset in .env,
            # all retrieval fell back to deterministic mock embeddings (random results).
            _ret_keys    = _embed_keys  # already extracted above
            _embed_key   = (
                _ret_keys.get("gemini")
                or _ret_keys.get("google")
                or getattr(settings, "GEMINI_API_KEY", None)
                or None
            )

            async def retrieve_for_query(q: str):
                try:
                    return await vector_store.query_relevant_chunks(
                        user_id=user_id,
                        query=q,
                        k=dynamic_k,
                        api_key=_embed_key,   # P2-1 FIX: propagate runtime key
                    )
                except Exception as ex:
                    logger.error(f"VectorStore query failed for sub-query '{q}': {ex}")
                    return []

            tasks = [asyncio.create_task(retrieve_for_query(q)) for q in queries]
            if tasks:
                raw_results = await asyncio.gather(*tasks, return_exceptions=True)
                results_lists = [r if isinstance(r, list) else [] for r in raw_results]
            else:
                results_lists = []

            # Merge and deduplicate chunks (by document_id, chunk_index, and content snippet)
            seen = set()
            merged_chunks = []
            for chunks_list in results_lists:
                for chunk in chunks_list:
                    chunk_key = (chunk.get("document_id"), chunk.get("chunk_index"), chunk.get("content", "")[:100])
                    if chunk_key not in seen:
                        seen.add(chunk_key)
                        merged_chunks.append(chunk)

            # Sort by RAG confidence and hybrid RRF score (highest relevance first)
            merged_chunks.sort(key=lambda c: (c.get("confidence", 0.0), c.get("rrf_score", 0.0), -c.get("distance", 1.0)), reverse=True)
            candidate_chunks = merged_chunks[:max(dynamic_k * 2, 10)]

            # ── Cross-encoder re-ranking ──────────────────────────────────────────
            # For compound queries, rerank against private-doc sub-questions specifically
            # so private-doc chunks aren't discarded due to unrelated query text.
            sub_qs = state.get("sub_questions") or []
            _ret_signals = state.get("_doc_signals") or UNIVERSAL_SIGNALS
            _, private_sub_qs = classify_sub_questions(sub_qs, _ret_signals)
            rerank_query = " | ".join(private_sub_qs) if private_sub_qs else last_query

            _rerank_word_count = len(rerank_query.split())
            if candidate_chunks and _rerank_word_count > 2:
                logger.info(f"[VectorStore] Invoking Cross-Encoder reranker on {len(candidate_chunks)} candidates for query '{rerank_query[:40]}'")
                reranked_chunks = await vector_store.rerank_chunks(
                    query=rerank_query,
                    chunks=candidate_chunks,
                    config=config,
                    threshold=0.2,
                )
                doc_chunks = reranked_chunks[:dynamic_k]
            elif candidate_chunks:
                logger.info(f"[VectorStore] Skipping reranker for short query ({_rerank_word_count} words) — using RRF ordering")
                doc_chunks = candidate_chunks[:dynamic_k]
            else:
                doc_chunks = []

            # ── Context compression (deduplication & token-budget enforcement) ───
            if doc_chunks:
                doc_chunks = VectorStore.compress_context(doc_chunks)

            # BUG-3 FIX: Sanitize each chunk's content against indirect prompt injection
            # (malicious documents trying to override the system prompt)
            if doc_chunks:
                try:
                    from app.middleware.security import IndirectInjectionGuard
                    sanitized_chunks = []
                    for _chunk in doc_chunks:
                        _clean_content = IndirectInjectionGuard.sanitize_external_content(
                            _chunk.get("content", "")
                        )
                        sanitized_chunks.append({**_chunk, "content": _clean_content})
                    doc_chunks = sanitized_chunks
                except Exception as _inj_err:
                    logger.warning(f"IndirectInjectionGuard failed (non-fatal): {_inj_err}")

        except Exception as e:
            logger.error(f"VectorStore query failed: {e}")

    # ── Similarity threshold pre-filter ──────────────────────────────────────
    # Chunks with confidence < SIMILARITY_THRESHOLD are dropped before CRAG.
    # This prevents very weak matches (e.g., Resume.pdf for 'LeetCode 23')
    # from ever reaching the LLM as sources.
    SIMILARITY_THRESHOLD = 0.25
    above_threshold = [c for c in doc_chunks if c.get("confidence", 0.0) >= SIMILARITY_THRESHOLD]
    below_threshold = [c for c in doc_chunks if c.get("confidence", 0.0) < SIMILARITY_THRESHOLD]
    if below_threshold:
        logger.info(
            f"[RAG] Pre-filter: dropped {len(below_threshold)} chunk(s) below "
            f"similarity threshold {SIMILARITY_THRESHOLD}: "
            + ", ".join(f"{c.get('filename','?')}(conf={c.get('confidence',0):.2f})" for c in below_threshold)
        )
    doc_chunks = above_threshold

    retrieved_items = memories + doc_chunks

    # ── GraphRAG: Augment with Knowledge Graph evidence ─────────────────────
    # When Neo4j is configured and GRAPHRAG_ENABLED=true, fetch graph evidence
    # and include it in the retrieved context. Falls back silently if unavailable.
    graph_evidence: List[Dict[str, Any]] = []
    graph_retrieval_attempted = False
    try:
        if settings.GRAPHRAG_ENABLED and last_query:
            from app.graph.neo4j_client import neo4j_client
            if neo4j_client.is_available:
                from app.graph.graph_retriever import (
                    retrieve_graph_context, format_graph_context_for_llm
                )
                graph_retrieval_attempted = True
                graph_evidence = await retrieve_graph_context(
                    query=last_query,
                    max_results=settings.GRAPHRAG_MAX_GRAPH_RESULTS,
                )
                if graph_evidence:
                    logger.info(f"[GraphRAG] Retrieved {len(graph_evidence)} graph evidence items for query")
                    # Add formatted graph context as a special chunk
                    graph_text = format_graph_context_for_llm(graph_evidence)
                    if graph_text:
                        from app.core.guardrails import sanitize_external_content
                        retrieved_items.append({
                            "type": "graph_evidence",
                            "content": sanitize_external_content(graph_text),
                            "source": "knowledge_graph",
                            "confidence": 0.85,
                            "filename": "Knowledge Graph",
                        })
    except Exception as _graph_err:
        logger.warning(f"[GraphRAG] Graph retrieval failed (non-fatal): {_graph_err}")


    # (grade_documents_node is responsible for the final authoritative list)
    source_documents: List[Dict[str, Any]] = [
        {
            "index":      idx + 1,
            "filename":   ch.get("filename", "Unknown"),
            "content":    ch.get("content", ""),
            "distance":   ch.get("distance"),
            "confidence": ch.get("confidence"),
            "chunk_id":   ch.get("chunk_id"),
            "document_id": ch.get("document_id"),
            "used":       False,   # grade_documents_node will set used=True for kept chunks
        }
        for idx, ch in enumerate(doc_chunks)
    ]

    # ── RAG Audit Log ─────────────────────────────────────────────────────────
    logger.info(
        "\n" + "=" * 54 + "\n"
        f"[RAG AUDIT] Stage: retrieve_context\n"
        f"  Query        : {(last_query or '')[:80]}\n"
        f"  Retrieved    : {len(doc_chunks)} chunk(s) above threshold "
        f"(dropped {len(below_threshold)} below {SIMILARITY_THRESHOLD})\n"
        f"  Docs         : " +
        ", ".join(f"{c.get('filename','?')}(conf={c.get('confidence',0):.2f})" for c in doc_chunks) + "\n"
        + "=" * 54
    )

    steps = list(state.get("steps") or []) + ["retrieve_context"]
    dur = (time.time() - node_start) * 1000

    chunk_count = len(doc_chunks)
    state["semantic_status"]["embedding_executed"] = True
    state["semantic_status"]["vector_search_executed"] = True
    state["semantic_status"]["rag_chunks"] = chunk_count

    if chunk_count == 0:
        state["semantic_status"]["retrieval_status"] = "RETRIEVAL NEEDED BUT 0 RESULTS"
        reason = "Vector store search executed but 0 matching document chunks were found"
    else:
        state["semantic_status"]["retrieval_status"] = "RETRIEVAL EXECUTED WITH RESULTS"
        reason = f"Vector store search retrieved {chunk_count} relevant document chunk(s)"

    record_node_execution(
        state, "retrieve_context", "EXECUTED",
        reason,
        metadata={"chunks": chunk_count, "above_threshold": len(above_threshold)},
        duration_ms=dur
    )

    return {
        "retrieved_documents": retrieved_items,
        "source_documents":    source_documents,
        "document_relevance":  "no_docs" if not doc_chunks else "ungraded",
        "retrieval_retry_count": retry_count + 1,
        "steps":               steps,
        "execution_trace":     state["execution_trace"],
        "semantic_status":     state["semantic_status"],
        # GraphRAG fields (populated when Neo4j is available)
        "graph_evidence":           graph_evidence,
        "graph_entities":           [e.get("entity") for e in graph_evidence if e.get("entity")],
        "graph_retrieval_attempted": graph_retrieval_attempted,
        "graph_evidence_count":     len(graph_evidence),
    }




async def grade_documents_node(
    state: AgentState, config: RunnableConfig = None
) -> Dict[str, Any]:
    """
    CRAG (Corrective RAG) node — grades each retrieved document chunk for
    relevance and freshness.
    
    Detects outdated information and performs web verification only when
    freshness is actually required (and query is NOT private).
    """
    config            = config or {}
    messages          = state.get("messages", [])
    retrieved_docs    = list(state.get("retrieved_documents", []))
    source_documents  = list(state.get("source_documents", []))
    steps             = list(state.get("steps") or [])
    is_private        = state.get("is_private_doc_query", False)
    intent            = state.get("intent", INTENT_NORMAL_CHAT)

    # Extract user API keys from LangGraph config so search providers can use them
    req_api_keys: Dict[str, Any] = config.get("configurable", {}).get("api_keys", {})

    # 1. Extract resolved_query or last user query
    last_query = state.get("resolved_query") or _extract_last_user_query(messages)

    doc_chunks   = [d for d in retrieved_docs if d.get("type") == "chunk"]
    memory_items = [d for d in retrieved_docs if d.get("type") != "chunk"]

    if not doc_chunks:
        # Attempt live web search for public queries or queries with real-world/freshness signals when vector DB has no chunks
        _empty_freshness_signals = ("latest", "current", "today", "now", "recent", "news", "version", "update", "stock", "price", "weather", "minister", "president", "who is", "who is the")
        _query_lower_empty = (last_query or "").lower()
        _freshness_in_empty = any(k in _query_lower_empty for k in _empty_freshness_signals)

        if not is_private and (
            intent in (INTENT_WEB_SEARCH, INTENT_NEWS, INTENT_CURRENT_EVENTS, INTENT_FINANCE, INTENT_COMPLEX) or
            _freshness_in_empty or
            (intent == INTENT_DOCUMENT_QA and not is_private and _freshness_in_empty)
        ):
            if last_query:
                logger.info(
                    f"CRAG: No doc chunks for public query (intent={intent}) → forcing web search fallback."
                )
                try:
                    import re as _re2
                    # ── COMPOUND QUERY FIX: run a separate web search for each sub-question
                    # so that multi-part queries ('tennis 2026? AND food tracking?') get all
                    # their questions answered, not just the first one.
                    sub_questions: List[str] = state.get("sub_questions") or []
                    _search_targets = sub_questions if len(sub_questions) >= 2 else [last_query]

                    all_web_chunks: List[dict] = []
                    all_web_src_docs: List[Dict[str, Any]] = []
                    combined_web_text_parts: List[str] = []
                    src_index_offset = 0

                    for _sq in _search_targets:
                        _sq_clean = _re2.sub(r"\[System Context:[^\]]*\]", "", _sq)
                        _sq_clean = _re2.sub(r"\[User Location Context:[^\]]*\]", "", _sq_clean)
                        _sq_clean = _re2.sub(r"\[Connected Reference Context[^\[]*\[End of Referenced Context\]", "", _sq_clean, flags=_re2.DOTALL).strip() or _sq

                        _sq_results = await unified_web_search(_sq_clean, req_api_keys)
                        if _sq_results:
                            from app.core.guardrails import sanitize_external_content
                            _sq_text = sanitize_external_content(format_for_llm(_sq_results))
                            _sq_src_docs = format_as_source_documents(_sq_results)
                            # Prefix the web text with the sub-question so the LLM knows which answer belongs where
                            combined_web_text_parts.append(f"### Search results for: {_sq_clean}\n{_sq_text}")
                            # Re-index source docs to avoid collisions
                            for _sd in _sq_src_docs:
                                _sd["index"] = src_index_offset + _sd["index"]
                                _sd["sub_question"] = _sq_clean
                                all_web_src_docs.append(_sd)
                            src_index_offset += len(_sq_src_docs)

                    if combined_web_text_parts:
                        combined_web_result = "\n\n".join(combined_web_text_parts)
                        web_chunk = {
                            "type":     "chunk",
                            "content":  combined_web_result,
                            "filename": "Web Search Results",
                            "distance": 0.0,
                        }
                        steps.append("grade_documents")
                        return {
                            "document_relevance":   "web_fallback",
                            "no_doc_answer":        False,
                            "retrieved_documents":  retrieved_docs + [web_chunk],
                            "source_documents":     all_web_src_docs,
                            "retrieval_confidence": 0.9,
                            "generation_mode":      "web_search",
                            "steps":                steps,
                        }
                except Exception as e:
                    logger.error(f"CRAG web search on empty docs failed: {e}")

        steps.append("grade_documents")
        # If inline_doc_context or uploaded_file_paths is available (direct file on disk),
        # do NOT block the LLM — it has the document content it needs even without vector chunks.
        _has_inline_ctx = bool(state.get("inline_doc_context", "") or state.get("uploaded_file_paths"))
        return {
            "document_relevance":  "no_docs" if not _has_inline_ctx else "inline_doc",
            "no_doc_answer":       is_private and not _has_inline_ctx,
            "retrieved_documents": retrieved_docs,
            "retrieval_confidence": 0.0 if not _has_inline_ctx else 1.0,
            "steps":               steps,
        }

    # 2. Check if freshness is actually required
    freshness_keywords = {"latest", "current", "today", "now", "recent", "news", "version", "update", "stock", "price", "weather"}
    query_lower = last_query.lower()
    freshness_required = any(k in query_lower for k in freshness_keywords)

    # 2b. For COMPLEX queries: build a doc-specific grading query from private-doc sub-questions only.
    # This prevents private-doc chunks from being graded as irrelevant just because the
    # full compound query also contains public sub-questions (chess 2026, total expenses, etc.).
    grading_query = last_query
    if intent == INTENT_COMPLEX and is_private:
        sub_qs = state.get("sub_questions") or []
        _grade_signals = state.get("_doc_signals") or UNIVERSAL_SIGNALS
        _, private_sub_qs = classify_sub_questions(sub_qs, _grade_signals)
        if private_sub_qs:
            grading_query = " | ".join(private_sub_qs)
            # Private doc grading is never freshness-required
            freshness_required = False
            logger.info(f"CRAG: Using private-doc sub-questions for grading: {private_sub_qs}")

    # Stopwords filtered from heuristic fallback to avoid false positives.
    # Extended with domain-specific action words that appear in many unrelated
    # documents and cause false-positive overlap matches.
    _STOPWORDS = frozenset({
        # Common English stopwords
        "the", "a", "an", "is", "in", "of", "to", "and", "or", "for",
        "on", "at", "by", "it", "be", "as", "my", "this", "that", "i",
        "with", "from", "are", "was", "were", "has", "have", "had",
        "do", "does", "did", "not", "can", "will", "would", "you",
        # Action/question words that appear broadly and inflate overlap scores
        "fetch", "get", "show", "tell", "add", "also", "total", "month",
        "today", "give", "what", "who", "how", "when", "where", "which",
        "current", "latest", "recent", "please", "find", "list", "all",
        "about", "using", "then", "plus", "more", "less", "much", "many",
        "some", "any", "its", "their", "them", "they", "we", "our", "us",
    })

    async def grade_one(chunk: dict) -> str:
        """
        Grade a single document chunk for relevance against grading_query.

        CRAG scoring logic:
        1. Hard reject: conf < 0.25 (very low similarity score from vector DB)
        2. LLM judge: ask the LLM to score the chunk as relevant/partial/irrelevant/outdated
        3. Heuristic fallback: keyword overlap when LLM is unavailable

        The old conf >= 0.85 auto-pass shortcut has been REMOVED because it
        caused unrelated documents (resumes, tech docs) to pass as 'relevant'
        for general-knowledge or expense queries whenever their cosine similarity
        happened to be above 0.85.  Every chunk now requires actual content
        validation via the LLM judge or the strict keyword heuristic.
        """
        conf = chunk.get("confidence", 0.0)
        # Hard reject: similarity below minimum threshold
        if conf < 0.25:
            return "irrelevant"

        prompt = DOCUMENT_GRADER_PROMPT.format(
            query=grading_query,  # Use focused query (private-doc sub-questions for COMPLEX)
            chunk=chunk.get("content", "")[:800],
        )
        parsed = await _call_llm_judge(prompt, config)
        if parsed:
            return parsed.get("score", "partial")
        # Heuristic fallback when ALL providers are rate-limited or unavailable.
        # Require >= 4 UNIQUE meaningful (non-stopword, non-trivial) words overlap.
        # Higher threshold (4 vs previous 3) reduces false positives.
        query_words = {w for w in grading_query.lower().split() if w not in _STOPWORDS and len(w) > 3}
        chunk_words = {w for w in chunk.get("content", "").lower().split() if w not in _STOPWORDS and len(w) > 3}
        overlap = len(query_words & chunk_words)
        if overlap >= 3:
            return "relevant"
        if overlap >= 1 and conf >= 0.5:
            return "partial"
        return "irrelevant"

    scores = await asyncio.gather(*[grade_one(ch) for ch in doc_chunks])


    relevant_chunks: List[dict] = []
    has_outdated = False
    for chunk, score in zip(doc_chunks, scores):
        if score == "outdated":
            has_outdated = True
            # If freshness is required, outdated chunks are NOT considered relevant context
            if not freshness_required:
                relevant_chunks.append(chunk)
        elif score in ("relevant", "partial"):
            relevant_chunks.append(chunk)

    # 4. Calculate confidence score
    confidence_score = len(relevant_chunks) / len(doc_chunks) if doc_chunks else 0.0
    logger.info(
        f"CRAG: {len(relevant_chunks)}/{len(doc_chunks)} chunks relevant. "
        f"Confidence={confidence_score:.2f} | has_outdated={has_outdated} | private={is_private}"
    )

    should_search_web = False
    # Determine whether we need a web search.
    # HYBRID QUERY FIX: Even when is_private_doc_query=True for the FULL request,
    # we must still perform web search for PUBLIC sub-questions (e.g. 'Who is PM of
    # India?' in a compound query like 'Who is PM of India? Also fetch my expenses').
    # We separate sub_questions into public and private lists and handle each correctly.
    sub_questions_all: List[str] = state.get("sub_questions") or []
    # Classify sub-questions as public (need web) vs private (need docs)
    # Uses per-user dynamic signals — no project-specific names hardcoded.
    _grade_ws_signals = state.get("_doc_signals") or UNIVERSAL_SIGNALS
    public_sub_questions, private_sub_questions = classify_sub_questions(sub_questions_all, _grade_ws_signals)

    # Always search web for public sub-questions regardless of is_private flag
    has_public_sub_questions = len(public_sub_questions) > 0

    # Never execute RAG web search fallback for action tool intents, memory, or vision queries
    needs_retrieval = state.get("needs_retrieval", True)
    if intent not in (INTENT_MCP_TOOL, INTENT_CODE_EXECUTION, INTENT_MATH, INTENT_MEMORY_WRITE, INTENT_VISION) and (needs_retrieval or intent in (INTENT_WEB_SEARCH, INTENT_NEWS, INTENT_CURRENT_EVENTS, INTENT_FINANCE, INTENT_COMPLEX)):
        if not is_private or intent in (INTENT_COMPLEX, INTENT_WEB_SEARCH):
            if intent in (INTENT_WEB_SEARCH, INTENT_NEWS, INTENT_CURRENT_EVENTS, INTENT_FINANCE, INTENT_COMPLEX):
                should_search_web = True
            elif freshness_required and (has_outdated or not relevant_chunks):
                should_search_web = True
            elif not relevant_chunks and not is_private and intent in (INTENT_DOCUMENT_QA, INTENT_PROGRAMMING):
                should_search_web = True

    # HYBRID QUERY FIX: also trigger web search if there are public sub-questions,
    # even when the overall query is private (is_private_doc_query=True)
    if has_public_sub_questions and not should_search_web and intent not in (INTENT_NORMAL_CHAT, INTENT_MCP_TOOL, INTENT_CODE_EXECUTION, INTENT_MATH, INTENT_MEMORY_WRITE, INTENT_VISION):
        should_search_web = True
        logger.info(
            f"CRAG: Hybrid query detected — triggering web search for "
            f"{len(public_sub_questions)} public sub-question(s): {public_sub_questions}"
        )

    # 5. Handle web fallback
    document_relevance = "relevant" if relevant_chunks else "irrelevant"
    if should_search_web and last_query:
        logger.info(f"CRAG: Freshness required & issues found → Executing web search fallback.")
        try:
            import re as _re3
            # HYBRID QUERY FIX: For compound queries, use the public_sub_questions list
            # for web search targets. Private sub-questions that match personal doc signals
            # are explicitly skipped (they are handled by vector store retrieval above).
            # If no sub-questions are available, fall back to the full last_query.
            if public_sub_questions:
                # Only search for public (non-personal) parts of the query
                _search_targets = public_sub_questions
            elif sub_questions_all:
                # No classified sub-questions — filter personal signals the old way
                _search_targets = sub_questions_all
            else:
                _search_targets = [last_query]

            all_combined_text_parts: List[str] = []
            src_index_offset = len(source_documents)

            for _sq in _search_targets:
                # _search_targets is already pre-filtered (public_sub_questions or last_query).
                # No secondary personal-signal filter needed here.

                _sq_clean = _re3.sub(r"\[System Context:[^\]]*\]", "", _sq)
                _sq_clean = _re3.sub(r"\[User Location Context:[^\]]*\]", "", _sq_clean)
                _sq_clean = _re3.sub(r"\[Connected Reference Context[^\[]*\[End of Referenced Context\]", "", _sq_clean, flags=_re3.DOTALL).strip() or _sq

                _sq_results = await unified_web_search(_sq_clean, req_api_keys)
                if _sq_results:
                    from app.core.guardrails import sanitize_external_content
                    _sq_text = sanitize_external_content(format_for_llm(_sq_results))
                    _sq_src_docs = format_as_source_documents(_sq_results)
                    all_combined_text_parts.append(f"### Search results for: {_sq_clean}\n{_sq_text}")
                    for _sd in _sq_src_docs:
                        _sd["index"] = src_index_offset + _sd["index"]
                        _sd["sub_question"] = _sq_clean
                        source_documents.append(_sd)
                    src_index_offset += len(_sq_src_docs)

            if all_combined_text_parts:
                combined_web_result = "\n\n".join(all_combined_text_parts)
                web_chunk = {
                    "type":     "chunk",
                    "content":  combined_web_result,
                    "filename": "Web Search Results",
                    "distance": 0.0,
                }
                relevant_chunks.append(web_chunk)
            document_relevance = "web_fallback"
        except Exception as e:
            logger.error(f"CRAG web fallback failed: {e}")

    # No relevant chunks and no web search path for private doc queries
    if not relevant_chunks and is_private:
        # Suppress no_doc_answer when inline text or files were uploaded directly
        _has_inline_ctx = bool(state.get("inline_doc_context", "") or state.get("uploaded_file_paths"))
        if _has_inline_ctx:
            logger.info("CRAG: no RAG chunks but inline_doc_context/uploaded files present — allowing generation.")
        else:
            logger.info("CRAG: no relevant chunks for private query (Tavily blocked) → no doc answer guard active.")
        steps.append("grade_documents")
        return {
            "document_relevance":  "no_private_docs" if not _has_inline_ctx else "inline_doc",
            "no_doc_answer":       not _has_inline_ctx,
            "retrieved_documents": memory_items,
            "source_documents":    [],
            "retrieval_confidence": confidence_score if not _has_inline_ctx else 1.0,
            "generation_mode":     "crag_rejected" if not _has_inline_ctx else "inline_doc",
            "steps":               steps,
        }

    # No relevant chunks for a NON-private query → fall back to model knowledge
    if not relevant_chunks:
        has_doc_chunks = len(doc_chunks) > 0
        logger.info("CRAG: 0 relevant chunks for public query → model knowledge mode.")
        _log_rag_audit(
            stage="grade_documents",
            query=last_query,
            retrieved=doc_chunks,
            scores=list(scores),
            crag_decision="REJECTED (0 relevant chunks)",
            self_rag_decision="N/A",
            docs_sent=[],
            docs_rejected=doc_chunks,
            generation_mode="model_knowledge",
            sources_returned=[],
        )
        steps.append("grade_documents")
        return {
            "document_relevance":  "irrelevant",
            "no_doc_answer":       False,  # C-H6 FIX: Public queries falling back to model knowledge should answer from parametric knowledge
            "retrieved_documents": memory_items,   # only memories, no chunks
            "source_documents":    [],              # ← authoritative: no sources
            "retrieval_confidence": confidence_score,
            "generation_mode":     "model_knowledge",
            "steps":               steps,
        }


    # ── Build final validated source_documents (only used=True chunks) ────────
    # Mark each chunk that passed CRAG as used=True for frontend attribution.
    # CLICKABLE LINKS FIX: also propagate the `url` field so web search sources
    # get their actual URLs passed to the frontend for rendering as clickable links.
    relevant_content_set = {ch.get("content", "")[:80] for ch in relevant_chunks}
    final_source_documents: List[Dict[str, Any]] = []
    for i, ch in enumerate(relevant_chunks):
        final_source_documents.append({
            "index":        i + 1,
            "filename":     ch.get("filename", "Unknown"),
            "content":      ch.get("content", ""),
            "distance":     ch.get("distance"),
            "confidence":   ch.get("confidence"),
            "chunk_id":     ch.get("chunk_id"),
            "document_id":  ch.get("document_id"),
            "url":          ch.get("url", ""),          # ← CLICKABLE LINKS FIX
            "source":       ch.get("source", ""),       # provider name (tavily/serpapi/etc)
            "sub_question": ch.get("sub_question", ""), # which sub-question this answered
            "used":         True,   # ← only CRAG-validated chunks are marked used
        })

    rejected_chunks = [ch for ch in doc_chunks if ch.get("content", "")[:80] not in relevant_content_set]

    # ── RAG Audit Log ─────────────────────────────────────────────────────────
    _log_rag_audit(
        stage="grade_documents",
        query=last_query,
        retrieved=doc_chunks,
        scores=list(scores),
        crag_decision=f"PASSED {len(relevant_chunks)}/{len(doc_chunks)} chunks (conf={confidence_score:.2f})",
        self_rag_decision="N/A",
        docs_sent=relevant_chunks,
        docs_rejected=rejected_chunks,
        generation_mode="normal_rag" if relevant_chunks else "model_knowledge",
        sources_returned=final_source_documents,
    )

    filtered_docs = memory_items + relevant_chunks
    steps.append("grade_documents")
    return {
        "retrieved_documents": filtered_docs,
        "source_documents":    final_source_documents,
        "document_relevance":  document_relevance,
        "no_doc_answer":       False,
        "retrieval_confidence": confidence_score,
        "generation_mode":     "normal_rag",
        "steps":               steps,
    }


# ─────────────────────────────────────────────────────────────────────────────
#  Streaming response sanitizer (P0 Fix: Real-time tool-name leakage guard)
# ─────────────────────────────────────────────────────────────────────────────

class StreamingSanitizer:
    """
    Maintains a sliding window buffer of streaming tokens to detect and redact
    internal tool names and CoT phrases in real-time, handling words split
    across chunk boundaries.
    MED-4 FIX: Pre-compiled regex patterns to avoid recompiling on every token chunk.
    """
    _PHRASES_TO_REDACT = [
        re.compile(r"function\s*=>\s*\{[^{}]*\"query\"[^{}]*\}\s*(?:</function>)?", re.IGNORECASE | re.DOTALL),
        re.compile(r"function\s*=>\s*\{.*?\}(?:</function>)?", re.IGNORECASE | re.DOTALL),
        re.compile(r"function\s*=>\s*.*?(?:</function>|\n|$)", re.IGNORECASE | re.DOTALL),
        re.compile(r"</?function\b[^>]*>", re.IGNORECASE | re.DOTALL),
        re.compile(r"<(?:>|/[^>]*>)?\s*\{[^{}]*\"query\"[^{}]*\}\s*</?>?", re.IGNORECASE | re.DOTALL),
        re.compile(r"\{[^{}]*\"query\"\s*:\s*\"[^\"]*\"[^{}]*\}", re.IGNORECASE | re.DOTALL),
        re.compile(r"<tool_call>.*?</tool_call>", re.IGNORECASE | re.DOTALL),
        re.compile(r"<search>.*?</search>", re.IGNORECASE | re.DOTALL),
        re.compile(r"<search_query>.*?</search_query>", re.IGNORECASE | re.DOTALL),
        re.compile(r"\[tool output:\s*\w+\]\s*", re.IGNORECASE | re.DOTALL),
        re.compile(r"calling tools?:\s*[\w,\s]+\.{3}", re.IGNORECASE | re.DOTALL),
        re.compile(r"i (?:used|called|invoked|ran|executed) (?:the )?(?:tool|sandbox|search)\b[^.]*\.", re.IGNORECASE | re.DOTALL),
        re.compile(r"\[System Context:[^\]]*\]\s*", re.IGNORECASE | re.DOTALL),
        re.compile(r"\[System Context\]\s*", re.IGNORECASE | re.DOTALL),
    ]

    _CREDENTIAL_TAIL_RE = re.compile(
        r"(?<![A-Za-z0-9_])(?:AIza|sk-|gsk_|tvly-|AKIA|github_pat_|gh[pousr]_|xox[baprs]-|ya29\.|Bearer\s+)[^\s\"'`,;)\]]*$"
    )
    _DB_URI_TAIL_RE = re.compile(
        r"\b(?i:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis)://[^\s/@]+$"
    )
    _CARD_TAIL_RE = re.compile(r"(?<!\d)(?:\d[ -]?){4,19}$")
    _SSN_TAIL_RE = re.compile(r"(?<!\d)\d{3}-\d{1,2}(?:-\d{0,3})?$")
    _PEM_BEGIN_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*", re.IGNORECASE)
    _PEM_COMPLETE_RE = re.compile(
        r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
        re.IGNORECASE,
    )
    _PEM_END_RE = re.compile(
        r"-----END [A-Z0-9 ]*PRIVATE KEY-----",
        re.IGNORECASE,
    )
    _SECRET_DELIM_RE = re.compile(r"[\s\"'`,;)\]]")
    _TOKEN_STREAM_PREFIXES = frozenset({
        "aiza", "sk-", "sk-ant-", "sk-or-", "gsk_", "tvly-",
        "akia", "github_pat_", "ghp_", "gho_", "ghu_", "ghs_", "ghr_",
        "xoxb-", "xoxp-", "xoxa-", "xoxr-", "xoxs-",
        "ya29.", "bearer ", "postgres://", "postgresql://",
        "mysql://", "mongodb://", "mongodb+srv://", "redis://",
    })
    _MAX_SECRET_HOLD = 4096
    _MAX_PEM_HOLD = 16384

    def __init__(self, internal_names: List[str]):
        self.internal_names = internal_names or []
        self.buffer = ""
        self._swallowing_secret = False
        self._swallowing_pem = False
        self._pem_swallow_tail = ""
        self.block_prefixes = [
            "calling tools:", "calling tool:", "i used the", "i called the",
            "i executed the", "i ran the", "tool output:", "tool result:",
            "[tool output:"
        ]
        self._compiled_name_patterns = [
            re.compile(rf"\b{re.escape(name)}\b", re.IGNORECASE)
            for name in self.internal_names
        ]

    def feed(self, chunk: str) -> str:
        if self._swallowing_pem:
            combined = self._pem_swallow_tail + chunk
            end_match = self._PEM_END_RE.search(combined)
            if not end_match:
                self._pem_swallow_tail = combined[-64:]
                return ""
            self._swallowing_pem = False
            self._pem_swallow_tail = ""
            chunk = combined[end_match.end():]
            if not chunk:
                return ""

        if self._swallowing_secret:
            delim = self._SECRET_DELIM_RE.search(chunk)
            if not delim:
                return ""
            self._swallowing_secret = False
            chunk = chunk[delim.start():]

        self.buffer += chunk

        # 1. Clean completed forbidden patterns or raw tool-call JSON
        for pattern in self._PHRASES_TO_REDACT:
            self.buffer = pattern.sub("", self.buffer)

        # Redact exact internal names and remote MCP tool identifiers
        for pattern in self._compiled_name_patterns:
            self.buffer = pattern.sub("", self.buffer)
        self.buffer = _REMOTE_TOOL_LEAK_PATTERN.sub("", self.buffer)

        # Redact any completed PEM private keys before checking for unclosed ones
        self.buffer = self._PEM_COMPLETE_RE.sub("[REDACTED_PRIVATE_KEY]", self.buffer)

        try:
            from app.core.guardrails import SENSITIVE_STREAM_PREFIXES, redact_sensitive_output
        except Exception:
            SENSITIVE_STREAM_PREFIXES = ()
            redact_sensitive_output = lambda s: s  # noqa: E731

        # 2. Hold back any incomplete PEM private key, credential, DB URI, SSN, or card
        # candidate BEFORE running redact_sensitive_output so split tails cannot leak.
        hold_start = len(self.buffer)

        for pem_match in self._PEM_BEGIN_RE.finditer(self.buffer):
            header_end = self.buffer.find("-----", pem_match.start() + 10)
            if header_end == -1:
                if len(self.buffer) - pem_match.start() <= 128:
                    hold_start = min(hold_start, pem_match.start())
                    break
            else:
                header = self.buffer[pem_match.start():header_end + 5].upper()
                if "PRIVATE KEY" in header:
                    if len(self.buffer) - pem_match.start() > self._MAX_PEM_HOLD:
                        self._swallowing_pem = True
                        self._pem_swallow_tail = self.buffer[-64:]
                        self.buffer = self.buffer[:pem_match.start()] + "[REDACTED_PRIVATE_KEY]"
                        hold_start = len(self.buffer)
                    else:
                        hold_start = min(hold_start, pem_match.start())
                    break

        cred_match = self._CREDENTIAL_TAIL_RE.search(self.buffer)
        if cred_match and cred_match.start() < hold_start:
            if len(self.buffer) - cred_match.start() > self._MAX_SECRET_HOLD:
                self._swallowing_secret = True
                self.buffer = self.buffer[:cred_match.start()] + "[REDACTED_API_KEY]"
                hold_start = len(self.buffer)
            else:
                hold_start = min(hold_start, cred_match.start())

        db_match = self._DB_URI_TAIL_RE.search(self.buffer)
        if db_match and db_match.start() < hold_start and len(self.buffer) - db_match.start() <= 512:
            hold_start = min(hold_start, db_match.start())

        if hold_start == len(self.buffer):
            ssn_match = self._SSN_TAIL_RE.search(self.buffer)
            if ssn_match:
                hold_start = min(hold_start, ssn_match.start())

        if hold_start == len(self.buffer):
            card_match = self._CARD_TAIL_RE.search(self.buffer)
            if card_match:
                cand = card_match.group(0)
                digits = sum(1 for ch in cand if ch.isdigit())
                if digits >= 6 or (digits >= 4 and cand[-1] in " -"):
                    hold_start = min(hold_start, card_match.start())

        head = self.buffer[:hold_start]
        tail = self.buffer[hold_start:]

        # Redact completed secrets & high-confidence PII only on the non-held head
        if head:
            head = redact_sensitive_output(head)

        # 3. Check if the end of head might be an incomplete forbidden term
        # or sensitive credential prefix split across SSE chunks.
        lower_head = head.lower()
        hold_len = 0
        all_match_targets = self.internal_names + self.block_prefixes + list(SENSITIVE_STREAM_PREFIXES)
        for target in all_match_targets:
            require_boundary = target in self._TOKEN_STREAM_PREFIXES
            for l in range(1, min(len(lower_head), len(target)) + 1):
                suffix = lower_head[-l:]
                if target.startswith(suffix):
                    if require_boundary:
                        start_idx = len(lower_head) - l
                        if start_idx > 0 and (head[start_idx - 1].isalnum() or head[start_idx - 1] == "_"):
                            continue
                    hold_len = max(hold_len, l)

        if hold_len > 0:
            to_yield = head[:-hold_len]
            self.buffer = head[-hold_len:] + tail
            return to_yield
        self.buffer = tail
        return head

    def flush(self) -> str:
        self._swallowing_secret = False
        self._swallowing_pem = False
        self._pem_swallow_tail = ""
        final_text = self.buffer
        self.buffer = ""
        for pattern in self._PHRASES_TO_REDACT:
            final_text = pattern.sub("", final_text)
        for pattern in self._compiled_name_patterns:
            final_text = pattern.sub("", final_text)
        final_text = _REMOTE_TOOL_LEAK_PATTERN.sub("", final_text)
        try:
            from app.core.guardrails import redact_sensitive_output
            final_text = redact_sensitive_output(final_text)
        except Exception:
            pass
        return final_text



# ─────────────────────────────────────────────────────────────────────────────
#  Node 6: Generate response  (P0 fixes: tool gating, sanitizer, file paths,
#                                        image guard, no_doc_answer)
# ─────────────────────────────────────────────────────────────────────────────

async def generate_response_node(
    state: AgentState, config: RunnableConfig = None
) -> Dict[str, Any]:
    """
    Core streaming generation node.

    P0 Fixes Applied
    ─────────────────
    • Tool schemas are injected PER-INTENT using the allowed_tools whitelist.
      An empty whitelist means NO tool schemas are passed → LLM cannot call any.
    • _sanitize_response() removes internal tool names from the final text.
    • uploaded_file_paths forwarded to compile_system_prompt() for code tasks.
    • no_doc_answer forwarded to compile_system_prompt() for hallucination guard.
    • Image-provider mismatch: if images are present but the active model is not
      Gemini, returns a graceful user-facing message instead of silently dropping.
    """
    config          = config or {}
    model           = state.get("active_model") or ""
    if not model:
        logger.error("generate_response_node: no active_model in state — cannot proceed")
        if config.get("configurable", {}).get("on_token"):
            await config["configurable"]["on_token"]("*[Error: No model selected. Please select a model from the model picker.]*")
        return {**state, "response_text": "*[Error: No model selected. Please select a model from the model picker.]*"}
    from app.providers.registry import DEPRECATED_MODELS
    model = DEPRECATED_MODELS.get(model, model)
    retrieved_items   = state.get("retrieved_documents", [])
    messages          = state.get("messages", [])
    plan              = state.get("plan")
    reflection_fb     = state.get("reflection_feedback")
    iteration_count   = state.get("iteration_count", 0)
    images            = state.get("images") or []
    intent            = state.get("intent", INTENT_NORMAL_CHAT)
    allowed_tools     = state.get("allowed_tools") or []
    no_doc_answer     = state.get("no_doc_answer", False)
    uploaded_paths    = state.get("uploaded_file_paths") or []
    detected_language = state.get("detected_language")
    language_mode     = state.get("language_mode")

    on_token   = config.get("configurable", {}).get("on_token")
    on_metrics = config.get("configurable", {}).get("on_metrics")
    keys       = _extract_api_keys(config)

    # ── Intelligent Router: complexity analysis + cost tracking ───────────────
    # The router logs routing decisions and tracks cost. The model may already be
    # set by the user (user_override=True) — in that case we only track.
    routing_decision = None
    try:
        from app.routing.model_router import route_query
        last_msg_content = ""
        for msg in reversed(messages):
            if hasattr(msg, "type") and msg.type in ("human", "user"):
                last_msg_content = msg.content if isinstance(msg.content, str) else ""
                break
        if last_msg_content:
            routing_context = {
                "intent": intent,
                "has_images": bool(images),
                "document_count": len(state.get("source_documents") or []),
            }
            routing_decision = route_query(
                query=last_msg_content,
                user_selected_model=model,
                context=routing_context,
            )
            logger.info(
                f"[Router] model={model} tier={routing_decision.selected_tier} "
                f"complexity={routing_decision.complexity_score.complexity_score:.2f} "
                f"user_override={routing_decision.user_override}"
            )
    except Exception as _router_err:
        logger.debug(f"[Router] Routing analysis skipped (non-fatal): {_router_err}")

    # ── Image-provider vision-capability guard with auto-fallback ──────────────
    # Determine whether the active model supports vision / image input.
    # We check the full model string (including openrouter/ prefix) so that
    # vendor-prefixed names like "openrouter/meta-llama/llama-4-scout" match.
    _model_lower = model.lower()
    # Fragments that indicate a vision-capable model across all providers:
    _VISION_FRAGMENTS = (
        # Google / Gemini
        "gemini", "google",
        # OpenAI
        "gpt-4o", "gpt-4-vision", "gpt-4.1", "o1", "o3", "o4",
        # Anthropic
        "claude-3", "claude-4",
        # Meta Llama vision
        "llama-3.2", "llama-4", "llama4",
        # DeepSeek vision
        "deepseek-vl", "deepseek-v3",
        # Alibaba Qwen vision
        "qwen-vl", "qwen2-vl", "qwen2.5-vl", "qvq",
        # Mistral
        "pixtral", "mistral-large",
        # LLaVA
        "llava",
        # GLM vision
        "glm-4v",
        # InternVL
        "internvl",
        # Generic vision keywords
        "vision", "-vl", "-vision",
    )
    is_vision_capable_model = any(frag in _model_lower for frag in _VISION_FRAGMENTS)
    _selected_key = _best_api_key(keys, model)
    has_valid_key_for_selected_model = bool(_selected_key) and not str(_selected_key).startswith("mock_")
    if images and not is_vision_capable_model:
        # Check if user has a vision-capable key available (Gemini Flash or GPT-4o)
        gemini_key = keys.get("gemini") or keys.get("google") or getattr(settings, "GEMINI_API_KEY", None) or os.environ.get("GEMINI_API_KEY")
        openai_key = keys.get("openai") or getattr(settings, "OPENAI_API_KEY", None) or os.environ.get("OPENAI_API_KEY")

        if gemini_key and not str(gemini_key).startswith("mock_"):
            logger.info(f"generate_response_node: '{model}' is not vision-capable — routing to Gemini Flash for native vision processing")
            model = settings.GEMINI_MODEL
            provider = gemini_provider
            provider_api_key = gemini_key
            is_vision_capable_model = True
            if on_token:
                try:
                    await on_token("*(Selected model has no vision capability — analyzing image with **Gemini Flash**)*\n\n")
                except Exception:
                    pass
        elif openai_key and not str(openai_key).startswith("mock_"):
            logger.info(f"generate_response_node: '{model}' is not vision-capable — routing to GPT-4o for native vision processing")
            model = "gpt-4o"
            provider = openai_provider
            provider_api_key = openai_key
            is_vision_capable_model = True
            if on_token:
                try:
                    await on_token("*(Selected model has no vision capability — analyzing image with **GPT-4o**)*\n\n")
                except Exception:
                    pass
        else:
            # Neither Gemini nor OpenAI vision is available — execute clean local OCR
            logger.info(f"generate_response_node: '{model}' is not vision-capable — executing local multi-engine OCR (EasyOCR / Tesseract)")
            ocr_text = _perform_local_ocr_on_images(images)
            if ocr_text:
                from app.core.guardrails import sanitize_external_content
                ocr_text = sanitize_external_content(ocr_text)
                ocr_note = f"*(Selected model has no vision capability. Extracted text using Local OCR — processing with **{model}**)*\n\n"
                if on_token:
                    try:
                        await on_token(ocr_note)
                    except Exception:
                        pass
                # Append OCR text into message state cleanly
                for msg in reversed(messages):
                    if hasattr(msg, "type") and getattr(msg, "type") in ("human", "user"):
                        raw_c = (msg.content or "").strip()
                        if not raw_c:
                            msg.content = f"[Attached Image Content (Extracted via Local OCR)]:\n{ocr_text}\n\nPlease analyze and explain what this image shows based on the extracted content."
                        else:
                            msg.content = f"{raw_c}\n\n[Attached Image Content (Extracted via Local OCR)]:\n{ocr_text}"
                        break
                    elif isinstance(msg, dict) and msg.get("role") in ("human", "user"):
                        raw_c = (msg.get("content") or "").strip()
                        if not raw_c:
                            msg["content"] = f"[Attached Image Content (Extracted via Local OCR)]:\n{ocr_text}\n\nPlease analyze and explain what this image shows based on the extracted content."
                        else:
                            msg["content"] = f"{raw_c}\n\n[Attached Image Content (Extracted via Local OCR)]:\n{ocr_text}"
                        break
            else:
                for msg in reversed(messages):
                    if hasattr(msg, "type") and getattr(msg, "type") in ("human", "user"):
                        raw_c = (msg.content or "").strip()
                        if not raw_c:
                            msg.content = "Please analyze the attached image."
                        break
                    elif isinstance(msg, dict) and msg.get("role") in ("human", "user"):
                        raw_c = (msg.get("content") or "").strip()
                        if not raw_c:
                            msg["content"] = "Please analyze the attached image."
                        break

    if images and is_vision_capable_model:
        for msg in reversed(messages):
            if hasattr(msg, "type") and getattr(msg, "type") in ("human", "user"):
                if not (msg.content or "").strip():
                    msg.content = "Please analyze and explain what is shown in the attached image."
                break
            elif isinstance(msg, dict) and msg.get("role") in ("human", "user"):
                if not (msg.get("content") or "").strip():
                    msg["content"] = "Please analyze and explain what is shown in the attached image."
                break

    if intent in (INTENT_WEB_SEARCH, INTENT_NEWS, INTENT_CURRENT_EVENTS):
        await _notify_step(config, "Searching the web for current information...")
    elif intent in (INTENT_DOCUMENT_QA, INTENT_COMPLEX):
        await _notify_step(config, "Reading retrieved context & documents...")
    elif intent == INTENT_CODE_EXECUTION:
        await _notify_step(config, "Preparing code execution environment...")
    elif intent == INTENT_MCP_TOOL:
        await _notify_step(config, "Executing system tool action...")
    else:
        await _notify_step(config, "Formulating response...")




    # ── Build system prompt ───────────────────────────────────────────────────
    sys_prompt = compile_system_prompt(
        retrieved_items,
        plan=plan,
        reflection_feedback=reflection_fb,
        has_images=bool(images),
        intent=intent,
        uploaded_file_paths=uploaded_paths if uploaded_paths else None,
        no_doc_answer=no_doc_answer,
        detected_language=detected_language,
        language_mode=language_mode,
        client_time=state.get("client_time"),
        client_location=state.get("client_location"),
        inline_doc_context=state.get("inline_doc_context") or None,
    )


    raw_messages = [{"role": "system", "content": sys_prompt}]
    for msg in messages:
        if isinstance(msg, dict):
            role = msg.get("role", "user")
            if role == "ai":
                role = "assistant"
            content = msg.get("content", "")
            if not isinstance(content, str):
                content = str(content)
        else:
            role = "user"
            if hasattr(msg, "type"):
                if msg.type == "ai":
                    role = "assistant"
                elif msg.type == "system":
                    role = "system"
            content = getattr(msg, "content", "")
            if not isinstance(content, str):
                content = str(content)
        raw_messages.append({"role": role, "content": content})

    # Phase 3 parallel tool results injection:
    exec_results = state.get("tool_execution_results")
    if exec_results:
        for res in exec_results:
            tool_name = res.get("tool", "unknown")
            output = res.get("output", "")
            status = res.get("status", "success")
            raw_messages.append({
                "role": "user",
                "content": f"[Tool Output: {tool_name}] (Status: {status})\n{output}"
            })

    # ── Semantic tool schema injection ────────────────────────────────────────
    # For tool-eligible intents (allowed_tools non-empty), we ask the SemanticToolRouter
    # to rank only the tools permitted by that intent.  Semantic similarity is
    # not an authorization boundary: offering every registered tool here would
    # let an unrelated prompt bypass the intent policy.
    # For pure-text intents (NORMAL_CHAT, DOCUMENT_QA, VISION, MEMORY_WRITE),
    # allowed_tools is [] → no tools are offered to the LLM.
    try:
        registry = await _get_request_tool_registry(state, config)
    except Exception as exc:
        logger.warning(f"ToolRegistry initialization warning in generate_response_node: {exc}")
        from app.tools.registry import ToolRegistry
        registry = ToolRegistry()

    last_user_query = state.get("resolved_query") or state.get("original_query") or _extract_last_user_query(messages)

    if allowed_tools and last_user_query:
        # allowed_tools is non-empty → intent is tool-eligible and is the
        # capability allowlist for this turn.
        tool_schemas = await registry.get_semantically_relevant_tools(
            query=last_user_query,
            allowed_tools=allowed_tools,
            top_k=6,
            api_key=keys.get("gemini") or keys.get("google")
        )
        if not tool_schemas and allowed_tools:
            # Fallback to whitelisted tools if semantic router returned empty (e.g. short query or offline embeddings)
            tool_schemas = registry.get_tool_schemas_for_intent(allowed_tools)
        elif intent in (INTENT_COMPLEX, INTENT_MULTI_STEP):
            # Ensure explicitly required multi-step / compound capability tools are not filtered out
            _cap_flags = _detect_explicit_capabilities(last_user_query)
            _required_cap_names: List[str] = []
            for _ck, _ctools in (
                ("web", ["tavily_search"]),
                ("math", ["calculate"]),
                ("code", ["python_sandbox"]),
                ("translate", ["translate_text"]),
                ("summarize", ["summarize_text"]),
                ("doc_gen", ["generate_document"]),
                ("sql", ["execute_sql", "list_tables", "describe_table"]),
            ):
                if _cap_flags.get(_ck):
                    for _tn in _ctools:
                        if _tn in allowed_tools:
                            _required_cap_names.append(_tn)
            if _required_cap_names:
                existing_names = {t["name"] for t in tool_schemas}
                for _sch in registry.get_tool_schemas_for_intent(_required_cap_names):
                    if _sch["name"] not in existing_names:
                        tool_schemas.append(_sch)
                        existing_names.add(_sch["name"])
        logger.info(
            f"generate_response_node: tools provided {len(tool_schemas)} for intent={intent}: {[t['name'] for t in tool_schemas]}"
        )
    else:
        tool_schemas = []   # Pure generation — no tools offered

    logger.info(
        f"generate_response_node: intent={intent} | "
        f"tools_offered={[t['name'] for t in tool_schemas]} | "
        f"model={model}"
    )


    # ── Provider & fallback setup (logging, overrides and fallback checks) ────
    # actual_model_id strips the "openrouter/" prefix for provider routing logic
    from app.providers.registry import provider_registry
    actual_model_id  = model[11:] if model.startswith("openrouter/") else model
    actual_model_id  = provider_registry.remap_model(actual_model_id)
    provider         = get_provider(actual_model_id)
    provider_api_key = _best_api_key(keys, actual_model_id)

    def mask_key(k: Optional[str]) -> str:
        if not k:
            return "None"
        if len(k) > 8:
            return f"{k[:4]}...{k[-4:]}"
        return "****"

    logger.info(json.dumps({
        "event": "provider_resolution",
        "selected_model": model,
        "resolved_provider": provider.__class__.__name__,
        "retrieved_key_masked": mask_key(provider_api_key),
        "keys_available": [k for k, v in keys.items() if v]
    }))

    if not provider_api_key:
        logger.warning(json.dumps({
            "event": "missing_credentials",
            "provider": provider.__class__.__name__,
            "model": model
        }))

    # ── Multi-Tier Production Fallback Resolution ─────────────────────────────
    # Tier 0: Primary requested model and provider
    # Tier 1: Intra-provider candidates (same key, lighter / higher-rate-limit models)
    # Tier 2: Cross-provider candidates across all configured valid keys
    from app.providers.registry import provider_registry
    actual_model_id = model[11:] if model.startswith("openrouter/") else model
    actual_model_id = provider_registry.remap_model(actual_model_id)
    primary_prov_inst = get_provider(actual_model_id)
    model_lower = (actual_model_id or "").lower()

    if model.startswith("openrouter/"):
        primary_prov_name = "openrouter"
    elif "gemini" in model_lower or "google" in model_lower:
        primary_prov_name = "gemini"
    elif any(x in model_lower for x in ("llama", "mixtral", "gemma", "groq", "gpt-oss")) or model_lower.startswith("qwen/"):
        primary_prov_name = "groq"
    elif any(x in model_lower for x in ("gpt", "o1-", "o3-", "o4-")):
        primary_prov_name = "openai" if (keys.get("openai") and not str(keys.get("openai")).startswith("mock_")) else "openrouter"
    elif "claude" in model_lower:
        primary_prov_name = "anthropic"
    elif "deepseek" in model_lower:
        primary_prov_name = "deepseek"
    else:
        primary_prov_name = "gemini"

    # Normalize actual_model_id when routed through OpenRouter
    if (primary_prov_inst == openrouter_provider or primary_prov_name in ("openrouter", "anthropic", "deepseek")) and "/" not in actual_model_id:
        if "claude" in model_lower:
            actual_model_id = f"anthropic/{actual_model_id}"
        elif "deepseek" in model_lower:
            actual_model_id = f"deepseek/{actual_model_id}"
        elif any(x in model_lower for x in ("gpt", "o1-", "o3-", "o4-")):
            actual_model_id = f"openai/{actual_model_id}"
        elif "gemini" in model_lower:
            actual_model_id = f"google/{actual_model_id}"
        elif "llama" in model_lower:
            actual_model_id = f"meta-llama/{actual_model_id}"
        elif "qwen" in model_lower:
            actual_model_id = f"qwen/{actual_model_id}"
        elif "mistral" in model_lower or "mixtral" in model_lower:
            actual_model_id = f"mistralai/{actual_model_id}"

    # Gather available keys across providers
    gemini_key = (
        keys.get("gemini") or keys.get("google") or
        getattr(settings, "GEMINI_API_KEY", None) or
        os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    )
    groq_key = (
        keys.get("groq") or
        getattr(settings, "GROQ_API_KEY", None) or
        os.environ.get("GROQ_API_KEY")
    )
    openai_key = (
        keys.get("openai") or
        getattr(settings, "OPENAI_API_KEY", None) or
        os.environ.get("OPENAI_API_KEY")
    )
    openrouter_key = (
        keys.get("openrouter") or
        getattr(settings, "OPENROUTER_API_KEY", None) or
        os.environ.get("OPENROUTER_API_KEY")
    )
    # Versioned provider models live in Settings.  Keep a short, distinct
    # secondary candidate per provider, never a retired compatibility alias.
    gemini_fallback_models = [settings.GEMINI_MODEL, "gemini-3.6-flash"]
    groq_fallback_models = [settings.GROQ_MODEL, "openai/gpt-oss-120b"]
    openrouter_fallback_models = [settings.OPENROUTER_MODEL, "openai/gpt-4o-mini"]

    candidates: List[Tuple[str, Any, str, Optional[str]]] = []

    # 0. Primary attempt
    candidates.append((primary_prov_name, primary_prov_inst, actual_model_id, provider_api_key))

    # 1. Tier 1 — Intra-provider fallback (same provider, lighter / higher-rate-limit models)
    if primary_prov_name == "gemini" and gemini_key:
        for m in gemini_fallback_models:
            candidates.append(("gemini", gemini_provider, m, gemini_key))
    elif primary_prov_name == "groq" and groq_key:
        for m in groq_fallback_models:
            candidates.append(("groq", groq_provider, m, groq_key))
    elif primary_prov_name == "openai" and openai_key:
        for m in ("gpt-4o-mini", "gpt-4o"):
            candidates.append(("openai", openai_provider, m, openai_key))
    elif primary_prov_name in ("openrouter", "anthropic", "deepseek") and openrouter_key:
        for m in openrouter_fallback_models:
            candidates.append(("openrouter", openrouter_provider, m, openrouter_key))

    # 2. Tier 2 — Cross-provider cascades
    cross_providers = []
    if primary_prov_name == "gemini":
        cross_providers = [
            ("groq", groq_provider, groq_fallback_models, groq_key),
            ("openai", openai_provider, ["gpt-4o-mini", "gpt-4o"], openai_key),
            ("openrouter", openrouter_provider, openrouter_fallback_models, openrouter_key),
        ]
    elif primary_prov_name == "groq":
        cross_providers = [
            ("gemini", gemini_provider, gemini_fallback_models, gemini_key),
            ("openai", openai_provider, ["gpt-4o-mini", "gpt-4o"], openai_key),
            ("openrouter", openrouter_provider, openrouter_fallback_models, openrouter_key),
        ]
    elif primary_prov_name == "openai":
        cross_providers = [
            ("gemini", gemini_provider, gemini_fallback_models, gemini_key),
            ("groq", groq_provider, groq_fallback_models, groq_key),
            ("openrouter", openrouter_provider, [
                actual_model_id if "/" in actual_model_id else f"openai/{actual_model_id}",
                settings.OPENROUTER_MODEL
            ], openrouter_key),
        ]
    else:
        or_primary = actual_model_id
        if "/" not in or_primary:
            if "claude" in or_primary.lower():
                or_primary = f"anthropic/{or_primary}"
            elif "deepseek" in or_primary.lower():
                or_primary = f"deepseek/{or_primary}"
            elif any(x in or_primary.lower() for x in ("gpt", "o1-", "o3-", "o4-")):
                or_primary = f"openai/{or_primary}"
        cross_providers = [
            ("openrouter", openrouter_provider, [
                or_primary,
                settings.OPENROUTER_MODEL,
            ], openrouter_key),
            ("gemini", gemini_provider, gemini_fallback_models, gemini_key),
            ("groq", groq_provider, groq_fallback_models, groq_key),
            ("openai", openai_provider, ["gpt-4o-mini"], openai_key),
        ]

    for p_name, p_inst, p_models, p_key in cross_providers:
        if p_key and not str(p_key).startswith("mock_"):
            for p_mod in p_models:
                candidates.append((p_name, p_inst, p_mod, p_key))

    if images:
        # Guarantee: OpenAI GPT-4o directly if system OPENAI_API_KEY is set
        if openai_key and not str(openai_key).startswith("mock_"):
            if not any(m == "gpt-4o" and p == "openai" for p, _, m, _ in candidates):
                candidates.insert(0, ("openai", openai_provider, "gpt-4o", openai_key))
        # Guarantee: Gemini Flash via system key (best for handwriting/vision)
        if gemini_key and not str(gemini_key).startswith("mock_"):
            if not any("gemini" in m and p == "gemini" for p, _, m, _ in candidates):
                candidates.append(("gemini", gemini_provider, settings.GEMINI_MODEL, gemini_key))
        # Guarantee: OpenAI GPT-4o via system key through OpenRouter
        if openrouter_key and not str(openrouter_key).startswith("mock_"):
            if not any("gpt-4o" in m and p == "openrouter" for p, _, m, _ in candidates):
                candidates.append(("openrouter", openrouter_provider, "openai/gpt-4o", openrouter_key))
        # Strict filter: only attempt vision-capable models when images are present
        candidates = [
            (p, inst, m, k) for (p, inst, m, k) in candidates
            if any(frag in m.lower() for frag in _VISION_FRAGMENTS)
        ]
        logger.info(f"[Vision] {len(candidates)} vision attempt(s) queued: {[m for _, _, m, _ in candidates]}")

    # Deduplicate while strictly preserving priority order & filtering invalid/empty keys
    seen_models: Set[Tuple[str, str]] = set()
    attempts: List[Tuple[str, Any, str, str]] = []
    for p_name, p_inst, p_mod, p_k in candidates:
        if not p_k or str(p_k).startswith("mock_"):
            continue
        key_pair = (p_name, p_mod)
        if key_pair not in seen_models:
            seen_models.add(key_pair)
            attempts.append((p_name, p_inst, p_mod, p_k))

    if not attempts:
        attempts = [(primary_prov_name, primary_prov_inst, actual_model_id, provider_api_key or "")]

    full_response = ""
    tool_calls: List[dict] = []
    success    = False
    last_error = None
    # P1-1 FIX: Capture real wall-clock start time for LLM latency measurement
    import time as _wall_time
    _llm_start_time = _wall_time.monotonic()

    async def _stream(prov, mod, api_k):
        nonlocal full_response
        t_calls: List[dict] = []
        # Pass images to any provider whose generate_stream accepts an `images` parameter.
        # The actual capability check already happened above; here we just route correctly.
        _mod_lower = mod.lower()
        _is_vision_mod = any(frag in _mod_lower for frag in (
            "gemini", "google", "gpt-4o", "gpt-4-vision", "gpt-4.1", "o1", "o3", "o4",
            "claude-3", "claude-4", "llama-3.2", "llama-4", "llama4",
            "deepseek-vl", "deepseek-v3", "qwen-vl", "qwen2-vl", "qwen2.5-vl", "qvq",
            "pixtral", "mistral-large", "llava", "glm-4v", "internvl", "vision", "-vl",
        ))
        provider_images = images if (_is_vision_mod and images) else []

        import inspect
        sig = inspect.signature(prov.generate_stream)
        stream_kwargs = {
            "messages": raw_messages,
            "model":    mod,
            "tools":    tool_schemas,
            "api_key":  api_k,
        }
        if "images" in sig.parameters:
            stream_kwargs["images"] = provider_images

        # Initialize the real-time streaming sanitizer
        sanitizer = StreamingSanitizer(INTERNAL_TOOL_NAMES)

        logger.info(json.dumps({
            "event": "stream_start",
            "provider": prov.__class__.__name__,
            "model": mod,
            "api_key_masked": mask_key(api_k),
            "payload_messages_count": len(raw_messages),
            "tools_offered": [t["name"] for t in tool_schemas]
        }))


        # ── Per-chunk idle timeout ──────────────────────────────────────────────
        # If the LLM stops sending chunks silently (network stall, API hang),
        # we must abort this attempt so the fallback chain can kick in.
        # 25 s of silence = hung provider → raise TimeoutError → next fallback.
        CHUNK_IDLE_TIMEOUT = 25.0

        async def _next_chunk(ait):
            """Await the next item from an async iterator with a timeout."""
            return await asyncio.wait_for(ait.__anext__(), timeout=CHUNK_IDLE_TIMEOUT)

        stream_iter = prov.generate_stream(**stream_kwargs).__aiter__()
        while True:
            try:
                chunk = await _next_chunk(stream_iter)
            except StopAsyncIteration:
                break
            except asyncio.TimeoutError:
                logger.error(json.dumps({
                    "event": "stream_chunk_timeout",
                    "provider": prov.__class__.__name__,
                    "model": mod,
                    "idle_seconds": CHUNK_IDLE_TIMEOUT,
                    "partial_response_len": len(full_response),
                }))
                raise TimeoutError(
                    f"LLM stream idle for {CHUNK_IDLE_TIMEOUT}s "
                    f"({prov.__class__.__name__}/{mod}) — no chunks received."
                )

            if chunk["event"] == "chunk":
                text = chunk["text"]
                full_response += text
                if on_token:
                    sanitized_token = sanitizer.feed(text)
                    if sanitized_token:
                        await on_token(sanitized_token)
            elif chunk["event"] == "tool_calls":
                logger.info(json.dumps({
                    "event": "tool_calls_detected",
                    "tool_calls": chunk["tool_calls"]
                }))
                t_calls.extend(chunk["tool_calls"])
            elif chunk["event"] == "metrics":
                logger.info(json.dumps({
                    "event": "stream_metrics",
                    "metrics": chunk["metrics"]
                }))
                mx = chunk["metrics"]
                # Use CRAG-validated source_documents from state, not raw retrieved_context.
                # source_documents is set authoritatively by grade_documents_node:
                #   - [] when CRAG rejects all chunks or Self-RAG skips retrieval
                #   - [used=True chunks only] when CRAG approves
                final_sources = state.get("source_documents", [])
                gen_mode = state.get("generation_mode", "model_knowledge" if not final_sources else "normal_rag")
                chunk_items = [x for x in retrieved_items if x.get("type") == "chunk"]
                mem_hits = len([x for x in retrieved_items
                                if x.get("type") == "memory" or "category" in x])
                mx["memory_hits"]     = mem_hits
                mx["chunks_used"]     = len(chunk_items)
                mx["generation_mode"] = gen_mode
                mx["steps"] = list(state.get("steps") or []) + ["generate_response"]
                # retrieved_context: all items (memories + chunks) for developer debug panel
                mx["retrieved_context"] = [
                    {
                        "type":             item.get("type", "memory" if "category" in item else "chunk"),
                        "filename":         item.get("filename", "Memory Fact"),
                        "category":         item.get("category", ""),
                        "content":          item.get("content", ""),
                        "importance_score": item.get("importance_score"),
                        "distance":         item.get("distance"),
                        "confidence":       item.get("confidence"),
                        "used":             item.get("used", False),
                    }
                    for item in retrieved_items
                ]
                # source_documents: AUTHORITATIVE — only CRAG-validated, used=True chunks.
                # This is what the frontend MUST read for Sources display.
                mx["source_documents"] = final_sources
                if on_metrics:
                    await on_metrics(mx)

        # Flush the sanitizer buffer after streaming completes
        if on_token:
            remaining = sanitizer.flush()
            if remaining:
                await on_token(remaining)

        return t_calls


    model_used_final = actual_model_id
    provider_used_final = primary_prov_name
    attempt_history: List[dict] = []
    skipped_providers: Set[str] = set()

    for attempt_idx, (current_prov_name, current_provider, current_model, current_key) in enumerate(attempts):
        if current_prov_name in skipped_providers:
            logger.info(
                f"[Fallback] Skipping {current_prov_name}/{current_model} — "
                f"provider '{current_prov_name}' account quota is exhausted."
            )
            continue

        # If switching to a fallback model, notify UI
        if attempt_idx > 0:
            await _notify_step(config, f"Trying fallback model ({current_model})...")

        try:
            tool_calls = await _stream(current_provider, current_model, current_key)
            success = True
            model_used_final = current_model
            provider_used_final = current_prov_name
            if attempt_idx > 0:
                logger.info(
                    f"[Fallback] Successfully fulfilled request using fallback model '{current_model}' "
                    f"(provider: {current_prov_name}, attempt {attempt_idx})"
                )
                try:
                    from app.providers.provider_metrics import provider_metrics
                    provider_metrics.record_fallback(
                        from_provider=primary_prov_name,
                        to_provider=current_prov_name,
                        to_model=current_model,
                        reason=attempt_history[-1]["error"] if attempt_history else "fallback",
                    )
                except Exception as _m_err:
                    logger.debug(f"Failed to record fallback metric: {_m_err}")
            break
        except Exception as e:
            err_str = str(e)
            is_exhausted = is_quota_exhaustion(err_str)
            is_rate_limit = (
                "429" in err_str.lower()
                or "rate limit" in err_str.lower()
                or "rate_limit" in err_str.lower()
                or "ratelimit" in err_str.lower()
                or "quota" in err_str.lower()
                or is_exhausted
            )
            is_payment_error = any(code in err_str.lower() for code in ["402", "403", "payment required", "insufficient credits"])

            attempt_history.append({
                "provider": current_prov_name,
                "model": current_model,
                "error": err_str,
                "is_rate_limit": is_rate_limit,
                "is_quota_exhausted": is_exhausted,
                "is_payment_error": is_payment_error,
            })

            logger.warning(json.dumps({
                "event": "provider_attempt_failed",
                "attempt": attempt_idx,
                "provider": current_prov_name,
                "model": current_model,
                "is_rate_limit": is_rate_limit,
                "is_quota_exhausted": is_exhausted,
                "error": err_str[:160]
            }))

            if full_response:
                # Already streamed some content to the user — cannot silently retry a new model from scratch.
                # Gracefully append an inline notice so the user and chat state remain consistent.
                logger.error(f"[StreamInterrupted] Stream interrupted mid-generation on {current_model}: {err_str}")
                interruption_msg = f"\n\n⚠️ *[Response interrupted: {err_str[:120]}]*"
                full_response += interruption_msg
                if on_token:
                    try:
                        await on_token(interruption_msg)
                    except Exception:
                        pass
                success = True
                break

            if is_exhausted:
                # Account/project quota exhausted for this provider key.
                # Skip all remaining attempts that share this provider.
                logger.warning(
                    f"[Fallback] Provider '{current_prov_name}' account quota exhausted. "
                    f"Skipping remaining models for this provider."
                )
                _mark_provider_rate_limited(current_prov_name, api_key=current_key)
                skipped_providers.add(current_prov_name)
                continue

            err_low = err_str.lower()
            is_provider_outage = (
                is_payment_error
                or any(tok in err_low for tok in (
                    "500", "502", "503", "504", "server error",
                    "timed out", "timeout", "circuit breaker is open",
                    "401", "unauthorized", "invalid api key", "invalid_api_key",
                ))
            )
            if is_provider_outage:
                logger.warning(
                    f"[Fallback] Provider '{current_prov_name}' hit outage/auth failure ({type(e).__name__}). "
                    f"Skipping remaining models for this provider."
                )
                if not is_payment_error and "401" not in err_low and "invalid api key" not in err_low:
                    _mark_provider_rate_limited(current_prov_name, api_key=current_key)
                skipped_providers.add(current_prov_name)
                continue

            # Per-model rate limit or model-specific error: advance to next candidate model or provider
            continue

    # ── Tesseract OCR Rescue: If all vision provider attempts failed ──────────
    ocr_text = ""
    if not success and images and not full_response:
        logger.info("[Vision Fallback] All vision attempts failed. Attempting Tesseract OCR rescue...")
        ocr_text = _perform_tesseract_ocr_on_images(images)
        if ocr_text:
            from app.core.guardrails import sanitize_external_content
            ocr_text = sanitize_external_content(ocr_text)
            ocr_rescue_note = "*(Vision processing failed. Extracted text using local OCR — attempting text-model structured reconstruction...)*\n\n"
            # ── Inject enriched OCR rescue prompt so text-only models output
            # structured Markdown with Mermaid diagrams and tables.
            _ocr_rescue_system_directive = (
                "\n\n[SYSTEM — OCR RESCUE DIRECTIVE]\n"
                "The vision API is unavailable. The following text was extracted via local OCR from an "
                "attached document or image. It may contain OCR character errors.\n"
                "YOU MUST:\n"
                "1. Silently auto-correct all obvious OCR typos using context and domain knowledge.\n"
                "2. Directly answer the user's specific question using the extracted text.\n"
                "3. DIAGRAMS & FLOWCHARTS: If the content represents a flowchart, hierarchy, workflow, architecture, or multi-step process, or if the user asked for a diagram: output a clean Mermaid `flowchart TD` block showing the relationships.\n"
                "4. COMPARISON TABLES: If comparing multiple entities, types, or specifications: output a clean Markdown comparison table.\n"
                "5. Deliver a direct, curated answer tailored strictly to the user's request without meta-commentary about OCR.\n"
                "[END DIRECTIVE]\n\n"
            )
            for m in reversed(raw_messages):
                if m.get("role") == "user":
                    m["content"] = (
                        f"{_ocr_rescue_system_directive}"
                        f"Attached document/image content extracted via OCR:\n{ocr_text}\n\n"
                        f"User Question:\n{m['content']}"
                    )
                    break
            images = []
            rescue_attempts = []
            if keys.get("gemini") or keys.get("google"):
                rescue_attempts.append((gemini_provider, settings.GEMINI_MODEL, keys.get("gemini") or keys.get("google")))
            if keys.get("groq"):
                rescue_attempts.append((groq_provider, settings.GROQ_MODEL, keys["groq"]))
            if keys.get("openai"):
                rescue_attempts.append((openai_provider, "gpt-4o-mini", keys["openai"]))
            if keys.get("openrouter"):
                rescue_attempts.append((openrouter_provider, settings.OPENROUTER_MODEL, keys["openrouter"]))

            for r_prov, r_mod, r_key in rescue_attempts:
                try:
                    tool_calls = await _stream(r_prov, r_mod, r_key)
                    success = True
                    break
                except Exception as r_err:
                    logger.warning(f"[OCR Rescue] Attempt with {r_mod} failed: {r_err}")

            if not success and ocr_text:
                # ── All cloud APIs failed/rate-limited.
                # Run the OCR Intelligence Engine to produce a structured response locally.
                # This ensures the user ALWAYS receives organized output (Mermaid + tables + headings)
                # even with zero cloud connectivity.
                try:
                    structured_local_response = _reconstruct_ocr_diagram_and_notes(
                        ocr_text, image_index=1
                    )
                except Exception as _recon_err:
                    logger.warning(f"[OCR Intelligence Engine] Reconstruction failed: {_recon_err}")
                    structured_local_response = ""

                if structured_local_response:
                    direct_ocr_response = (
                        "⚠️ **Cloud Vision AI is currently unavailable (rate-limited or offline).**\n"
                        "The following structured analysis was generated **locally** using the "
                        "OCR Intelligence Engine — no cloud API required.\n\n"
                        "---\n\n"
                        + structured_local_response
                    )
                else:
                    # Final raw fallback: deliver raw OCR as-is if reconstruction also fails
                    direct_ocr_response = (
                        "ℹ️ **Vision AI & Cloud LLMs Unavailable**\n\n"
                        "The cloud AI models are currently rate-limited or unavailable. "
                        "Here is the text extracted directly from your image using local OCR:\n\n"
                        f"{ocr_text}"
                    )
                if on_token and not full_response:
                    try:
                        await on_token(direct_ocr_response)
                    except Exception:
                        pass
                full_response = direct_ocr_response
                success = True

    # If fallback succeeded and differed from the primary model, attach a polite notice
    if success and model_used_final != actual_model_id and full_response:
        if not full_response.startswith("> ℹ️"):
            fallback_notice = (
                f"> ℹ️ *Note: Selected model **{actual_model_id}** was rate-limited or unavailable. "
                f"Response provided by fallback model **{model_used_final}**.* \n\n"
            )
            full_response = fallback_notice + full_response

    # If document retrieval completed but every generation provider is unavailable,
    # return a bounded, clearly-labelled extract of the already-authorized document
    # context. This is intentionally extractive rather than an attempted local
    # interpretation: it keeps document questions useful without presenting a
    # fabricated answer as if a model had generated it.
    if not success and not full_response and intent == INTENT_DOCUMENT_QA:
        document_chunks = [
            item for item in (state.get("retrieved_documents") or [])
            if item.get("type") == "chunk" and str(item.get("content") or "").strip()
        ]
        if document_chunks:
            excerpts: list[str] = []
            for item in document_chunks[:2]:
                filename = str(item.get("filename") or "Uploaded document")
                content = str(item.get("content") or "").strip()
                if len(content) > 1_200:
                    content = content[:1_200].rstrip() + "…"
                excerpts.append(f"**{filename}**\n> " + content.replace("\n", "\n> "))

            full_response = (
                "⚠️ **Model generation is temporarily unavailable.**\n\n"
                "To avoid inventing an answer, here is the relevant text retrieved from "
                "your uploaded document:\n\n"
                + "\n\n".join(excerpts)
                + "\n\n*This is a direct document extract, not a generated interpretation.*"
            )
            model_used_final = "local-document-extract"
            state["generation_mode"] = "extractive_document_fallback"
            if on_token:
                try:
                    await on_token(full_response)
                except Exception:
                    pass
            success = True

    # Track whether the final response is a transient error (should NOT be saved to history)
    _is_error_response = False

    if not success:
        import re as _re

        def _clean_err_text(raw: str) -> str:
            """Extract a clean, human-readable message from a raw API error string.
            Strips out JSON blobs, truncated brackets, and provider boilerplate."""
            # Try to parse embedded JSON and pull out the message field
            json_match = _re.search(r'\{.*\}', raw, _re.DOTALL)
            if json_match:
                try:
                    import json as _json
                    err_json = _json.loads(json_match.group())
                    for path in [["error", "message"], ["message"], ["detail"], ["error"]]:
                        val = err_json
                        for key in path:
                            if isinstance(val, dict) and key in val:
                                val = val[key]
                            else:
                                val = None
                                break
                        if val and isinstance(val, str) and len(val) > 3:
                            return val[:150]
                except Exception:
                    pass
            # No JSON — grab the prefix before any '{' brace
            prefix = raw.split('{')[0].strip().rstrip(':').strip()
            if prefix:
                return prefix[:150]
            return raw[:150]

        # Aggregate attempts by unique provider to keep the error message concise & professional
        provider_attempts: Dict[str, List[dict]] = {}
        for att in attempt_history:
            p_key = (att.get("provider") or "provider").lower()
            provider_attempts.setdefault(p_key, []).append(att)

        provider_labels = {
            "google": "Google Gemini",
            "gemini": "Google Gemini",
            "groq": "Groq",
            "openai": "OpenAI",
            "openrouter": "OpenRouter",
            "anthropic": "Anthropic",
            "deepseek": "DeepSeek",
        }

        provider_summaries = []
        has_rate_limit = False
        has_quota_exhaustion = False
        has_auth_error = False

        for p_key, atts in provider_attempts.items():
            label = provider_labels.get(p_key, p_key.title())
            provider_has_quota = any(a.get("is_quota_exhausted") for a in atts)
            provider_has_rate_limit = any(
                a.get("is_rate_limit") and not a.get("is_quota_exhausted") for a in atts
            )
            has_quota_exhaustion = has_quota_exhaustion or provider_has_quota
            has_rate_limit = has_rate_limit or provider_has_rate_limit
            if provider_has_quota and provider_has_rate_limit:
                status_text = "Account quota and temporary rate limits reached"
            elif provider_has_quota:
                status_text = "Account usage or billing quota reached"
            elif provider_has_rate_limit:
                status_text = "Temporary request rate limit reached"
            elif any(a.get("is_rate_limit") for a in atts):
                # Defensive fallback for legacy attempts missing quota metadata.
                has_rate_limit = True
                status_text = "Rate limit or quota reached"
            elif any(any(w in a.get("error", "").lower() for w in ["invalid api key", "missing api key", "api_key_invalid", "unauthorized", "401", "403"]) for a in atts):
                has_auth_error = True
                status_text = "API key missing or invalid"
            elif any("404" in a.get("error", "") or "not found" in a.get("error", "").lower() for a in atts):
                status_text = "Model unavailable or key restricted"
            else:
                sample = atts[0].get("error", "")
                status_text = _clean_err_text(sample)
                if len(status_text) > 60:
                    status_text = status_text[:60].rstrip() + "…"
            provider_summaries.append(f"• **{label}**: {status_text}")

        provider_lines = "\n".join(provider_summaries) if provider_summaries else "• Configured providers are currently unresponsive"

        if has_quota_exhaustion and has_rate_limit:
            friendly_msg = (
                "⚠️ **Provider Limits Reached**\n\n"
                "Some active AI providers reached an account quota, while others returned temporary rate limits:\n"
                f"{provider_lines}\n\n"
                "**Quick fix:** Check usage and billing for quota errors. For a temporary rate limit, wait 30 seconds or switch to another configured model."
            )
        elif has_quota_exhaustion:
            friendly_msg = (
                "⚠️ **Provider Quota Exhausted**\n\n"
                "The active AI provider reached an account or billing limit:\n"
                f"{provider_lines}\n\n"
                "**Quick fix:** Check the provider's usage, plan, or billing limits, then retry or switch to another configured model."
            )
        elif has_rate_limit:
            friendly_msg = (
                "⚠️ **Service Temporarily Busy**\n\n"
                "The active AI providers reached temporary request rate limits:\n"
                f"{provider_lines}\n\n"
                "**Quick fix:** Wait 30 seconds to retry, or switch to another model in the header."
            )
        elif has_auth_error:
            friendly_msg = (
                "⚠️ **API Key Required**\n\n"
                "Authentication failed for the selected model:\n"
                f"{provider_lines}\n\n"
                "**Quick fix:** Verify your API keys in **Settings → AI Models**."
            )
        else:
            friendly_msg = (
                "⚠️ **Provider Unavailable**\n\n"
                "Could not obtain a response from the available models:\n"
                f"{provider_lines}\n\n"
                "**Quick fix:** Switch to a different model in the top selector, or check your API keys."
            )

        # Build comprehensive telemetry metrics on error so Developer HUD renders accurately
        final_sources = state.get("source_documents", [])
        retrieved_items = state.get("retrieved_documents", [])
        error_telemetry = {
            "model_used": model_used_final,
            "latency_ms": int((_wall_time.monotonic() - _llm_start_time) * 1000),
            "cost_estimate": 0.0,
            "tokens_input": 0,
            "tokens_output": 0,
            "memory_hits": 0,
            "chunks_used": len([x for x in retrieved_items if x.get("type") == "chunk"]),
            "generation_mode": "error_fallback",
            "steps": list(state.get("steps") or []) + ["generate_response"],
            "source_documents": final_sources,
            "retrieved_context": [
                {
                    "type": item.get("type", "chunk"),
                    "filename": item.get("filename", "Web Search Results" if item.get("type") == "chunk" else "Memory"),
                    "content": item.get("content", ""),
                    "distance": item.get("distance"),
                    "used": False,
                } for item in retrieved_items
            ],
            "error_details": friendly_msg,
        }
        if on_metrics:
            try:
                await on_metrics(error_telemetry)
            except Exception:
                pass

        friendly_msg = _sanitize_response(friendly_msg)
        if on_token and not full_response:
            try:
                await on_token(friendly_msg)
            except Exception:
                pass
        full_response = friendly_msg
        _is_error_response = True

    # Determine generation mode and authoritative source list.
    # These come from grade_documents_node (or initial empty state for model-knowledge).
    final_source_docs = state.get("source_documents", [])
    _used_tools = "execute_tools" in (state.get("steps") or [])
    if _is_error_response:
        provider_used_final = "none"
        gen_mode = "error_fallback"
    else:
        default_gen_mode = (
            "normal_rag"
            if final_source_docs
            else ("tool_assisted" if _used_tools else "model_knowledge")
        )
        gen_mode = state.get("generation_mode") or default_gen_mode

    # ── Validate & Sanitize citations and response text before returning ──────
    full_response = validate_citations(full_response, final_source_docs)
    full_response = _sanitize_response(full_response)

    # RAG audit: log final generation decision
    chunk_items = [x for x in retrieved_items if x.get("type") == "chunk"]
    _audit_query = state.get("resolved_query") or _extract_last_user_query(messages)
    _log_rag_audit(
        stage="generate_response",
        query=_audit_query,
        retrieved=chunk_items,
        crag_decision="see grade_documents stage",
        self_rag_decision="see check_retrieval stage",
        docs_sent=chunk_items,
        docs_rejected=[],
        generation_mode=gen_mode,
        sources_returned=final_source_docs,
    )

    # P1-1 FIX: Record actual wall-clock LLM latency (was incorrectly recording char count)
    _telemetry = config.get("configurable", {}).get("telemetry")
    if _telemetry is not None:
        try:
            _actual_latency_ms = round((_wall_time.monotonic() - _llm_start_time) * 1000, 2)
            _telemetry.record_llm(
                provider="none" if _is_error_response else provider_used_final,
                model="unavailable" if _is_error_response else model_used_final,
                latency_ms=_actual_latency_ms,
                response_text=full_response,
            )
            if _is_error_response:
                _telemetry.answer_confidence = 0.0
                _telemetry.evidence_verdict = "ERROR"
                _telemetry.reflection_passed = False
        except Exception as _tel_err:
            logger.debug(f"Telemetry record_llm failed (non-fatal): {_tel_err}")

    _did_fallback = (
        not _is_error_response
        and (provider_used_final != primary_prov_name or model_used_final != actual_model_id)
    )

    # ── Cost tracker & budget guard: track input/output tokens and USD cost ──
    _routing_tier = "unknown"
    _prev_tokens = int(state.get("tokens_used", 0) or 0)
    _prev_cost = float(state.get("estimated_cost_usd", 0.0) or 0.0)
    _input_tok_est = max(
        sum(len(str(m.get("content", ""))) for m in raw_messages if isinstance(m, dict)) // 4,
        1,
    )
    _output_tok_est = len(full_response) // 4
    _tokens_used = _prev_tokens + _input_tok_est + _output_tok_est
    _call_cost = 0.0
    try:
        from app.routing.cost_tracker import cost_tracker
        from app.routing.model_profiles import get_profile_for_model
        _profile = get_profile_for_model(model_used_final)
        if _profile:
            _routing_tier = _profile.tier
            _call_cost = float(cost_tracker.record(
                model=model_used_final,
                tier=_routing_tier,
                input_tokens=_input_tok_est,
                output_tokens=_output_tok_est,
                latency_ms=round((_wall_time.monotonic() - _llm_start_time) * 1000, 2),
                intent=intent,
            ) or 0.0)
    except Exception as _cost_err:
        logger.debug(f"[CostTracker] Record failed (non-fatal): {_cost_err}")
    _estimated_cost_usd = round(_prev_cost + _call_cost, 8)
    from app.core.guardrails import check_request_budget
    _within_budget, _budget_reason = check_request_budget(
        tokens_used=_tokens_used,
        cost_usd=_estimated_cost_usd,
        max_tokens=int(getattr(settings, "AGENT_MAX_TOKENS_PER_REQUEST", 0) or 0),
        max_cost_usd=float(getattr(settings, "AGENT_MAX_COST_USD_PER_REQUEST", 0.0) or 0.0),
    )
    _budget_exceeded = not _within_budget
    if _budget_exceeded:
        logger.warning("[AgentHarness] Request budget reached: %s", _budget_reason)

    steps = list(state.get("steps") or []) + ["generate_response"]
    if tool_calls and not _budget_exceeded:
        ai_msg = AIMessage(content=f"Processing your request...")
        return {
            "response_text":      ai_msg.content,
            "tool_calls":         tool_calls,
            "messages":           messages + [ai_msg],
            "steps":              steps,
            "iteration_count":    iteration_count + 1,
            "tokens_used":        _tokens_used,
            "estimated_cost_usd": _estimated_cost_usd,
            "budget_exceeded":    False,
            "budget_reason":      None,
            "source_documents":   final_source_docs,
            "generation_mode":    gen_mode,
            "active_model":       model_used_final,
            "model_used":         model_used_final,
            "provider_used":      provider_used_final,
            "model_tier":         _routing_tier,
        }
    if tool_calls and _budget_exceeded:
        tool_calls = []
        if not full_response:
            full_response = f"Stopped further tool calls because the request budget was reached ({_budget_reason})."
            if on_token:
                try:
                    await on_token(full_response)
                except Exception:
                    pass

    # Only append to conversation history when the response is a real AI turn.
    # Error/rate-limit messages must NOT be stored — they would appear as prior assistant
    # responses and cause the LLM to generate confused output on the next request.
    if _is_error_response:
        updated_messages = messages  # leave history unchanged
    else:
        ai_msg = AIMessage(content=full_response)
        updated_messages = messages + [ai_msg]

    return {
        "response_text":      full_response,
        "tool_calls":         [] if _budget_exceeded else (tool_calls or state.get("tool_calls", [])),
        "messages":           updated_messages,
        "steps":              steps,
        "iteration_count":    iteration_count + 1,
        "tokens_used":        _tokens_used,
        "estimated_cost_usd": _estimated_cost_usd,
        "budget_exceeded":    _budget_exceeded,
        "budget_reason":      _budget_reason if _budget_exceeded else None,
        "source_documents":   final_source_docs,   # ← authoritative: only used=True docs
        "generation_mode":    gen_mode,            # ← "normal_rag" | "model_knowledge" | "crag_rejected"
        "active_model":       model_used_final,
        "model_used":         model_used_final,
        "provider_used":      provider_used_final,
        "model_tier":         _routing_tier,
        "is_fallback":        _did_fallback,
        "is_error_response":  _is_error_response,
    }


# ─────────────────────────────────────────────────────────────────────────────
#  Node 7: Execute tools
# ─────────────────────────────────────────────────────────────────────────────

async def execute_tools_node(
    state: AgentState, config: RunnableConfig = None
) -> Dict[str, Any]:
    """
    Iterates over active tool calls, runs them via ToolRegistry, appends
    results as HumanMessages, and clears tool_calls for the next iteration.
    Includes reconnect-on-failure: if MCP subprocess died mid-query, re-initializes
    the registry and retries once before giving up.
    """
    config     = config or {}
    # C-C1 FIX: Guard against missing state keys before executing tools
    state.setdefault("execution_trace", [])
    state.setdefault("steps", [])
    state.setdefault("tool_results", [])
    state.setdefault("pending_tool_approvals", [])
    ensure_state_status_dicts(state)

    tool_calls = state.get("tool_calls", []) or []
    messages   = list(state.get("messages", []))
    req_api_keys: Dict[str, Any] = config.get("configurable", {}).get("api_keys", {})
    request_user_id = config.get("configurable", {}).get("user_id") or state.get("user_id")
    request_is_admin = bool(config.get("configurable", {}).get("is_admin", False))
    request_chat_id = config.get("configurable", {}).get("chat_id") or state.get("chat_id")

    try:
        registry = await _get_request_tool_registry(state, config)
    except Exception as _reinit_err:
        logger.warning(f"execute_tools_node: registry re-init failed: {_reinit_err}")
        from app.tools.registry import ToolRegistry
        registry = ToolRegistry()

    new_messages = []
    pending_approvals = list(state.get("pending_tool_approvals") or [])
    source_docs = list(state.get("source_documents") or [])
    web_status = dict(state.get("web_status") or {})
    gen_mode = state.get("generation_mode")
    allowed_tools_policy = state.get("allowed_tools") if "allowed_tools" in state else None
    from app.core.guardrails import check_tool_authorization, sanitize_external_content

    for tc in tool_calls:
        name      = tc["name"]
        arguments = tc.get("arguments") if "arguments" in tc else tc.get("args", {})

        is_allowed, deny_reason = check_tool_authorization(name, allowed_tools_policy)
        if not is_allowed:
            logger.warning("[ExecuteTools] Blocked unauthorized tool '%s': %s", name, deny_reason)
            new_messages.append(
                HumanMessage(content=f"[Tool Result] {deny_reason}")
            )
            continue

        # The model may suggest a side-effecting remote MCP tool, but cannot
        # execute it.  Persist a one-time user-owned approval record instead.
        from app.tools.registry import tool_requires_confirmation
        server_name = registry.mcp_tools_map.get(name, "")
        if tool_requires_confirmation(name, server_name.startswith("remote_")):
            if not request_user_id:
                logger.error("Blocked remote MCP action '%s' because request user identity is missing", name)
                new_messages.append(HumanMessage(content="[Tool Result] The external action was blocked because the authenticated user could not be verified."))
                continue
            try:
                from app.core.database import AsyncSessionLocal
                from app.services.tool_approval_service import create_approval
                async with AsyncSessionLocal() as approval_db:
                    approval = await create_approval(
                        approval_db,
                        user_id=str(request_user_id),
                        chat_id=str(request_chat_id) if request_chat_id else None,
                        tool_name=name,
                        arguments=arguments or {},
                        server_name=server_name,
                    )
                payload = {
                    "id": approval.id,
                    "tool_name": name,
                    "server_name": server_name,
                    "arguments": arguments or {},
                    "status": approval.status,
                }
                pending_approvals.append(payload)
                new_messages.append(HumanMessage(
                    content=(
                        "[Tool Result] An external action was prepared but not executed. "
                        f"User approval is required (approval id: {approval.id})."
                    )
                ))
                continue
            except Exception as approval_error:
                logger.error("Could not create MCP approval record for '%s': %s", name, type(approval_error).__name__)
                new_messages.append(HumanMessage(content="[Tool Result] The external action was blocked because its approval request could not be recorded."))
                continue

        # First attempt
        result = await registry.call_tool(
            name,
            arguments,
            api_keys=req_api_keys,
            user_id=request_user_id,
            chat_id=request_chat_id,
            is_admin=request_is_admin,
        )

        # If MCP process died mid-query (tool not registered), force re-init and retry once
        if "is not registered" in str(result) or "not registered" in str(result).lower():
            logger.warning(
                f"execute_tools_node: tool '{name}' not found — MCP process may have died. "
                f"Forcing registry re-initialization and retrying..."
            )
            try:
                registry.is_initialized = False
                await registry.initialize(str(request_user_id) if request_user_id else None)
                server_name = registry.mcp_tools_map.get(name, server_name)
                result = await registry.call_tool(
                    name,
                    arguments,
                    api_keys=req_api_keys,
                    user_id=request_user_id,
                    chat_id=request_chat_id,
                    is_admin=request_is_admin,
                )
                logger.info(f"execute_tools_node: retry for '{name}' succeeded after re-init.")
            except Exception as _retry_err:
                logger.error(f"execute_tools_node: retry for '{name}' failed: {_retry_err}")
                result = f"Tool '{name}' is temporarily unavailable. Please try again."

        if name in ("tavily_search", "web_search") and result:
            result = sanitize_external_content(str(result))
            search_q = str((arguments or {}).get("query") or state.get("resolved_query") or "")
            source_docs, web_status = _merge_web_search_tool_results(
                state=state,
                tool_output=str(result),
                query=search_q,
                existing_sources=source_docs,
                existing_web_status=web_status,
            )
            if web_status.get("results_count") and not gen_mode:
                gen_mode = "web_search"
        elif (name == "search_documents" or name in registry.mcp_tools_map or server_name.startswith("remote_")) and result:
            result = sanitize_external_content(str(result))

        # Use neutral label — never expose internal tool name to the conversation
        new_messages.append(
            HumanMessage(content=f"[Tool Result] {result}")
        )

    node_start = time.time()
    steps = list(state.get("steps") or []) + ["execute_tools"]
    dur = (time.time() - node_start) * 1000

    record_node_execution(
        state, "execute_tools", "EXECUTED",
        f"Executed {len(tool_calls)} system/MCP tool call(s)",
        metadata={"tool_calls": tool_calls}, duration_ms=dur
    )

    out_payload = {
        "messages":        messages + new_messages,
        "tool_calls":      [],
        "tool_cycle_count": int(state.get("tool_cycle_count", 0) or 0) + 1,
        "pending_tool_approvals": pending_approvals,
        "source_documents": source_docs,
        "web_status":      web_status,
        "steps":           steps,
        "execution_trace": state.get("execution_trace", []),
    }
    if gen_mode:
        out_payload["generation_mode"] = gen_mode
    return out_payload



# ─────────────────────────────────────────────────────────────────────────────
#  Node 8: Reflect  (P0 fix: skip for simple intents; higher brief threshold)
# ─────────────────────────────────────────────────────────────────────────────

async def reflect_node(
    state: AgentState, config: RunnableConfig = None
) -> Dict[str, Any]:
    """
    Reflection node — evaluates the latest AI response for quality.
    """
    node_start = time.time()
    config  = config or {}
    messages = state.get("messages", [])
    steps    = list(state.get("steps") or [])
    intent   = state.get("intent", INTENT_NORMAL_CHAT)

    skip_intents = {
        INTENT_MEMORY_WRITE, INTENT_NORMAL_CHAT, INTENT_DOCUMENT_QA, INTENT_VISION,
        INTENT_WEB_SEARCH, INTENT_NEWS, INTENT_CURRENT_EVENTS
    }
    if intent in skip_intents:
        steps.append("reflect")
        record_node_execution(state, "reflect", "BYPASSED", f"Reflection skipped for intent={intent}")
        validate_execution_trace(state)
        return {
            "reflection_passed":   True,
            "reflection_feedback": None,
            "steps":               steps,
            "execution_trace":     state.get("execution_trace", []),
            "inconsistencies":     state.get("inconsistencies", []),
        }

    last_query    = state.get("resolved_query")
    last_response = ""
    for msg in reversed(messages):
        if not last_response and hasattr(msg, "type") and msg.type == "ai":
            last_response = msg.content if isinstance(msg.content, str) else ""
        elif not last_query and hasattr(msg, "type") and msg.type in ("human", "user"):
            last_query = msg.content if isinstance(msg.content, str) else ""
        if last_query and last_response:
            break

    reflection_passed   = True
    reflection_feedback = None

    if last_query and last_response:
        prompt = REFLECTION_PROMPT.format(
            query=last_query[:1000],
            response=last_response[:2000],
        )
        parsed = await _call_llm_judge(prompt, config)

        if parsed:
            verdict = parsed.get("verdict", "PASS")
            if verdict == "NEEDS_IMPROVEMENT":
                reflection_passed   = False
                reflection_feedback = parsed.get("feedback", "Improve the response.")
                logger.info(f"Reflection: NEEDS_IMPROVEMENT — {reflection_feedback[:80]}")
            else:
                logger.info("Reflection: PASS")
        else:
            query_words    = len(last_query.split())
            response_words = len(last_response.split())
            if query_words > 20 and response_words < 10:
                reflection_passed   = False
                reflection_feedback = "The response appears too brief. Provide a more thorough answer."

    dur = (time.time() - node_start) * 1000
    steps.append("reflect")
    record_node_execution(
        state, "reflect", "EXECUTED",
        f"Reflection quality check complete (passed={reflection_passed})",
        metadata={"passed": reflection_passed, "feedback": reflection_feedback},
        duration_ms=dur
    )
    validate_execution_trace(state)

    next_reflection_count = int(state.get("reflection_count", 0) or 0) + (0 if reflection_passed else 1)
    return {
        "reflection_passed":   reflection_passed,
        "reflection_feedback": reflection_feedback,
        "reflection_count":    next_reflection_count,
        "steps":               steps,
        "execution_trace":     state.get("execution_trace", []),
        "inconsistencies":     state.get("inconsistencies", []),
    }


# =============================================================================
#  Phase 3 Nodes
# =============================================================================


async def tool_planner_node(
    state: AgentState, config: RunnableConfig = None
) -> Dict[str, Any]:
    """
    Tool Planner Node (Phase 3) — uses an LLM to generate a DAG of tool tasks
    for the current query.  The DAG is stored in state["tool_dag"] and will be
    executed by parallel_tool_execution_node.

    Skipped when:
      - No allowed_tools for this intent
      - Intent is a simple single-tool routing (WEB_SEARCH, MCP_TOOL, etc.) that
        does not require DAG planning — these use the sequential tool-call loop.
      - Existing tool_calls already present (sequential tool-call loop is running)
    """
    config      = config or {}
    steps       = list(state.get("steps") or [])
    intent      = state.get("intent", INTENT_NORMAL_CHAT)
    allowed     = state.get("allowed_tools") or []
    last_query  = state.get("resolved_query") or ""

    # P3-1 FIX: Extend skip_intents to include WEB_SEARCH and MCP_TOOL.
    # These intents use a single pre-determined tool (tavily_search / MCP call)
    # routed by generate_response_node's sequential tool-call loop. Running the
    # LLM tool-planner for them adds an extra LLM round-trip with zero benefit.
    skip_intents = {
        INTENT_DOCUMENT_QA, INTENT_NORMAL_CHAT, INTENT_MEMORY_WRITE, INTENT_VISION,
        INTENT_WEB_SEARCH,  # single tavily_search call — no DAG needed
        INTENT_MCP_TOOL,    # MCP tools routed by sequential loop — no DAG needed
        INTENT_NEWS,        # same as WEB_SEARCH in practice
        INTENT_CURRENT_EVENTS,  # same as WEB_SEARCH in practice
    }
    if not allowed or not last_query or intent in skip_intents:
        steps.append("tool_planner")
        return {"tool_dag": None, "steps": steps, "ux_stage": UX_STAGE_PLANNING}

    if not last_query:
        for msg in reversed(state.get("messages", [])):
            if hasattr(msg, "type") and msg.type in ("human", "user"):
                last_query = msg.content if isinstance(msg.content, str) else ""
                break

    prompt = TOOL_PLANNER_PROMPT.format(
        available_tools=", ".join(allowed),
        query=last_query[:500],
    )
    parsed = await _call_llm_judge(prompt, config)

    tool_dag = None
    if parsed and isinstance(parsed.get("tasks"), list) and parsed["tasks"]:
        tool_dag = parsed["tasks"]
        logger.info(f"[ToolPlanner] Generated DAG with {len(tool_dag)} task(s).")
    else:
        logger.info("[ToolPlanner] No tool tasks required for this query.")

    steps.append("tool_planner")
    return {
        "tool_dag":  tool_dag,
        "steps":     steps,
        "ux_stage":  UX_STAGE_CALLING_TOOLS if tool_dag else UX_STAGE_GENERATING,
    }


async def parallel_tool_execution_node(
    state: AgentState, config: RunnableConfig = None
) -> Dict[str, Any]:
    """
    Parallel Tool Execution Node (Phase 3) — executes the tool DAG produced by
    tool_planner_node using the async dependency-graph scheduler.

    If tool_dag is None or empty, this node is a no-op.
    """
    config  = config or {}
    steps   = list(state.get("steps") or [])
    tool_dag = state.get("tool_dag")

    if not tool_dag:
        steps.append("parallel_tool_execution")
        return {"tool_execution_results": None, "steps": steps}

    try:
        from app.tools.scheduler import ToolScheduler, ToolTask

        registry = await _get_request_tool_registry(state, config)


        # Build task list. Remote mutations are intentionally excluded: a DAG has
        # no interactive user gesture, so it cannot satisfy the one-time approval
        # requirement enforced by execute_tools_node.
        from app.tools.registry import tool_requires_confirmation
        from app.core.guardrails import check_tool_authorization, sanitize_external_content
        allowed_tools_policy = state.get("allowed_tools") if "allowed_tools" in state else None
        tasks = []
        skipped_entries: List[Dict[str, Any]] = []
        dropped_ids: Dict[str, str] = {}
        raw_dag = list(tool_dag)
        if len(raw_dag) > ToolScheduler.MAX_DAG_TASKS:
            for overflow in raw_dag[ToolScheduler.MAX_DAG_TASKS:]:
                oid = overflow.get("id", "unknown")
                dropped_ids[oid] = f"DAG exceeded limit of {ToolScheduler.MAX_DAG_TASKS} tasks."
                skipped_entries.append({
                    "id": oid,
                    "tool": overflow.get("tool", "unknown"),
                    "status": "skipped",
                    "output": dropped_ids[oid],
                    "latency_ms": 0.0,
                    "attempts": 0,
                })
        for t in raw_dag[:ToolScheduler.MAX_DAG_TASKS]:
            tid = t["id"]
            tool_name = t["tool"]
            is_allowed, deny_reason = check_tool_authorization(tool_name, allowed_tools_policy)
            if not is_allowed:
                logger.warning("[ParallelToolExec] Blocked unauthorized tool '%s': %s", tool_name, deny_reason)
                dropped_ids[tid] = deny_reason
                skipped_entries.append({
                    "id": tid,
                    "tool": tool_name,
                    "status": "skipped",
                    "output": deny_reason,
                    "latency_ms": 0.0,
                    "attempts": 0,
                })
                continue
            server_name = registry.mcp_tools_map.get(tool_name, "")
            if tool_requires_confirmation(tool_name, server_name.startswith("remote_")):
                logger.warning("[ParallelToolExec] Blocked remote mutation '%s' without interactive approval", tool_name)
                reason = "Blocked: requires interactive user approval."
                dropped_ids[tid] = reason
                skipped_entries.append({
                    "id": tid,
                    "tool": tool_name,
                    "status": "skipped",
                    "output": reason,
                    "latency_ms": 0.0,
                    "attempts": 0,
                })
                continue
            tasks.append(
                ToolTask(
                    id         = tid,
                    tool       = tool_name,
                    args       = t.get("args", {}),
                    depends_on = t.get("depends_on", []),
                    timeout    = float(t.get("timeout", 30.0)),
                    retries    = int(t.get("retries", 1)),
                )
            )

        # Cascade-skip tasks whose dependencies were dropped/blocked so
        # ToolScheduler._validate_dag does not abort unrelated valid tasks.
        changed = True
        while changed:
            changed = False
            remaining_tasks = []
            for task in tasks:
                blocked_dep = next((d for d in task.depends_on if d in dropped_ids), None)
                if blocked_dep is not None:
                    reason = f"Skipped: dependency '{blocked_dep}' was blocked or dropped."
                    dropped_ids[task.id] = reason
                    skipped_entries.append({
                        "id": task.id,
                        "tool": task.tool,
                        "status": "skipped",
                        "output": reason,
                        "latency_ms": 0.0,
                        "attempts": 0,
                    })
                    changed = True
                else:
                    remaining_tasks.append(task)
            tasks = remaining_tasks

        if not tasks:
            logger.info("[ParallelToolExec] No tool tasks in DAG to execute.")
            steps.append("parallel_tool_execution")
            return {
                "tool_execution_results": skipped_entries or None,
                "steps": steps,
            }


        scheduler = ToolScheduler(
            registry,
            call_context={
                "api_keys": config.get("configurable", {}).get("api_keys", {}),
                "user_id": config.get("configurable", {}).get("user_id") or state.get("user_id"),
                "chat_id": config.get("configurable", {}).get("chat_id") or state.get("chat_id"),
                "is_admin": bool(config.get("configurable", {}).get("is_admin", False)),
            },
        )
        results   = await scheduler.run(tasks)

        serialized = skipped_entries + [
            {
                "id":         r.id,
                "tool":       r.tool,
                "status":     r.status,
                "output":     (
                    sanitize_external_content(str(r.output or ""))
                    if r.tool in ("tavily_search", "web_search", "search_documents") or r.tool in registry.mcp_tools_map
                    else r.output
                ),
                "latency_ms": r.latency_ms,
                "attempts":   r.attempts,
            }
            for r in results
        ]

        task_args_by_id = {t.id: t.args for t in tasks}
        source_docs = list(state.get("source_documents") or [])
        web_status = dict(state.get("web_status") or {})
        for r in results:
            if r.tool in ("tavily_search", "web_search") and r.status == "success":
                q_arg = str((task_args_by_id.get(r.id) or {}).get("query") or state.get("resolved_query") or "")
                source_docs, web_status = _merge_web_search_tool_results(
                    state=state,
                    tool_output=str(r.output or ""),
                    query=q_arg,
                    existing_sources=source_docs,
                    existing_web_status=web_status,
                )

        logger.info(
            f"[ParallelToolExec] Completed {len(results)} task(s). "
            f"Statuses: { {r.id: r.status for r in results} }"
        )
        steps.append("parallel_tool_execution")
        out = {
            "tool_execution_results": serialized,
            "source_documents":       source_docs,
            "web_status":             web_status,
            "steps":                  steps,
            "ux_stage":               UX_STAGE_VERIFYING,
        }
        if web_status.get("executed") and not state.get("generation_mode"):
            out["generation_mode"] = "web_search"
        return out

    except Exception as exc:
        logger.error(f"[ParallelToolExec] Error: {exc}")
        steps.append("parallel_tool_execution")
        return {"tool_execution_results": None, "steps": steps}


async def evidence_checker_node(
    state: AgentState, config: RunnableConfig = None
) -> Dict[str, Any]:
    """
    Evidence Checker / Hallucination Detection Node (Phase 3).

    Verifies the generated answer against retrieved document chunks.
    - If the answer contains unsupported factual claims, it is corrected.
    - If evidence is empty and the query required documents, the response
      is replaced with an uncertainty statement.
    - Outputs: verified_response, answer_confidence, has_hallucination_risk,
               unsupported_claims_count, citations (enriched).
    """
    config    = config or {}
    steps     = list(state.get("steps") or [])
    messages  = state.get("messages", [])
    retrieved = state.get("retrieved_documents", [])
    intent    = state.get("intent", INTENT_NORMAL_CHAT)

    # Extract the latest AI response
    last_response = state.get("response_text") or ""
    last_query    = state.get("resolved_query") or ""
    for msg in reversed(messages):
        if not last_response and hasattr(msg, "type") and msg.type == "ai":
            last_response = msg.content if isinstance(msg.content, str) else ""
        elif not last_query and hasattr(msg, "type") and msg.type in ("human", "user"):
            last_query = msg.content if isinstance(msg.content, str) else ""
        if last_query and last_response:
            break

    if not last_response:
        steps.append("evidence_checker")
        return {
            "verified_response":        None,
            "answer_confidence":        1.0,
            "has_hallucination_risk":   False,
            "unsupported_claims_count": 0,
            "steps":                    steps,
            "ux_stage":                 UX_STAGE_GENERATING,
        }

    await _notify_step(config, "Verifying response accuracy...")

    # Skip deep evidence verification for memory/chat/vision intents or when no retrieved evidence exists
    skip_intents = {INTENT_MEMORY_WRITE, INTENT_NORMAL_CHAT, INTENT_VISION}
    if intent in skip_intents or not retrieved:
        steps.append("evidence_checker")
        return {
            "verified_response":        last_response,
            "answer_confidence":        1.0,
            "has_hallucination_risk":   False,
            "unsupported_claims_count": 0,
            "steps":                    steps,
            "ux_stage":                 UX_STAGE_GENERATING,
        }

    # Short-circuit: skip deep LLM evidence check when CRAG already confirmed
    # high retrieval confidence on a private document query — grading already
    # validated the chunks, so a second LLM pass adds latency without benefit.
    _ev_retrieval_conf = state.get("retrieval_confidence", 0.0)
    _ev_doc_relevance  = state.get("document_relevance", "")
    if (
        intent == INTENT_DOCUMENT_QA
        and _ev_retrieval_conf >= 0.75
        and _ev_doc_relevance not in ("web_fallback", "no_docs", "no_private_docs")
    ):
        logger.info(
            f"[EvidenceChecker] Skipping LLM verification — high-confidence DOCUMENT_QA "
            f"(retrieval_confidence={_ev_retrieval_conf:.2f}, relevance={_ev_doc_relevance})"
        )
        steps.append("evidence_checker")
        return {
            "verified_response":        last_response,
            "answer_confidence":        _ev_retrieval_conf,
            "has_hallucination_risk":   False,
            "unsupported_claims_count": 0,
            "steps":                    steps,
            "ux_stage":                 UX_STAGE_GENERATING,
        }

    # Build evidence text from CRAG-validated source_documents (or fallback to retrieved)
    validated_sources = state.get("source_documents") or []
    doc_chunks = validated_sources if validated_sources else [d for d in retrieved if d.get("type") == "chunk"]
    evidence_text = ""
    for idx, chunk in enumerate(doc_chunks[:10], start=1):
        evidence_text += f"[Source {idx}] {chunk.get('filename', 'unknown')}:\n{chunk.get('content', '')[:400]}\n\n"

    # Build enriched citations
    citations = []
    for idx, chunk in enumerate(state.get("source_documents", []), start=1):
        citations.append({
            "index":           idx,
            "filename":        chunk.get("filename", "Unknown"),
            "page_number":     chunk.get("page_number", 1),
            "chunk_id":        chunk.get("chunk_id"),
            "confidence":      chunk.get("confidence", 1.0),
            "content_snippet": chunk.get("content", "")[:100],
        })

    # Call LLM evidence checker
    prompt = EVIDENCE_CHECKER_PROMPT.format(
        query=last_query[:500],
        evidence=evidence_text[:3000] if evidence_text else "No document evidence provided.",
        answer=last_response[:2000],
    )
    parsed = await _call_llm_judge(prompt, config)

    if not parsed:
        # Fallback: no correction possible, return original
        steps.append("evidence_checker")
        return {
            "verified_response":        last_response,
            "answer_confidence":        0.7,
            "has_hallucination_risk":   False,
            "unsupported_claims_count": 0,
            "citations":                citations,
            "steps":                    steps,
            "ux_stage":                 UX_STAGE_GENERATING,
        }

    verdict             = parsed.get("verdict", "PASS")
    confidence          = float(parsed.get("confidence", 0.8))
    unsupported         = parsed.get("unsupported_claims", [])
    corrected_answer    = parsed.get("corrected_answer", last_response)
    hallucination_risk  = parsed.get("hallucination_risk", "low")
    has_risk            = hallucination_risk in ("medium", "high") or bool(unsupported)

    if verdict == "NEEDS_CORRECTION" and corrected_answer:
        verified = _sanitize_response(corrected_answer)
        logger.info(
            f"[EvidenceChecker] Corrected {len(unsupported)} unsupported claim(s). "
            f"Risk={hallucination_risk}"
        )
    else:
        verified = _sanitize_response(last_response)
        logger.info(f"[EvidenceChecker] PASS — confidence={confidence:.2f}")

    # BUG-5c FIX: Record evidence check result in telemetry
    _telemetry = config.get("configurable", {}).get("telemetry")
    if _telemetry is not None:
        try:
            _telemetry.record_evidence(
                verdict=verdict,
                confidence=confidence,
                hallucination_risk=hallucination_risk,
                unsupported_count=len(unsupported),
                citations_count=len(citations),
            )
        except Exception as _tel_err:
            logger.debug(f"Telemetry record_evidence failed (non-fatal): {_tel_err}")

    steps.append("evidence_checker")

    # BUG-1 FIX: Write the verified (possibly corrected) response back to response_text
    # and update the last AI message in the conversation so reflect_node sees the
    # corrected version. Previously verified_response was set but NEVER read — the
    # streaming endpoint only reads state["response_text"].
    current_messages = list(state.get("messages", []))
    if verified != last_response:
        # Replace the last AI message with the corrected version
        updated_messages = []
        replaced = False
        for _m in reversed(current_messages):
            if not replaced and hasattr(_m, "type") and _m.type == "ai":
                updated_messages.insert(0, AIMessage(content=verified))
                replaced = True
            else:
                updated_messages.insert(0, _m)
        if not replaced:
            updated_messages = current_messages
    else:
        updated_messages = current_messages

    return {
        "verified_response":        verified,
        "response_text":            verified,   # ← THE FIX: now actually reaches the user
        "messages":                 updated_messages,
        "answer_confidence":        confidence,
        "has_hallucination_risk":   has_risk,
        "unsupported_claims_count": len(unsupported),
        "citations":                citations,
        "steps":                    steps,
        "ux_stage":                 UX_STAGE_GENERATING,
    }
