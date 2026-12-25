"""
Tests for agent harnessing:
  1. Supervisor normal mission runs straight through synthesizer with a checkpointer.
  2. Supervisor risky mission pauses at hitl_gate, registers HITL, and resumes on approve/reject.
  3. Parallel dispatch enforces per-agent timeout, bounded concurrency, and retries.
  4. Synthesizer sanitizes secrets and internal tool names.
  5. Single-agent graph tracks tool_cycle_count & reflection_count independently,
     honors budget_exceeded, and applies default recursion_limit.
  6. ToolScheduler enforces MAX_DAG_TASKS and MAX_CONCURRENCY.
  7. JobQueue pauses on HITL, resumes on approve/reject, and times out stalled missions.
  8. Benchmark harness aligns with live /api/v1/chats SSE contract.
"""
from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.agent.graph import (
    _wrap_compiled_graph,
    route_after_generation,
    route_after_reflection,
)
from app.agents.job_queue import Job, JobQueue
from app.agents.registry import AgentResult, BaseAgent, agent_registry
from app.agents.supervisor import (
    build_supervisor_graph,
    parallel_dispatch_node,
    route_after_critic,
    synthesizer_node,
)
from app.core.config import settings
from app.tools.scheduler import ToolScheduler, ToolTask


class TestSingleAgentHarness:
    def test_tool_and_reflection_counters_are_independent(self):
        # After 1 tool cycle, iteration_count may be 1 or 2, yet reflection_count is 0.
        state_after_tool = {
            "intent": "COMPLEX",
            "tool_calls": [],
            "steps": [],
            "iteration_count": 2,
            "tool_cycle_count": 1,
            "reflection_count": 0,
            "reflection_passed": False,
            "budget_exceeded": False,
        }
        assert route_after_reflection(state_after_tool) == "generate_response"

        # Once reflection_count exceeds limit, stop.
        state_reflection_done = {**state_after_tool, "reflection_count": 2}
        assert route_after_reflection(state_reflection_done) == "__end__"

        # Budget exceeded immediately halts both loops.
        state_over_budget = {
            **state_after_tool,
            "tool_calls": [{"name": "calculate", "args": {"expression": "1+1"}}],
            "budget_exceeded": True,
        }
        assert route_after_generation(state_over_budget) == "evidence_checker"
        assert route_after_reflection(state_over_budget) == "__end__"

    def test_wrap_compiled_graph_sets_default_recursion_limit(self):
        captured = {}

        class FakeCompiled:
            async def ainvoke(self, inp, config=None, **kwargs):
                captured["config"] = config
                return {"ok": True}

            def invoke(self, inp, config=None, **kwargs):
                captured["config"] = config
                return {"ok": True}

        wrapped = _wrap_compiled_graph(FakeCompiled())
        asyncio.run(wrapped.ainvoke({}, {"configurable": {"chat_id": "c1"}}))
        assert captured["config"]["configurable"]["thread_id"] == "c1"
        assert captured["config"]["recursion_limit"] == settings.AGENT_RECURSION_LIMIT


class TestToolSchedulerBounds:
    @pytest.mark.anyio
    async def test_rejects_oversized_dag(self):
        registry = MagicMock()
        scheduler = ToolScheduler(registry)
        tasks = [
            ToolTask(id=f"t{i}", tool="calculate", args={"expression": "1+1"})
            for i in range(ToolScheduler.MAX_DAG_TASKS + 1)
        ]
        with pytest.raises(ValueError, match="exceeding limit"):
            await scheduler.run(tasks)

    @pytest.mark.anyio
    async def test_enforces_max_concurrency(self):
        active = 0
        peak = 0

        async def tracked_tool(_name, _args):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.03)
            active -= 1
            return "ok"

        registry = MagicMock()
        registry.call_tool = AsyncMock(side_effect=tracked_tool)
        scheduler = ToolScheduler(registry, max_concurrency=2)
        tasks = [ToolTask(id=f"t{i}", tool="t", args={}) for i in range(5)]
        results = await scheduler.run(tasks)
        assert all(r.status == "success" for r in results)
        assert peak <= 2


class TestSupervisorHITLAndDispatch:
    @pytest.mark.anyio
    async def test_normal_mission_reaches_synthesizer_with_checkpointer(self):
        config = {"configurable": {"thread_id": "normal-mission-1"}}

        async def fake_classify(state, cfg=None):
            return {
                "is_mission": True,
                "selected_agents": ["web_research"],
                "agent_tasks": [{"id": "1", "agent_name": "web_research", "input": {"query": "q"}}],
                "plan_reasoning": "test",
                "supervisor_trace": [],
            }

        async def fake_dispatch(state, cfg=None):
            return {
                "agent_results": {"web_research": {"success": True, "content": "Fact A", "sources": [], "artifacts": [], "metadata": {}}},
                "artifacts": [{"id": "art-1", "filename": "report.md"}],
                "supervisor_trace": state.get("supervisor_trace", []),
            }

        async def fake_critic(state, cfg=None):
            return {
                "critic_score": 0.9,
                "critic_passes": True,
                "critic_feedback": "Good",
                "retry_count": 0,
                "critic_retry_hint": "",
                "supervisor_trace": state.get("supervisor_trace", []),
            }

        async def fake_synth(state, cfg=None):
            return {
                "final_response": "Synthesized Fact A",
                "artifacts": state.get("artifacts", []),
                "supervisor_trace": state.get("supervisor_trace", []),
            }

        with patch("app.agents.supervisor.supervisor_classify_node", side_effect=fake_classify), \
             patch("app.agents.supervisor.parallel_dispatch_node", side_effect=fake_dispatch), \
             patch("app.agents.supervisor.critic_verification_node", side_effect=fake_critic), \
             patch("app.agents.supervisor.synthesizer_node", side_effect=fake_synth):
            g = build_supervisor_graph(checkpointer=MemorySaver())
            final = await g.ainvoke({"query": "test", "messages": [], "supervisor_trace": []}, config)

        assert final["final_response"] == "Synthesized Fact A"
        snap = await g.aget_state(config)
        assert not snap.next

    @pytest.mark.anyio
    async def test_risky_mission_pauses_at_hitl_gate_and_resumes_on_approve(self):
        async def fake_classify(state, cfg=None):
            return {
                "is_mission": True,
                "selected_agents": ["code"],
                "agent_tasks": [{"id": "1", "agent_name": "code", "input": {"query": "danger"}}],
                "plan_reasoning": "test",
                "supervisor_trace": [],
            }

        async def fake_dispatch(state, cfg=None):
            return {
                "agent_results": {
                    "code": {
                        "success": True,
                        "content": "code block",
                        "sources": [],
                        "artifacts": [],
                        "metadata": {"requires_approval": True, "approval_reason": "Uses subprocess"},
                    }
                },
                "artifacts": [],
                "supervisor_trace": state.get("supervisor_trace", []),
            }

        async def fake_critic(state, cfg=None):
            return {
                "critic_score": 0.9,
                "critic_passes": True,
                "critic_feedback": "Needs approval",
                "retry_count": 0,
                "supervisor_trace": state.get("supervisor_trace", []),
            }

        with patch("app.agents.supervisor.supervisor_classify_node", side_effect=fake_classify), \
             patch("app.agents.supervisor.parallel_dispatch_node", side_effect=fake_dispatch), \
             patch("app.agents.supervisor.critic_verification_node", side_effect=fake_critic), \
             patch("app.agents.node_helpers.call_llm_simple", new=AsyncMock(return_value="Final approved output")):
            g = build_supervisor_graph(checkpointer=MemorySaver())
            cfg = {"configurable": {"thread_id": "risky-1"}}
            await g.ainvoke({"query": "run script", "messages": [], "supervisor_trace": []}, cfg)

            paused_snap = await g.aget_state(cfg)
            assert "hitl_gate" in paused_snap.next

            await g.aupdate_state(cfg, {"approval_status": "approved"})
            resumed = await g.ainvoke(None, cfg)
            assert resumed["final_response"] == "Final approved output"
            assert resumed["approval_status"] == "approved"

    def test_route_after_critic_handles_reject_pause_and_retries(self):
        assert route_after_critic({"requires_approval": True, "approval_status": "rejected"}) == "__end__"
        assert route_after_critic({"requires_approval": True, "approval_status": "pending"}) == "hitl_gate"
        assert route_after_critic({"requires_approval": False, "critic_passes": False, "critic_score": 0.4, "retry_count": 2}) == "supervisor_classify"
        assert route_after_critic({"requires_approval": False, "critic_passes": False, "critic_score": 0.4, "retry_count": 3}) == "synthesizer"

    @pytest.mark.anyio
    async def test_parallel_dispatch_retries_and_times_out(self, monkeypatch):
        attempts = {"flaky": 0}

        class FlakyAgent(BaseAgent):
            name = "_test_flaky"
            description = "flaky"

            async def run(self, task_input, config=None):
                attempts["flaky"] += 1
                if attempts["flaky"] == 1:
                    raise RuntimeError("transient error")
                return AgentResult(agent_name=self.name, success=True, content="recovered")

        class SlowAgent(BaseAgent):
            name = "_test_slow"
            description = "slow"

            async def run(self, task_input, config=None):
                await asyncio.sleep(5)
                return AgentResult(agent_name=self.name, success=True, content="too late")

        monkeypatch.setitem(agent_registry._agents, "_test_flaky", FlakyAgent())
        monkeypatch.setitem(agent_registry._agents, "_test_slow", SlowAgent())
        monkeypatch.setattr(settings, "MISSION_AGENT_TIMEOUT_SECONDS", 0.08)
        monkeypatch.setattr(settings, "MISSION_AGENT_MAX_RETRIES", 1)

        out = await parallel_dispatch_node(
            {
                "agent_tasks": [
                    {"id": "1", "agent_name": "_test_flaky", "input": {}, "max_retries": 1},
                    {"id": "2", "agent_name": "_test_slow", "input": {}, "max_retries": 1},
                ],
                "supervisor_trace": [],
            },
            {},
        )
        assert out["agent_results"]["_test_flaky"]["success"] is True
        assert out["agent_results"]["_test_flaky"]["metadata"]["attempts"] == 2
        assert out["agent_results"]["_test_slow"]["success"] is False
        assert out["agent_results"]["_test_slow"]["metadata"]["timed_out"] is True

    @pytest.mark.anyio
    async def test_synthesizer_sanitizes_secrets_and_tool_names(self):
        with patch(
            "app.agents.node_helpers.call_llm_simple",
            new=AsyncMock(return_value="Used tavily_search and leaked sk-1234567890abcdefghijklmnop."),
        ):
            out = await synthesizer_node(
                {
                    "query": "test",
                    "merged_content": "raw",
                    "artifacts": [{"id": "a1"}],
                    "supervisor_trace": [],
                },
                {},
            )
        assert "tavily_search" not in out["final_response"]
        assert "sk-1234567890" not in out["final_response"]
        assert "[REDACTED_API_KEY]" in out["final_response"]
        assert out["artifacts"] == [{"id": "a1"}]


class TestJobQueueHITLAndTimeout:
    @pytest.mark.anyio
    async def test_job_queue_pauses_then_resumes_on_approve_and_reject(self, monkeypatch):
        jq = JobQueue()
        jq._save_job = AsyncMock()
        monkeypatch.setattr("app.api.artifacts.register_hitl_request", MagicMock())

        class FakeSnapshot:
            def __init__(self, next_nodes, values):
                self.next = next_nodes
                self.values = values

        class FakeGraph:
            def __init__(self):
                self.updated = {}

            async def astream(self, inp, config=None, stream_mode="updates"):
                if inp is not None:
                    yield {"supervisor_classify": {"is_mission": True, "selected_agents": ["code"], "plan_reasoning": "r"}}
                    yield {"critic_verification": {"critic_score": 0.9, "critic_passes": True, "retry_count": 0, "critic_feedback": "ok"}}
                else:
                    yield {"synthesizer": {"final_response": "approved result", "artifacts": [], "supervisor_trace": []}}

            async def aget_state(self, config):
                if self.updated.get("approval_status") == "approved":
                    return FakeSnapshot((), {"selected_agents": ["code"], "artifacts": [], "critic_score": 0.9})
                return FakeSnapshot(("hitl_gate",), {"approval_reason": "Dangerous code", "selected_agents": ["code"], "artifacts": []})

            async def aupdate_state(self, config, values):
                self.updated.update(values)

        fake_graph = FakeGraph()

        async def fake_sqlite_ctx():
            yield fake_graph

        monkeypatch.setattr("app.agents.supervisor.get_supervisor_with_sqlite", fake_sqlite_ctx)

        job = Job(id="job-1", query="run", user_id="u1", session_id="s1", model="m", api_keys={})
        jq._jobs[job.id] = job
        await jq._process_job(job)

        assert job.status == "awaiting_approval"
        assert any(e.event_type == "hitl_required" for e in job.events)

        ok = await jq.resume_job(job.id, approved=True)
        assert ok is True
        assert job.status == "complete"
        assert job.result == "approved result"
        assert any(e.event_type == "mission_complete" for e in job.events)

        # Reject path
        job2 = Job(id="job-2", query="run", user_id="u1", session_id="s1", model="m", api_keys={})
        job2.status = "awaiting_approval"
        jq._jobs[job2.id] = job2
        ok2 = await jq.resume_job(job2.id, approved=False, reason="User declined")
        assert ok2 is True
        assert job2.status == "complete"
        assert job2.result == "User declined"
        assert any(e.event_type == "hitl_rejected" for e in job2.events)

    @pytest.mark.anyio
    async def test_job_queue_enforces_total_timeout(self, monkeypatch):
        jq = JobQueue()
        jq._save_job = AsyncMock()
        monkeypatch.setattr(settings, "MISSION_TOTAL_TIMEOUT_SECONDS", 0.05)

        class HangingGraph:
            async def astream(self, inp, config=None, stream_mode="updates"):
                await asyncio.sleep(5)
                yield {}

        async def fake_sqlite_ctx():
            yield HangingGraph()

        monkeypatch.setattr("app.agents.supervisor.get_supervisor_with_sqlite", fake_sqlite_ctx)

        job = Job(id="job-timeout", query="hang", user_id="u1", session_id="s1", model="m", api_keys={})
        jq._jobs[job.id] = job
        await jq._process_job(job)
        assert job.status == "error"
        assert "timed out" in (job.error or "").lower()


class TestBenchmarkHarnessContract:
    @pytest.mark.anyio
    async def test_harness_parses_live_chat_sse_events(self):
        from benchmarks.config import BenchmarkConfig
        from benchmarks.harness import OmniClient

        cfg = BenchmarkConfig(base_url="http://test")
        assert cfg.chat_endpoint == "/api/v1/chats"

        sse_lines = [
            f"data: {json.dumps({'event': 'routing', 'intent': 'MATH'})}",
            f"data: {json.dumps({'event': 'chunk', 'text': 'Draft 4'})}",
            f"data: {json.dumps({'event': 'replace', 'text': 'Verified 42'})}",
            f"data: {json.dumps({'event': 'metrics', 'metrics': {'intent': 'MATH', 'answer_confidence': 0.99}})}",
            "data: [DONE]",
        ]

        class FakeStreamResp:
            def raise_for_status(self):
                return None

            async def aiter_lines(self):
                for line in sse_lines:
                    yield line

            async def __aenter__(self):
                return self

            async def __aexit__(self, *_a):
                return None

        client = OmniClient(cfg)
        client._http = MagicMock()
        client._http.stream = MagicMock(return_value=FakeStreamResp())

        res = await client.stream_chat("6 * 7", token="t", model="m", conversation_id="chat-1")
        assert res["response_text"] == "Verified 42"
        assert res["intent"] == "MATH"
        assert res["answer_confidence"] == 0.99

    @pytest.mark.anyio
    async def test_harness_authenticate_sends_json_email_password(self):
        from benchmarks.config import BenchmarkConfig
        from benchmarks.harness import OmniClient

        cfg = BenchmarkConfig(base_url="http://test", bench_email="u@example.com", bench_password="pw")
        client = OmniClient(cfg)
        fake_resp = MagicMock()
        fake_resp.raise_for_status.return_value = None
        fake_resp.json.return_value = {"access_token": "tok-123"}
        client._http = MagicMock()
        client._http.post = AsyncMock(return_value=fake_resp)

        token = await client.authenticate()
        assert token == "tok-123"
        client._http.post.assert_awaited_once_with(
            cfg.auth_url,
            json={"email": "u@example.com", "password": "pw"},
        )


class TestReverificationRegressions:
    def test_default_recursion_limit_covers_compound_turn(self):
        assert settings.AGENT_RECURSION_LIMIT >= 35

    def test_supervisor_route_after_classify_preserves_merged_content_on_retry(self):
        from app.agents.supervisor import route_after_classify

        assert route_after_classify({
            "is_mission": False,
            "agent_tasks": [],
            "retry_count": 1,
            "merged_content": "Existing research findings",
        }) == "synthesizer"
        assert route_after_classify({
            "is_mission": False,
            "agent_tasks": [],
            "retry_count": 0,
            "merged_content": "",
        }) == "delegate"

    @pytest.mark.anyio
    async def test_schedule_resume_blocks_duplicate_clicks_and_runtime_error_does_not_rerun(self, monkeypatch):
        jq = JobQueue()
        jq._save_job = AsyncMock()

        job = Job(id="job-dup", query="run", user_id="u1", session_id="s1", model="m", api_keys={})
        job.status = "awaiting_approval"
        jq._jobs[job.id] = job

        resume_calls = 0

        async def slow_resume(job_id, approved, reason="", *, _claimed=False):
            nonlocal resume_calls
            resume_calls += 1
            await asyncio.sleep(0.05)
            jq._resuming_ids.discard(job_id)
            return True

        monkeypatch.setattr(jq, "resume_job", slow_resume)
        assert jq.schedule_resume(job.id, approved=True) is True
        assert jq.schedule_resume(job.id, approved=True) is False
        assert jq.schedule_resume(job.id, approved=False) is False
        await asyncio.gather(*list(jq._resume_tasks))
        assert resume_calls == 1

        # Runtime failure inside SQLite-backed graph must NOT fall back and re-run on MemorySaver.
        fallback_called = False

        class CrashingGraph:
            async def astream(self, inp, config=None, stream_mode="updates"):
                raise RuntimeError("boom during execution")
                yield {}

        async def fake_sqlite_ctx():
            yield CrashingGraph()

        class FallbackGraph:
            async def astream(self, inp, config=None, stream_mode="updates"):
                nonlocal fallback_called
                fallback_called = True
                yield {}

        monkeypatch.setattr("app.agents.supervisor.get_supervisor_with_sqlite", fake_sqlite_ctx)
        monkeypatch.setattr("app.agents.supervisor.supervisor_graph", FallbackGraph())

        job_err = Job(id="job-err", query="run", user_id="u1", session_id="s1", model="m", api_keys={})
        jq._jobs[job_err.id] = job_err
        await jq._process_job(job_err)
        assert fallback_called is False
        assert job_err.status == "error"
        assert "boom during execution" in (job_err.error or "")

    @pytest.mark.anyio
    async def test_hitl_approve_deletes_record_and_mission_sse_skips_duplicate_complete_on_reject(self, monkeypatch):
        from app.api import artifacts, mission

        artifacts._hitl_pending["m-clean"] = {"mission_id": "m-clean", "user_id": "u1"}
        artifacts._hitl_events["m-clean"] = asyncio.Event()
        fake_user = MagicMock(id="u1")

        with patch("app.agents.job_queue.job_queue.schedule_resume", return_value=True):
            resp = await artifacts.approve_hitl(
                "m-clean",
                artifacts.HITLDecision(reason="looks safe"),
                current_user=fake_user,
            )
        assert resp == {"mission_id": "m-clean", "status": "approved"}
        assert "m-clean" not in artifacts._hitl_pending

        # Verify mission SSE does not emit a bogus mission_complete after hitl_rejected.
        from app.agents.job_queue import JobEvent

        rej_job = Job(id="m-rej", query="run", user_id="u1", session_id="s1", model="m", api_keys={})
        rej_job.status = "complete"
        rej_job.result = "Declined"
        rej_job.events.append(JobEvent(event_type="hitl_rejected", data={"job_id": "m-rej", "reason": "Declined"}))

        async def fake_tail(*_a, **_k):
            for ev in rej_job.events:
                yield ev

        monkeypatch.setattr(mission.job_queue, "tail_events", fake_tail)
        chunks = [c async for c in mission._sse_stream(rej_job, 0)]
        joined = "".join(chunks)
        assert "event: hitl_rejected" in joined
        assert "event: mission_complete" not in joined

    @pytest.mark.anyio
    async def test_vision_agent_async_url_does_not_emit_sync_loop_warning(self, caplog, monkeypatch):
        import logging
        from app.agents.vision_agent import VisionAgent

        monkeypatch.setattr(
            "app.agents.vision_agent._fetch_image_url_safe",
            AsyncMock(return_value="iVBORw0KGgo="),
        )
        monkeypatch.setattr(
            "app.agents.vision_agent._analyse_with_vision_llm",
            AsyncMock(return_value="A test image"),
        )
        with caplog.at_level(logging.WARNING, logger="agents.vision"):
            res = await VisionAgent().run({
                "query": "Describe",
                "image_url": "https://example.com/pic.png",
                "active_model": "gemini-2.0-flash",
            })
        assert res.success is True
        assert "Synchronous URL fetch skipped" not in caplog.text

    @pytest.mark.anyio
    async def test_budget_exceeded_stop_emits_token_callback(self, monkeypatch):
        from langchain_core.messages import HumanMessage
        from app.agent.nodes import generate_response_node

        emitted_tokens = []

        async def on_token(tok):
            emitted_tokens.append(tok)

        async def fake_stream(**_kwargs):
            yield {
                "event": "tool_calls",
                "tool_calls": [{"name": "calculate", "args": {"expression": "2+2"}}],
            }

        fake_provider = MagicMock()
        fake_provider.generate_stream = fake_stream
        fake_registry = MagicMock()
        fake_registry.local_tools = {"calculate": MagicMock()}
        fake_registry.mcp_tools_schemas = {}
        fake_registry.get_tool_schemas_for_intent = MagicMock(return_value=[])
        fake_registry.get_semantically_relevant_tools = AsyncMock(return_value=[])

        monkeypatch.setattr(settings, "AGENT_MAX_TOKENS_PER_REQUEST", 1)
        state = {
            "messages": [HumanMessage(content="Compute 2+2")],
            "intent": "MATH",
            "allowed_tools": ["calculate"],
            "active_model": settings.GEMINI_MODEL,
            "steps": [],
            "execution_trace": [],
            "retrieved_documents": [],
            "source_documents": [],
            "tokens_used": 10,
            "estimated_cost_usd": 0.0,
            "iteration_count": 0,
        }
        with patch("app.agent.nodes._get_request_tool_registry", new=AsyncMock(return_value=fake_registry)), \
             patch("app.agent.nodes.get_provider", return_value=fake_provider):
            out = await generate_response_node(
                state,
                {"configurable": {"api_keys": {"gemini": "fake-key"}, "on_token": on_token}},
            )
        assert out["budget_exceeded"] is True
        assert out["tool_calls"] == []
        assert "budget was reached" in out["response_text"].lower()
        assert any("budget was reached" in t.lower() for t in emitted_tokens)


class TestAuditFixesHarness:
    @pytest.mark.anyio
    async def test_parallel_dispatch_handles_none_retries_and_merges_duplicate_agents(self, monkeypatch):
        from app.agents.supervisor import result_collector_node

        class EchoAgent(BaseAgent):
            name = "_test_echo"
            description = "echo"

            async def run(self, task_input, config=None):
                label = task_input.get("label", "")
                return AgentResult(
                    agent_name=self.name,
                    success=True,
                    content=f"Part {label}",
                    sources=[{"id": label}],
                    metadata={"requires_approval": True, "approval_reason": f"Reason {label}"},
                )

        monkeypatch.setitem(agent_registry._agents, "_test_echo", EchoAgent())
        out = await parallel_dispatch_node(
            {
                "agent_tasks": [
                    {"id": "1", "agent_name": "_test_echo", "input": {"label": "A"}, "max_retries": None},
                    {"id": "2", "agent_name": "_test_echo", "input": {"label": "B"}, "max_retries": 0},
                ],
                "supervisor_trace": [],
            },
            {},
        )
        merged = out["agent_results"]["_test_echo"]
        assert "Part A" in merged["content"] and "Part B" in merged["content"]
        assert len(merged["sources"]) == 2
        assert "Reason A" in merged["metadata"]["approval_reason"]
        assert "Reason B" in merged["metadata"]["approval_reason"]

        collected = await result_collector_node({"agent_results": out["agent_results"], "supervisor_trace": []}, {})
        assert collected["requires_approval"] is True
        assert "Reason A" in collected["approval_reason"] and "Reason B" in collected["approval_reason"]

    @pytest.mark.anyio
    async def test_parallel_tool_execution_cascades_blocked_dependencies_without_failing_dag(self):
        from app.agent.nodes import parallel_tool_execution_node

        fake_registry = MagicMock()
        fake_registry.mcp_tools_map = {}
        fake_registry.call_tool = AsyncMock(return_value="4")

        state = {
            "tool_dag": [
                {"id": "bad", "tool": "python_sandbox", "args": {"code": "print(1)"}, "depends_on": []},
                {"id": "dep", "tool": "calculate", "args": {"expression": "$tc_bad.output"}, "depends_on": ["bad"]},
                {"id": "ok", "tool": "calculate", "args": {"expression": "2+2"}, "depends_on": []},
            ],
            "allowed_tools": ["calculate"],
            "steps": [],
            "source_documents": [],
            "web_status": {},
        }
        with patch("app.agent.nodes._get_request_tool_registry", new=AsyncMock(return_value=fake_registry)):
            out = await parallel_tool_execution_node(state, {"configurable": {"user_id": "u1"}})

        results = {r["id"]: r for r in out["tool_execution_results"]}
        assert results["bad"]["status"] == "skipped"
        assert results["dep"]["status"] == "skipped"
        assert results["ok"]["status"] == "success"
        assert results["ok"]["output"] == "4"

    @pytest.mark.anyio
    async def test_scheduler_ignores_non_string_template_attributes(self):
        registry = MagicMock()
        registry.call_tool = AsyncMock(return_value="done")
        scheduler = ToolScheduler(registry)
        results = await scheduler.run([
            ToolTask(id="a", tool="t", args={}),
            ToolTask(id="b", tool="t", args={"x": "$tc_a.latency_ms", "y": "$tc_a.output"}, depends_on=["a"]),
        ])
        assert all(r.status == "success" for r in results)
        second_args = registry.call_tool.await_args_list[1].args[1]
        assert second_args == {"x": "$tc_a.latency_ms", "y": "done"}

    @pytest.mark.anyio
    async def test_hitl_approve_rolls_back_and_returns_409_when_job_not_resumable(self, monkeypatch):
        from fastapi import HTTPException
        from app.api import artifacts
        from app.agents.job_queue import job_queue

        mission_id = "m-locked"
        artifacts._hitl_pending[mission_id] = {"mission_id": mission_id, "user_id": "u1"}
        job_queue._jobs[mission_id] = Job(id=mission_id, query="q", user_id="u1", session_id="s1", model="m", api_keys={}, status="running")
        try:
            with pytest.raises(HTTPException) as exc:
                await artifacts.approve_hitl(mission_id, artifacts.HITLDecision(reason="go"), current_user=MagicMock(id="u1"))
            assert exc.value.status_code == 409
            assert "_decision" not in artifacts._hitl_pending[mission_id]
        finally:
            artifacts._hitl_pending.pop(mission_id, None)
            job_queue._jobs.pop(mission_id, None)

    @pytest.mark.anyio
    async def test_budget_exceeded_clears_stale_tool_calls(self, monkeypatch):
        from langchain_core.messages import HumanMessage
        from app.agent.nodes import generate_response_node

        async def fake_stream(**_kwargs):
            yield {"event": "tool_calls", "tool_calls": [{"name": "calculate", "args": {"expression": "1+1"}}]}

        fake_provider = MagicMock()
        fake_provider.generate_stream = fake_stream
        fake_registry = MagicMock()
        fake_registry.local_tools = {"calculate": MagicMock()}
        fake_registry.mcp_tools_schemas = {}
        fake_registry.get_tool_schemas_for_intent = MagicMock(return_value=[])
        fake_registry.get_semantically_relevant_tools = AsyncMock(return_value=[])

        monkeypatch.setattr(settings, "AGENT_MAX_TOKENS_PER_REQUEST", 1)
        state = {
            "messages": [HumanMessage(content="Compute 1+1")],
            "intent": "MATH",
            "allowed_tools": ["calculate"],
            "tool_calls": [{"name": "stale_tool", "args": {}}],
            "active_model": settings.GEMINI_MODEL,
            "steps": [],
            "execution_trace": [],
            "retrieved_documents": [],
            "source_documents": [],
            "tokens_used": 10,
            "estimated_cost_usd": 0.0,
            "iteration_count": 0,
        }
        with patch("app.agent.nodes._get_request_tool_registry", new=AsyncMock(return_value=fake_registry)), \
             patch("app.agent.nodes.get_provider", return_value=fake_provider):
            out = await generate_response_node(state, {"configurable": {"api_keys": {"gemini": "fake-key"}}})
        assert out["budget_exceeded"] is True
        assert out["tool_calls"] == []
