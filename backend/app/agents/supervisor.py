"""
app/agents/supervisor.py — Supervisor + Planner LangGraph Orchestrator

This is the top-level multi-agent orchestrator. It wraps the existing
single-agent graph with a Supervisor layer that can:

  1. Understand complex intent (Mission Mode)
  2. Decompose into a subtask DAG with agent assignments
  3. Dispatch tasks to specialized sub-agents (fan-out)
  4. Collect and merge results (fan-in)
  5. Run the Critic agent for quality verification
  6. Gate risky actions through HITL (human-in-the-loop)
  7. Synthesize the final response
  8. Persist state via SQLite checkpointer

For simple intents, the Supervisor passes through to the existing
`agent_graph` unchanged (backward-compatible).

Architecture
------------
  START
    │
    ▼
  supervisor_classify             ← Intent + complexity check
    │
    ├─ SIMPLE ──────────────────▶ delegate_to_agent_graph ──▶ END
    │                              (existing Phase 3 graph)
    │
    └─ COMPLEX / MISSION ───────▶ mission_planner
                                       │
                                       ▼
                                  parallel_dispatch   ← asyncio fan-out
                                       │
                                  result_collector
                                       │
                                  critic_verification  ← CriticAgent
                                       │
                                  hitl_gate ?          ← interrupt_before
                                       │
                                  synthesizer
                                       │
                                      END

Checkpointing
-------------
  Uses SqliteSaver so conversation state persists across server restarts.
  Thread ID = user_id:chat_id for per-conversation isolation.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from typing import Any, Dict, List, Optional, Annotated
from typing_extensions import TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import StateGraph, END

from langgraph.checkpoint.sqlite import SqliteSaver

from app.agents.registry import agent_registry, AgentTask, AgentResult
from app.agents.artifacts import artifact_store

logger = logging.getLogger("agents.supervisor")

# ── Import all agents so they self-register ───────────────────────────────────
try:
    import app.agents.code_agent          # noqa: F401
    import app.agents.web_research_agent  # noqa: F401
    import app.agents.critic_agent        # noqa: F401
    import app.agents.document_agent      # noqa: F401
    import app.agents.data_analysis_agent # noqa: F401
    import app.agents.rag_agent           # noqa: F401
    import app.agents.vision_agent        # noqa: F401
except ImportError as e:
    logger.warning(f"[Supervisor] Agent import warning: {e}")


# ─────────────────────────────────────────────────────────────────────────────
#  Supervisor State
# ─────────────────────────────────────────────────────────────────────────────

class MissionState(TypedDict, total=False):
    """Extended state for the Supervisor / Mission graph."""

    # ── Core inputs ───────────────────────────────────────────────────────────
    query: str
    user_id: str
    session_id: str          # = chat_id for conversation persistence
    active_model: str
    api_keys: Dict[str, Any]
    messages: List[Dict]

    # ── Routing ───────────────────────────────────────────────────────────────
    is_mission: bool          # True → use multi-agent path
    force_mission: bool       # Explicit Mission Mode composer selection
    mission_id: str
    mission_goal: str

    # ── Planning ──────────────────────────────────────────────────────────────
    agent_tasks: List[Dict]   # serialized AgentTask list
    selected_agents: List[str]
    plan_reasoning: str

    # ── Execution results ─────────────────────────────────────────────────────
    agent_results: Dict[str, Dict]   # agent_name → AgentResult.to_dict()
    merged_content: str

    # ── Critic ────────────────────────────────────────────────────────────────
    critic_score: float
    critic_passes: bool
    critic_feedback: str

    # ── HITL ──────────────────────────────────────────────────────────────────
    requires_approval: bool
    approval_reason: str
    approval_status: str      # "pending" | "approved" | "rejected"

    # ── Artifacts ─────────────────────────────────────────────────────────────
    artifacts: List[Dict]

    # ── Retry / quality loop ───────────────────────────────────────────────────
    retry_count: int             # how many critic-retry cycles have run
    critic_retry_hint: str       # feedback injected back into planner on retry

    # ── Final output ──────────────────────────────────────────────────────────
    final_response: str
    sources: List[Dict]

    # ── Trace ─────────────────────────────────────────────────────────────────
    supervisor_trace: List[Dict]   # [{node, status, duration_ms, ...}]


# ─────────────────────────────────────────────────────────────────────────────
#  Planner prompt
# ─────────────────────────────────────────────────────────────────────────────

PLANNER_SYSTEM = """You are an expert multi-agent orchestration planner for a production AI workspace.

Your job: Analyze the user's request and decide the optimal execution strategy.

## Decision Rules

**Use SIMPLE (is_mission=false) when:**
- Conversational: greetings, clarifications, opinions, follow-ups
- Factual one-liners answerable from LLM knowledge (< 2 sentences)
- Single-step tasks: translate X, summarize this text, fix this bug

**Use MISSION (is_mission=true) when:**
- Requires external data: "research", "find current", "latest news about"
- Multi-step: "research AND write", "analyze AND generate report"
- Document/artifact creation: "create a presentation", "write a full report"
- Code + explanation together: "build X and explain how it works"
- Data analysis: "analyze this dataset and find insights"
- Multiple domains: needs web search + code + document generation together

## Available Agents
{agents_desc}

## Agent Selection Rules
- web_research: ALWAYS use for anything needing current/external information
- rag: use when user asks about uploaded documents / their knowledge base
- code: use for any coding, scripting, implementation requests
- data_analysis: use for CSV/data files, statistics, charts, pattern finding
- document: use when output should be a formatted PPTX, DOCX, or PDF
- vision: ONLY use when an image is explicitly provided
- critic: DO NOT include in tasks — it runs automatically after all others

## Output Format
Respond ONLY with valid JSON (no markdown fences):
{{
  "is_mission": true,
  "reason": "Needs web research for current data + code implementation",
  "selected_agents": ["web_research", "code"],
  "tasks": [
    {{
      "agent": "web_research",
      "query": "Specific focused sub-query for this agent — NOT the full user query",
      "priority": 1
    }},
    {{
      "agent": "code",
      "query": "Specific coding task description — what exactly to implement",
      "priority": 2
    }}
  ]
}}

{retry_hint}"""


def _forced_agent_specs(query: str) -> List[Dict[str, Any]]:
    """Choose deterministic specialists when Mission Mode was explicitly requested.

    The planner remains useful for decomposing broad work, but a weak/simple
    planner response must not discard an explicit artifact or specialist task.
    """
    text = query.lower()
    specs: List[Dict[str, Any]] = []
    asks_for_artifact = bool(re.search(
        r"\b(create|make|generate|build|produce|export|downloadable|prepare)\b.{0,100}\b"
        r"(presentation|powerpoint|pptx|slide deck|slides?|word document|docx|report)\b|"
        r"\b(presentation|powerpoint|pptx|slide deck|slides?|word document|docx|report)\b.{0,100}\b"
        r"(create|make|generate|build|produce|export|downloadable|prepare)\b",
        text,
    ))
    if asks_for_artifact:
        is_presentation = bool(re.search(r"\b(powerpoint|pptx|presentation|slide deck|slides?)\b", text))
        doc_type = "pptx" if is_presentation else "docx"
        specs.append({"agent": "document", "query": query, "doc_type": doc_type})

    asks_for_research = bool(re.search(
        r"\b(research|latest|current|up.to.date|find sources|cite sources|web search)\b",
        text,
    ))
    if asks_for_research:
        specs.append({"agent": "web_research", "query": query})

    if not specs and re.search(r"\b(implement|write|create|debug|refactor)\b.{0,80}\b(code|script|api|function|program)\b", text):
        specs.append({"agent": "code", "query": query})
    if not specs and re.search(r"\b(csv|spreadsheet|dataset|data analysis|statistics|chart)\b", text):
        specs.append({"agent": "data_analysis", "query": query})
    if not specs and re.search(
        r"\b(knowledge base|uploaded documents?|my documents|my files|workspace files|internal documents)\b",
        text,
    ):
        specs.append({"agent": "rag", "query": query})

    # Mission Mode is opt-in. For a substantial comparison or step-based
    # deliverable that has no narrower specialist match, route it to the
    # research agent instead of silently switching back to ordinary chat.
    if not specs and len(text) >= 55 and re.search(
        r"\b(compare|comparison|step.by.step|\d+[- ]step|plan|checklist|trade.offs)\b",
        text,
    ):
        specs.append({"agent": "web_research", "query": query})

    return [spec for spec in specs if spec["agent"] in agent_registry.list_agents()]


# ─────────────────────────────────────────────────────────────────────────────
#  Node: Supervisor Classify
# ─────────────────────────────────────────────────────────────────────────────

async def supervisor_classify_node(state: MissionState, config: RunnableConfig) -> Dict:
    """Classify whether the query needs Mission Mode or simple pass-through."""
    t0 = time.perf_counter()
    query       = state.get("query", "")
    from app.core.config import settings
    model       = state.get("active_model", settings.GEMINI_MODEL)
    api_keys    = state.get("api_keys", {})
    retry_hint  = state.get("critic_retry_hint", "")

    trace = list(state.get("supervisor_trace") or [])

    # Resolve explicit Mission Mode requests deterministically before invoking
    # the LLM planner. This avoids paying for a classification call that the
    # user's opt-in has already answered and prevents simple misclassifications.
    forced_specs = _forced_agent_specs(query) if state.get("force_mission") else []
    if forced_specs:
        if retry_hint:
            for spec in forced_specs:
                spec["query"] = (
                    f"{spec['query']}\n\nAddress this quality-review feedback in the retry: "
                    f"{retry_hint[:1200]}"
                )
        plan: Dict[str, Any] = {
            "is_mission": True,
            "reason": "Mission Mode selected specialist execution for: " +
                      ", ".join(spec["agent"] for spec in forced_specs),
            "selected_agents": [spec["agent"] for spec in forced_specs],
            "tasks": [
                {"agent": spec["agent"], "query": spec["query"],
                 "doc_type": spec.get("doc_type"), "priority": index + 1}
                for index, spec in enumerate(forced_specs)
            ],
        }
    else:
        plan = {}

    agents_desc = json.dumps(agent_registry.describe_all(), indent=2)

    # On retry, inject critic feedback into planner so it re-plans better
    retry_section = ""
    if retry_hint:
        retry_section = (
            f"\n\n## RETRY INSTRUCTION\nThe previous agent run was rejected by the Critic "
            f"for the following reason:\n{retry_hint}\n"
            f"Please select different or additional agents to address this gap."
        )

    planner_prompt = PLANNER_SYSTEM.format(
        agents_desc=agents_desc,
        retry_hint=retry_section,
    )

    if not forced_specs:
        try:
            from app.agents.node_helpers import call_llm_json
            plan = await call_llm_json(
                prompt=f"User query:\n{query}",
                model=model,
                api_keys=api_keys,
                system=planner_prompt,
                temperature=0.0,
            )
        except Exception as exc:
            logger.warning(f"[Supervisor] Classify failed: {exc} — defaulting to simple")
            plan = {"is_mission": False, "reason": str(exc), "selected_agents": [], "tasks": []}

    is_mission     = bool(plan.get("is_mission", False))
    selected       = plan.get("selected_agents", [])
    tasks_raw      = plan.get("tasks", [])
    plan_reasoning = plan.get("reason", "")

    # Build AgentTask list
    agent_tasks = []
    for raw in tasks_raw:
        agent_name = raw.get("agent", "")
        if agent_name and agent_name in agent_registry.list_agents():
            task = AgentTask(
                id=str(uuid.uuid4())[:8],
                agent_name=agent_name,
                input={
                    "query":       raw.get("query", query),
                    "user_id":     state.get("user_id", "anon"),
                    "session_id":  state.get("session_id", "default"),
                    "active_model": model,
                    "api_keys":    api_keys,
                    "messages":    state.get("messages", []),
                    **({"doc_type": raw["doc_type"]} if raw.get("doc_type") else {}),
                },
                metadata={"priority": raw.get("priority", 1)},
                max_retries=max(0, int(getattr(settings, "MISSION_AGENT_MAX_RETRIES", 1))),
            )
            agent_tasks.append(task.to_dict())

    duration_ms = round((time.perf_counter() - t0) * 1000, 2)
    trace.append({
        "node": "supervisor_classify",
        "status": "DONE",
        "is_mission": is_mission,
        "agents_selected": selected,
        "duration_ms": duration_ms,
    })

    logger.info(
        f"[Supervisor] is_mission={is_mission} agents={selected} "
        f"tasks={len(agent_tasks)} reason={plan_reasoning!r:.80}"
    )

    return {
        "is_mission":       is_mission,
        "mission_id":       str(uuid.uuid4()) if is_mission else "",
        "mission_goal":     query if is_mission else "",
        "selected_agents":  selected,
        "agent_tasks":      agent_tasks,
        "plan_reasoning":   plan_reasoning,
        "supervisor_trace": trace,
    }


# ─────────────────────────────────────────────────────────────────────────────
#  Node: Parallel Dispatch
# ─────────────────────────────────────────────────────────────────────────────

async def parallel_dispatch_node(state: MissionState, config: RunnableConfig) -> Dict:
    """Fan-out: run agent tasks concurrently with bounded parallelism, timeout, and retries."""
    from app.core.config import settings

    t0 = time.perf_counter()
    agent_tasks = state.get("agent_tasks", [])
    trace = list(state.get("supervisor_trace") or [])

    if not agent_tasks:
        trace.append({"node": "parallel_dispatch", "status": "SKIPPED", "reason": "No tasks"})
        return {"supervisor_trace": trace, "agent_results": {}}

    agent_timeout = max(0.05, float(getattr(settings, "MISSION_AGENT_TIMEOUT_SECONDS", 60.0)))
    default_max_retries = max(0, int(getattr(settings, "MISSION_AGENT_MAX_RETRIES", 1)))
    max_parallel = max(1, int(getattr(settings, "MISSION_MAX_PARALLEL_AGENTS", 5)))
    sem = asyncio.Semaphore(max_parallel)

    async def run_one_task(task_dict: Dict) -> tuple[str, Dict]:
        task = AgentTask(**{
            k: v for k, v in task_dict.items()
            if k in AgentTask.__dataclass_fields__
        })
        agent_name = task.agent_name
        raw_retries = task_dict.get("max_retries")
        effective_retries = default_max_retries if raw_retries is None else raw_retries
        max_retries = max(0, min(int(effective_retries), 3))
        attempts = 0
        last_error = ""
        timed_out = False

        async with sem:
            task.mark_started()
            try:
                agent = agent_registry.get(agent_name)
            except Exception as exc:
                task.mark_failed(str(exc))
                logger.error(f"[Supervisor] ✗ Agent '{agent_name}' unavailable: {exc}")
                return agent_name, AgentResult(
                    agent_name=agent_name,
                    success=False,
                    error=str(exc),
                    metadata={"attempts": 0, "timed_out": False},
                ).to_dict()

            while attempts <= max_retries:
                attempts += 1
                task.retries = attempts - 1
                try:
                    result: AgentResult = await asyncio.wait_for(
                        agent.run(task.input),
                        timeout=agent_timeout,
                    )
                    res_dict = result.to_dict()
                    meta = dict(res_dict.get("metadata") or {})
                    meta.setdefault("attempts", attempts)
                    meta.setdefault("timed_out", False)
                    res_dict["metadata"] = meta
                    task.mark_done(res_dict)
                    logger.info(
                        f"[Supervisor] ✓ Agent '{agent_name}' done in {task.duration_ms:.0f}ms "
                        f"(attempt {attempts})"
                    )
                    return agent_name, res_dict
                except asyncio.TimeoutError:
                    timed_out = True
                    last_error = f"Agent '{agent_name}' timed out after {agent_timeout}s"
                    logger.warning(f"[Supervisor] ⏱ {last_error}")
                    break
                except Exception as exc:
                    last_error = str(exc)
                    logger.warning(
                        f"[Supervisor] ✗ Agent '{agent_name}' attempt {attempts} failed: {exc}"
                    )
                    if attempts > max_retries:
                        break
                    await asyncio.sleep(0.5 * attempts)

        task.mark_failed(last_error)
        return agent_name, AgentResult(
            agent_name=agent_name,
            success=False,
            error=last_error,
            metadata={"attempts": attempts, "timed_out": timed_out},
        ).to_dict()

    # Execute all tasks concurrently (bounded by semaphore)
    coros = [run_one_task(t) for t in agent_tasks]
    pairs = await asyncio.gather(*coros, return_exceptions=False)
    agent_results: Dict[str, Dict] = {}
    for name, res in pairs:
        if name not in agent_results:
            agent_results[name] = res
            continue
        # Merge duplicate agent_name task outputs instead of silently overwriting
        prev = dict(agent_results[name])
        prev_content = (prev.get("content") or "").strip()
        new_content = (res.get("content") or "").strip()
        if prev_content and new_content:
            prev["content"] = f"{prev_content}\n\n{new_content}"
        elif new_content:
            prev["content"] = new_content
        prev["sources"] = list(prev.get("sources") or []) + list(res.get("sources") or [])
        prev["artifacts"] = list(prev.get("artifacts") or []) + list(res.get("artifacts") or [])
        prev["success"] = bool(prev.get("success", False)) and bool(res.get("success", False))
        if res.get("error"):
            prev["error"] = "; ".join(x for x in (prev.get("error"), res.get("error")) if x)
        prev_meta = dict(prev.get("metadata") or {})
        new_meta = dict(res.get("metadata") or {})
        if prev_meta.get("requires_approval") or new_meta.get("requires_approval"):
            prev_meta["requires_approval"] = True
            reasons = [r for r in (prev_meta.get("approval_reason"), new_meta.get("approval_reason")) if r]
            if reasons:
                prev_meta["approval_reason"] = "; ".join(dict.fromkeys(reasons))
        prev_meta["attempts"] = int(prev_meta.get("attempts", 0) or 0) + int(new_meta.get("attempts", 0) or 0)
        prev_meta["timed_out"] = bool(prev_meta.get("timed_out", False)) or bool(new_meta.get("timed_out", False))
        prev["metadata"] = prev_meta
        agent_results[name] = prev

    # Collect all artifacts from results
    all_artifacts: List[Dict] = []
    for result_dict in agent_results.values():
        all_artifacts.extend(result_dict.get("artifacts", []))

    duration_ms = round((time.perf_counter() - t0) * 1000, 2)
    trace.append({
        "node":          "parallel_dispatch",
        "status":        "DONE",
        "agents_run":    list(agent_results.keys()),
        "agent_metrics": {
            name: {
                "success": bool(res.get("success", False)),
                "attempts": (res.get("metadata") or {}).get("attempts", 1),
                "timed_out": bool((res.get("metadata") or {}).get("timed_out", False)),
            }
            for name, res in agent_results.items()
        },
        "duration_ms":   duration_ms,
    })

    return {
        "agent_results":    agent_results,
        "artifacts":        all_artifacts,
        "supervisor_trace": trace,
    }


# ─────────────────────────────────────────────────────────────────────────────
#  Node: Result Collector + Merger
# ─────────────────────────────────────────────────────────────────────────────

async def result_collector_node(state: MissionState, config: RunnableConfig) -> Dict:
    """Merge outputs from all agents into a unified context block."""
    t0 = time.perf_counter()
    agent_results = state.get("agent_results", {})
    trace = list(state.get("supervisor_trace") or [])

    all_content_parts: List[str] = []
    all_sources: List[Dict] = []
    requires_approval = False
    approval_reasons: List[str] = []

    for agent_name, result in agent_results.items():
        content = result.get("content", "")
        if content:
            all_content_parts.append(f"### {agent_name.replace('_', ' ').title()} Agent\n\n{content}")

        # Collect sources
        all_sources.extend(result.get("sources", []))

        # Check HITL requirements
        meta = result.get("metadata", {})
        if meta.get("requires_approval"):
            requires_approval = True
            reason_text = meta.get("approval_reason", "Approval needed")
            if reason_text and reason_text not in approval_reasons:
                approval_reasons.append(reason_text)

    approval_reason = "; ".join(approval_reasons)

    merged_content = "\n\n---\n\n".join(all_content_parts)

    duration_ms = round((time.perf_counter() - t0) * 1000, 2)
    trace.append({
        "node":             "result_collector",
        "status":           "DONE",
        "content_agents":   len(all_content_parts),
        "sources_collected": len(all_sources),
        "requires_approval": requires_approval,
        "duration_ms":      duration_ms,
    })

    return {
        "merged_content":   merged_content,
        "sources":          all_sources,
        "requires_approval": requires_approval,
        "approval_reason":  approval_reason,
        "supervisor_trace": trace,
    }


# ─────────────────────────────────────────────────────────────────────────────
#  Node: Critic Verification
# ─────────────────────────────────────────────────────────────────────────────

async def critic_verification_node(state: MissionState, config: RunnableConfig) -> Dict:
    """Run CriticAgent on the merged output."""
    t0 = time.perf_counter()
    merged  = state.get("merged_content", "")
    sources = state.get("sources", [])
    query   = state.get("query", "")
    from app.core.config import settings
    model   = state.get("active_model", settings.GEMINI_MODEL)
    api_keys = state.get("api_keys", {})
    trace   = list(state.get("supervisor_trace") or [])

    critic_score   = 0.8
    critic_passes  = True
    critic_feedback = ""

    try:
        critic_agent = agent_registry.get("critic")
        result = await critic_agent.run({
            "response":    merged,
            "sources":     sources,
            "query":       query,
            "active_model": model,
            "api_keys":    api_keys,
        })
        critic_score   = result.metadata.get("quality_score", 0.8)
        critic_passes  = result.metadata.get("passes", True)
        critic_feedback = result.content
    except Exception as exc:
        logger.warning(f"[Supervisor] Critic failed (non-fatal): {exc}")

    duration_ms = round((time.perf_counter() - t0) * 1000, 2)
    trace.append({
        "node":         "critic_verification",
        "status":       "DONE",
        "score":        critic_score,
        "passes":       critic_passes,
        "duration_ms":  duration_ms,
    })

    current_retries = int(state.get("retry_count", 0))

    return {
        "critic_score":      critic_score,
        "critic_passes":     critic_passes,
        "critic_feedback":   critic_feedback,
        "retry_count":       current_retries + (0 if critic_passes else 1),
        "critic_retry_hint": critic_feedback if not critic_passes else "",
        "supervisor_trace":  trace,
    }


# ─────────────────────────────────────────────────────────────────────────────
#  Node: Synthesizer (Final Response)
# ─────────────────────────────────────────────────────────────────────────────

async def synthesizer_node(state: MissionState, config: RunnableConfig) -> Dict:
    """Synthesize the final unified response from all agent outputs."""
    t0 = time.perf_counter()
    merged   = state.get("merged_content", "")
    query    = state.get("query", "")
    from app.core.config import settings
    model    = state.get("active_model", settings.GEMINI_MODEL)
    api_keys = state.get("api_keys", {})
    critic_feedback = state.get("critic_feedback", "")
    trace = list(state.get("supervisor_trace") or [])

    final_response = merged  # fallback

    try:
        from app.agents.node_helpers import call_llm_simple
        synth_prompt = (
            f"You are a synthesis agent. Combine the following multi-agent research "
            f"results into a single coherent, well-structured response to this query:\n\n"
            f"**Query:** {query}\n\n"
            f"**Multi-Agent Results:**\n{merged[:6000]}\n\n"
        )
        if critic_feedback:
            synth_prompt += f"**Critic Feedback to address:**\n{critic_feedback}\n\n"
        synth_prompt += (
            "Write a comprehensive, well-organized final response. "
            "Use Markdown formatting. Preserve all citations and code blocks."
        )

        final_response = await call_llm_simple(
            prompt=synth_prompt,
            model=model,
            api_keys=api_keys,
            system="You are a professional synthesis agent. Produce clean, well-structured Markdown.",
            temperature=0.3,
            max_tokens=6000,
        )
    except Exception as exc:
        logger.warning(f"[Supervisor] Synthesis LLM failed: {exc}, using merged output")

    try:
        from app.agent.nodes import _sanitize_response
        final_response = _sanitize_response(final_response)
    except Exception:
        from app.core.guardrails import redact_sensitive_output
        final_response = redact_sensitive_output(final_response)

    duration_ms = round((time.perf_counter() - t0) * 1000, 2)
    trace.append({
        "node":        "synthesizer",
        "status":      "DONE",
        "duration_ms": duration_ms,
    })

    return {
        "final_response": final_response,
        "artifacts": list(state.get("artifacts") or []),
        "supervisor_trace": trace,
    }


async def hitl_gate_node(state: MissionState, config: RunnableConfig) -> Dict:
    """Record human-in-the-loop gate resolution before synthesis resumes."""
    trace = list(state.get("supervisor_trace") or [])
    status = state.get("approval_status", "approved")
    trace.append({
        "node": "hitl_gate",
        "status": "DONE" if status == "approved" else "REJECTED",
        "approval_status": status,
        "reason": state.get("approval_reason", ""),
    })
    return {
        "approval_status": status,
        "supervisor_trace": trace,
    }


# ─────────────────────────────────────────────────────────────────────────────
#  Node: Delegate to existing Agent Graph (simple path)
# ─────────────────────────────────────────────────────────────────────────────

async def delegate_to_agent_graph_node(state: MissionState, config: RunnableConfig) -> Dict:
    """
    Pass-through to the existing Phase 3 agent graph for simple queries.
    This preserves full backward compatibility with all existing functionality.
    """
    trace = list(state.get("supervisor_trace") or [])
    trace.append({"node": "delegate_to_agent_graph", "status": "DELEGATED"})
    # The existing graph will be invoked by the API layer if is_mission=False
    return {
        "final_response": "",   # Signal to API: use existing graph
        "supervisor_trace": trace,
    }


# ─────────────────────────────────────────────────────────────────────────────
#  Conditional routing
# ─────────────────────────────────────────────────────────────────────────────

def route_after_classify(state: MissionState) -> str:
    if state.get("is_mission", False) and state.get("agent_tasks"):
        return "parallel_dispatch"
    if int(state.get("retry_count", 0) or 0) > 0 and state.get("merged_content"):
        logger.warning("[Supervisor] Re-plan returned no mission tasks; synthesizing prior merged content")
        return "synthesizer"
    return "delegate"


MAX_CRITIC_RETRIES = 2   # max re-plan cycles before accepting output anyway
CRITIC_PASS_THRESHOLD = 0.65  # score below this triggers a retry


def route_after_critic(state: MissionState) -> str:
    """
    After critic_verification, decide what to do:
      1. HITL rejected → END
      2. HITL needed (unapproved) → hitl_gate (paused by interrupt_before when checkpointed)
      3. Critic failed + retries left → supervisor_classify (re-plan with feedback)
      4. Otherwise → synthesizer (produce final response)
    """
    if state.get("requires_approval"):
        approval_status = state.get("approval_status")
        if approval_status == "rejected":
            return END
        if approval_status != "approved":
            return "hitl_gate"

    # Critic retry: low score and we haven't hit the limit (retry_count was
    # incremented in critic_verification_node, so <= grants MAX_CRITIC_RETRIES retries).
    score     = float(state.get("critic_score", 1.0))
    passes    = bool(state.get("critic_passes", True))
    retries   = int(state.get("retry_count", 0))

    if not passes and score < CRITIC_PASS_THRESHOLD and retries <= MAX_CRITIC_RETRIES:
        logger.info(
            f"[Supervisor] Critic retry #{retries} triggered "
            f"(score={score:.2f} < {CRITIC_PASS_THRESHOLD})"
        )
        return "supervisor_classify"

    # Proceed to synthesis
    return "synthesizer"


# ─────────────────────────────────────────────────────────────────────────────
#  Build Supervisor Graph
# ─────────────────────────────────────────────────────────────────────────────

def build_supervisor_graph(checkpointer=None):
    """
    Build and compile the Supervisor LangGraph with critic retry loop
    and conditional HITL interruption (only when approval is required).

    Graph flow:
      supervisor_classify → parallel_dispatch → result_collector
        → critic_verification:
            - score OK / max retries → synthesizer → END
            - score low & retries left → supervisor_classify (re-plan)
            - requires HITL → hitl_gate (interrupt_before) → synthesizer → END
    """
    workflow = StateGraph(MissionState)

    workflow.add_node("supervisor_classify", supervisor_classify_node)
    workflow.add_node("parallel_dispatch",   parallel_dispatch_node)
    workflow.add_node("result_collector",    result_collector_node)
    workflow.add_node("critic_verification", critic_verification_node)
    workflow.add_node("hitl_gate",           hitl_gate_node)
    workflow.add_node("synthesizer",         synthesizer_node)
    workflow.add_node("delegate",            delegate_to_agent_graph_node)

    workflow.set_entry_point("supervisor_classify")

    workflow.add_conditional_edges(
        "supervisor_classify",
        route_after_classify,
        {
            "parallel_dispatch": "parallel_dispatch",
            "synthesizer":       "synthesizer",
            "delegate":          "delegate",
        },
    )

    workflow.add_edge("parallel_dispatch", "result_collector")
    workflow.add_edge("result_collector",  "critic_verification")

    # Critic gate: retry re-plan, conditional HITL pause, or proceed to synthesizer
    workflow.add_conditional_edges(
        "critic_verification",
        route_after_critic,
        {
            "supervisor_classify": "supervisor_classify",
            "hitl_gate":           "hitl_gate",
            "synthesizer":         "synthesizer",
            END:                   END,
        },
    )

    workflow.add_edge("hitl_gate",   "synthesizer")
    workflow.add_edge("synthesizer", END)
    workflow.add_edge("delegate",    END)

    compile_kwargs: Dict[str, Any] = {}
    if checkpointer:
        compile_kwargs["checkpointer"]     = checkpointer
        compile_kwargs["interrupt_before"] = ["hitl_gate"]

    return workflow.compile(**compile_kwargs)



# ─────────────────────────────────────────────────────────────────────────────
#  Module-level singleton with persistent SQLite checkpointer
# ─────────────────────────────────────────────────────────────────────────────

import os
from pathlib import Path

_CHECKPOINT_DB = os.getenv(
    "AGENT_CHECKPOINT_DB",
    str(Path("data") / "agent_checkpoints.db")
)

def _create_supervisor() -> Any:
    """
    Build the supervisor graph with the best available checkpointer.

    langgraph-checkpoint-sqlite v3.x requires AsyncSqliteSaver to be
    entered as an async context manager inside a running event loop, so
    it cannot be used at module import time.  We compile the graph with
    InMemorySaver here (still gives per-conversation isolation) and the
    job queue passes a fresh AsyncSqliteSaver context at execution time
    when a real event loop is available.
    """
    try:
        from langgraph.checkpoint.memory import MemorySaver
        Path(_CHECKPOINT_DB).parent.mkdir(parents=True, exist_ok=True)
        memory = MemorySaver()
        graph  = build_supervisor_graph(checkpointer=memory)
        logger.info("[Supervisor] Compiled with MemorySaver (per-process persistence).")
        return graph
    except Exception as exc:
        logger.warning(f"[Supervisor] MemorySaver unavailable ({exc}), compiling stateless.")
        return build_supervisor_graph(checkpointer=None)


supervisor_graph = _create_supervisor()


async def get_supervisor_with_sqlite():
    """
    Return a supervisor graph compiled with the async SQLite checkpointer.
    Call inside an async context (e.g. from the job queue worker).
    Yields the graph so it can be used as an async context manager.
    """
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    Path(_CHECKPOINT_DB).parent.mkdir(parents=True, exist_ok=True)
    async with AsyncSqliteSaver.from_conn_string(_CHECKPOINT_DB) as saver:
        graph = build_supervisor_graph(checkpointer=saver)
        yield graph

