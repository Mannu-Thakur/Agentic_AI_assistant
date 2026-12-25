"""
app/agents/job_queue.py — Async Background Job Queue

Provides a simple asyncio-based job queue so mission runs don't hold
HTTP connections open. The client gets a job_id immediately, then
reconnects to a per-job SSE stream to receive progress updates.

Architecture
------------
  POST /api/v1/mission/run   → enqueues job, returns job_id immediately
  GET  /api/v1/mission/{id}/stream → SSE stream of progress events
  GET  /api/v1/mission/{id}  → final status + result

Worker loop
-----------
  A single asyncio.Task processes jobs from the queue, running the
  Supervisor graph and writing events to a per-job in-memory event list
  that SSE consumers can tail.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, AsyncGenerator, Dict, List, Optional

from app.core.config import settings

logger = logging.getLogger("agents.job_queue")


@dataclass
class JobEvent:
    event_type: str
    data: Dict[str, Any]
    timestamp: float = field(default_factory=time.time)


@dataclass
class Job:
    id: str
    query: str
    user_id: str
    session_id: str
    model: str
    api_keys: Dict[str, str]
    force_mission: bool = False
    status: str = "queued"          # queued | running | complete | error | awaiting_approval
    events: List[JobEvent] = field(default_factory=list)
    result: Optional[str] = None
    error: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    finished_at: Optional[float] = None
    # Notify SSE subscribers when a new event arrives
    _event_signal: asyncio.Event = field(default_factory=asyncio.Event)


class JobQueue:
    """
    Simple single-process async job queue.
    In production, replace with Redis Streams or Celery.
    """

    def __init__(self) -> None:
        self._jobs: Dict[str, Job] = {}
        self._queue: asyncio.Queue = asyncio.Queue(
            maxsize=max(1, settings.MISSION_MAX_QUEUE_SIZE)
        )
        self._worker_task: Optional[asyncio.Task] = None
        self._started = False
        self._persistence_locks: Dict[str, asyncio.Lock] = {}
        self._persistence_tasks: set[asyncio.Task] = set()
        self._resume_tasks: set[asyncio.Task] = set()
        self._resuming_ids: set[str] = set()

    async def start_worker(self) -> None:
        """Restore durable jobs, then start the single in-process worker."""
        if not self._started:
            await self._recover_jobs()
            self._worker_task = asyncio.create_task(self._worker_loop(), name="mission_worker")
            self._started = True
            logger.info("[JobQueue] Worker started")

    async def stop_worker(self) -> None:
        """Graceful shutdown."""
        if self._worker_task:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
        self._worker_task = None
        pending_resumes = list(self._resume_tasks)
        for t in pending_resumes:
            t.cancel()
        if pending_resumes:
            await asyncio.wait(pending_resumes, timeout=5.0)
        pending_saves = list(self._persistence_tasks)
        if pending_saves:
            _, pending = await asyncio.wait(pending_saves, timeout=5.0)
            if pending:
                logger.warning("[JobQueue] %d mission persistence task(s) did not finish before shutdown", len(pending))
        self._started = False
        logger.info("[JobQueue] Worker stopped")

    async def enqueue(
        self,
        query: str,
        user_id: str,
        session_id: str,
        model: str,
        api_keys: Dict[str, str],
        force_mission: bool = False,
    ) -> Job:
        """Create a job, add to queue, return immediately with job.id."""
        if not self._started:
            raise RuntimeError("Mission worker is not available")
        if self._queue.full():
            raise RuntimeError("Mission queue is full; please retry shortly")
        job = Job(
            id=str(uuid.uuid4()),
            query=query,
            user_id=user_id,
            session_id=session_id,
            model=model,
            api_keys=api_keys,
            force_mission=force_mission,
        )
        await self._create_persisted_job(job)
        self._jobs[job.id] = job
        self._queue.put_nowait(job)
        logger.info(f"[JobQueue] Enqueued job={job.id} user={user_id}")
        return job

    async def get_job(self, job_id: str) -> Optional[Job]:
        cached = self._jobs.get(job_id)
        if cached:
            return cached
        return await self._load_job(job_id)

    async def user_jobs(self, user_id: str) -> List[Job]:
        from sqlalchemy import select
        from app.core.database import AsyncSessionLocal
        from app.models.mission_job import MissionJob

        async with AsyncSessionLocal() as db:
            records = (await db.execute(
                select(MissionJob).where(MissionJob.user_id == user_id)
                .order_by(MissionJob.created_at.desc()).limit(100)
            )).scalars().all()
        jobs = [self._job_from_record(record) for record in records]
        self._jobs.update({job.id: job for job in jobs})
        return jobs

    def _emit(self, job: Job, event_type: str, data: Dict[str, Any]) -> None:
        """Push an event onto the job's event list and wake SSE consumers."""
        job.events.append(JobEvent(event_type=event_type, data=data))
        job._event_signal.set()
        self._schedule_save(job)

    def _schedule_save(self, job: Job) -> None:
        """Persist without delaying the live SSE stream; failures are logged."""
        task = asyncio.create_task(self._save_job(job))
        self._persistence_tasks.add(task)

        def report(task: asyncio.Task) -> None:
            self._persistence_tasks.discard(task)
            self._report_persist_failure(task)

        task.add_done_callback(report)

    @staticmethod
    def _report_persist_failure(task: asyncio.Task) -> None:
        try:
            task.result()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.error("[JobQueue] Could not persist mission state: %s", exc)

    async def tail_events(
        self,
        job_id: str,
        from_index: int = 0,
        timeout: float = 180.0,
        keepalive_interval: Optional[float] = None,
    ) -> AsyncGenerator[JobEvent, None]:
        """
        Async generator that yields events as they arrive.
        Call with from_index=0 to receive all events from the start.
        When keepalive_interval is set, emits a synthetic _keepalive event so
        reverse proxies / AWS ALB do not close long quiet SSE connections.
        """
        job = self._jobs.get(job_id)
        if not job:
            return

        idx = from_index
        deadline = time.time() + timeout
        last_activity = time.monotonic()

        while True:
            # Yield any buffered events first
            while idx < len(job.events):
                yield job.events[idx]
                idx += 1
                last_activity = time.monotonic()

            # Stop if job is done
            if job.status in ("complete", "error"):
                break

            # Wait for next event signal (with timeout)
            remaining = deadline - time.time()
            if remaining <= 0:
                break

            try:
                # Clear only after draining events.  There is no await between
                # this clear and wait(), so an event emitted in between is never
                # lost; the prior implementation merely polled every 100 ms.
                job._event_signal.clear()
                if idx < len(job.events):
                    continue
                wait_slice = min(remaining, 5.0)
                if keepalive_interval is not None and keepalive_interval > 0:
                    wait_slice = min(wait_slice, keepalive_interval)
                await asyncio.wait_for(
                    asyncio.shield(job._event_signal.wait()),
                    timeout=wait_slice,
                )
            except asyncio.TimeoutError:
                if (
                    keepalive_interval is not None
                    and keepalive_interval > 0
                    and (time.monotonic() - last_activity) >= keepalive_interval
                ):
                    last_activity = time.monotonic()
                    yield JobEvent(event_type="_keepalive", data={})

    async def _worker_loop(self) -> None:
        """Continuously processes jobs from the queue."""
        while True:
            try:
                job: Job = await self._queue.get()
                await self._process_job(job)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error(f"[JobQueue] Worker error: {exc}", exc_info=True)
                await asyncio.sleep(1)

    @staticmethod
    def _thread_id(job: Job) -> str:
        return f"{job.user_id}:{job.session_id}:{job.id}"

    async def _run_supervisor_graph(
        self,
        graph: Any,
        job: Job,
        input_state: Optional[Dict[str, Any]],
        *,
        initial_agents: Optional[List[str]] = None,
        initial_artifacts: Optional[List[Dict[str, Any]]] = None,
        initial_critic_score: Optional[float] = None,
    ) -> bool:
        """
        Stream supervisor graph updates onto ``job``.
        Returns True if paused at the conditional HITL gate, False if completed.
        """
        selected_agents: List[str] = list(initial_agents or [])
        latest_artifacts: List[Dict[str, Any]] = list(initial_artifacts or [])
        latest_critic_score: Optional[float] = initial_critic_score
        config = {
            "recursion_limit": max(5, int(getattr(settings, "AGENT_RECURSION_LIMIT", 40))),
            "configurable": {
                "thread_id": self._thread_id(job),
            },
        }
        total_timeout = max(1.0, float(getattr(settings, "MISSION_TOTAL_TIMEOUT_SECONDS", 180.0)))

        async def _consume() -> None:
            nonlocal selected_agents, latest_artifacts, latest_critic_score
            async for event in graph.astream(input_state, config=config, stream_mode="updates"):
                for node_name, node_output in event.items():
                    if not isinstance(node_output, dict):
                        continue
                    if node_name == "supervisor_classify":
                        selected_agents = node_output.get("selected_agents", [])
                        self._emit(job, "mission_classified", {
                            "job_id":      job.id,
                            "is_mission":  node_output.get("is_mission", False),
                            "agents":      selected_agents,
                            "plan_reason": node_output.get("plan_reasoning", ""),
                        })
                    elif node_name == "parallel_dispatch":
                        if node_output.get("artifacts"):
                            latest_artifacts = list(node_output.get("artifacts") or [])
                        for agent_name, result in (node_output.get("agent_results") or {}).items():
                            self._emit(job, "agent_done", {
                                "job_id":    job.id,
                                "agent":     agent_name,
                                "success":   result.get("success", False),
                                "artifacts": result.get("artifacts", []),
                            })
                    elif node_name == "critic_verification":
                        latest_critic_score = node_output.get("critic_score")
                        self._emit(job, "critic_done", {
                            "job_id":      job.id,
                            "score":       node_output.get("critic_score", 0.0),
                            "passes":      node_output.get("critic_passes", True),
                            "retry_count": node_output.get("retry_count", 0),
                            "feedback":    (node_output.get("critic_feedback") or "")[:300],
                        })
                    elif node_name == "synthesizer":
                        final = node_output.get("final_response", "")
                        job.result = final
                        out_artifacts = node_output.get("artifacts") or latest_artifacts
                        self._emit(job, "mission_complete", {
                            "job_id":          job.id,
                            "response":        final,
                            "artifacts":       out_artifacts,
                            "agents":          selected_agents,
                            "critic_score":    latest_critic_score,
                            "execution_trace": node_output.get("supervisor_trace", []),
                            "duration_ms":     round((time.time() - job.created_at) * 1000, 2),
                        })
                    elif node_name == "delegate":
                        self._emit(job, "mission_delegated", {
                            "job_id": job.id,
                            "reason": "Simple query — use standard chat endpoint",
                        })

        await asyncio.wait_for(_consume(), timeout=total_timeout)

        # Inspect checkpoint state to detect conditional HITL pause before hitl_gate
        aget_state = getattr(graph, "aget_state", None)
        if callable(aget_state):
            snapshot = await aget_state(config)
            next_nodes = tuple(getattr(snapshot, "next", ()) or ())
            if "hitl_gate" in next_nodes:
                values = getattr(snapshot, "values", {}) or {}
                reason = values.get("approval_reason") or "Human approval required before proceeding."
                from app.api.artifacts import HITLRequest, register_hitl_request
                register_hitl_request(HITLRequest(
                    mission_id=job.id,
                    agent_name="supervisor",
                    action_type="code_execution",
                    action_description=reason,
                    risk_level="high",
                    user_id=job.user_id,
                ))
                job.status = "awaiting_approval"
                self._emit(job, "hitl_required", {
                    "job_id":      job.id,
                    "reason":      reason,
                    "approve_url": f"/api/v1/hitl/approve/{job.id}",
                    "reject_url":  f"/api/v1/hitl/reject/{job.id}",
                })
                return True
        return False

    async def _process_job(self, job: Job) -> None:
        """Run the Supervisor graph for a job, emitting events as it proceeds."""
        logger.info(f"[JobQueue] Processing job={job.id}")
        job.status = "running"
        await self._save_job(job)

        self._emit(job, "mission_started", {
            "job_id":    job.id,
            "query":     job.query,
            "timestamp": time.time(),
        })

        initial_state: dict = {
            "query":            job.query,
            "user_id":          job.user_id,
            "session_id":       job.session_id,
            "active_model":     job.model,
            "api_keys":         job.api_keys,
            "force_mission":    job.force_mission,
            "messages":         [],
            "supervisor_trace": [],
            "artifacts":        [],
        }

        paused = False
        sqlite_gen = None
        graph = None
        try:
            # Prefer AsyncSqliteSaver (true persistence across restarts).
            # Separate checkpointer initialization from graph execution so a
            # runtime graph/LLM failure never re-executes the mission on MemorySaver.
            try:
                from app.agents.supervisor import get_supervisor_with_sqlite
                sqlite_gen = get_supervisor_with_sqlite()
                graph = await sqlite_gen.__anext__()
            except Exception as sqlite_err:
                sqlite_gen = None
                logger.warning(
                    f"[JobQueue] SQLite checkpointer unavailable ({sqlite_err}), "
                    "falling back to MemorySaver graph"
                )
                from app.agents.supervisor import supervisor_graph
                graph = supervisor_graph

            paused = await self._run_supervisor_graph(graph, job, initial_state)

            if not paused:
                job.status = "complete"
                job.finished_at = time.time()

        except asyncio.TimeoutError:
            timeout_s = float(getattr(settings, "MISSION_TOTAL_TIMEOUT_SECONDS", 180.0))
            logger.error(f"[JobQueue] Job {job.id} exceeded {timeout_s}s timeout")
            job.status = "error"
            job.error = f"Mission timed out after {int(timeout_s)} seconds."
            job.finished_at = time.time()
            self._emit(job, "error", {"job_id": job.id, "error": job.error})
        except asyncio.CancelledError:
            # Never re-run an interrupted LLM operation automatically: it may
            # have caused external work before the restart.  Surface a retryable
            # terminal result instead of leaving the job forever "running".
            job.status = "error"
            job.error = "Mission interrupted by server shutdown; please start a new mission."
            job.finished_at = time.time()
            self._emit(job, "error", {"job_id": job.id, "error": job.error})
            raise
        except Exception as exc:
            logger.error(f"[JobQueue] Job {job.id} failed: {exc}", exc_info=True)
            job.status = "error"
            job.error  = str(exc)
            job.finished_at = time.time()
            self._emit(job, "error", {"job_id": job.id, "error": str(exc)})

        finally:
            if sqlite_gen is not None:
                try:
                    await sqlite_gen.aclose()
                except Exception:
                    pass
            await self._save_job(job)

    def schedule_resume(self, job_id: str, approved: bool, reason: str = "") -> bool:
        """Schedule async resumption of a paused HITL mission without blocking the API."""
        job = self._jobs.get(job_id)
        if not job or job.status != "awaiting_approval" or job_id in self._resuming_ids:
            return False
        self._resuming_ids.add(job_id)
        job.status = "running"
        task = asyncio.create_task(
            self.resume_job(job_id, approved=approved, reason=reason, _claimed=True)
        )
        self._resume_tasks.add(task)
        task.add_done_callback(self._resume_tasks.discard)
        return True

    async def resume_job(
        self,
        job_id: str,
        approved: bool,
        reason: str = "",
        *,
        _claimed: bool = False,
    ) -> bool:
        """Resume a mission paused before ``hitl_gate`` after human decision."""
        job = await self.get_job(job_id)
        if not job:
            if _claimed:
                self._resuming_ids.discard(job_id)
            return False
        if not _claimed:
            if job.status != "awaiting_approval" or job_id in self._resuming_ids:
                return False
            self._resuming_ids.add(job_id)
            job.status = "running"

        config = {
            "recursion_limit": max(5, int(getattr(settings, "AGENT_RECURSION_LIMIT", 40))),
            "configurable": {"thread_id": self._thread_id(job)},
        }

        if not approved:
            try:
                reject_msg = reason or "Action was rejected by the user and will not be executed."
                job.status = "complete"
                job.result = reject_msg
                job.finished_at = time.time()
                self._emit(job, "hitl_rejected", {"job_id": job.id, "reason": reject_msg})
                await self._save_job(job)
                return True
            finally:
                self._resuming_ids.discard(job_id)

        await self._save_job(job)

        async def _resume_on_graph(graph: Any) -> bool:
            snapshot = await graph.aget_state(config) if hasattr(graph, "aget_state") else None
            next_nodes = tuple(getattr(snapshot, "next", ()) or ())
            if snapshot is None or "hitl_gate" not in next_nodes:
                raise RuntimeError("Mission checkpoint is missing or not awaiting approval.")
            values = getattr(snapshot, "values", {}) or {}
            await graph.aupdate_state(config, {"approval_status": "approved"})
            return await self._run_supervisor_graph(
                graph,
                job,
                None,
                initial_agents=values.get("selected_agents") or [],
                initial_artifacts=values.get("artifacts") or [],
                initial_critic_score=values.get("critic_score"),
            )

        paused = False
        sqlite_gen = None
        graph = None
        try:
            try:
                from app.agents.supervisor import get_supervisor_with_sqlite
                sqlite_gen = get_supervisor_with_sqlite()
                graph = await sqlite_gen.__anext__()
            except Exception as sqlite_err:
                sqlite_gen = None
                logger.warning(f"[JobQueue] SQLite resume unavailable ({sqlite_err}), trying MemorySaver")
                from app.agents.supervisor import supervisor_graph
                graph = supervisor_graph

            paused = await _resume_on_graph(graph)

            if not paused:
                job.status = "complete"
                job.finished_at = time.time()
        except asyncio.CancelledError:
            job.status = "error"
            job.error = "Mission interrupted by server shutdown while resuming; please start a new mission."
            job.finished_at = time.time()
            self._emit(job, "error", {"job_id": job.id, "error": job.error})
            raise
        except Exception as exc:
            logger.error(f"[JobQueue] Resume failed for job {job.id}: {exc}", exc_info=True)
            job.status = "error"
            job.error = str(exc)
            job.finished_at = time.time()
            self._emit(job, "error", {"job_id": job.id, "error": str(exc)})
        finally:
            if sqlite_gen is not None:
                try:
                    await sqlite_gen.aclose()
                except Exception:
                    pass
            self._resuming_ids.discard(job_id)
            await self._save_job(job)
        return not paused and job.status == "complete"

    @staticmethod
    def _event_to_dict(event: JobEvent) -> Dict[str, Any]:
        return {
            "event_type": event.event_type,
            "data": event.data,
            "timestamp": event.timestamp,
        }

    @staticmethod
    def _event_from_dict(item: Dict[str, Any]) -> JobEvent:
        return JobEvent(
            event_type=str(item.get("event_type", "progress")),
            data=item.get("data") if isinstance(item.get("data"), dict) else {},
            timestamp=float(item.get("timestamp", time.time())),
        )

    def _job_from_record(self, record: Any) -> Job:
        from app.core.security import decrypt_api_key

        api_keys: Dict[str, str] = {}
        if record.encrypted_api_keys:
            try:
                decrypted = json.loads(decrypt_api_key(record.encrypted_api_keys))
                if isinstance(decrypted, dict):
                    api_keys = {str(k): str(v) for k, v in decrypted.items()}
            except Exception:
                logger.warning("[JobQueue] Could not decrypt transient keys for job=%s", record.id)

        created_at = record.created_at.timestamp() if record.created_at else time.time()
        finished_at = record.finished_at.timestamp() if record.finished_at else None
        raw_events = record.events if isinstance(record.events, list) else []
        return Job(
            id=record.id,
            query=record.query,
            user_id=record.user_id,
            session_id=record.session_id,
            model=record.model,
            api_keys=api_keys,
            force_mission=bool(getattr(record, "force_mission", False)),
            status=record.status,
            events=[self._event_from_dict(event) for event in raw_events if isinstance(event, dict)],
            result=record.result,
            error=record.error,
            created_at=created_at,
            finished_at=finished_at,
        )

    async def _create_persisted_job(self, job: Job) -> None:
        from app.core.database import AsyncSessionLocal
        from app.core.security import encrypt_api_key
        from app.models.mission_job import MissionJob

        async with AsyncSessionLocal() as db:
            db.add(MissionJob(
                id=job.id,
                user_id=job.user_id,
                session_id=job.session_id,
                query=job.query,
                model=job.model,
                force_mission=job.force_mission,
                encrypted_api_keys=encrypt_api_key(json.dumps(job.api_keys)),
                status=job.status,
                events=[],
            ))
            await db.commit()

    async def _save_job(self, job: Job) -> None:
        from app.core.database import AsyncSessionLocal
        from app.models.mission_job import MissionJob

        lock = self._persistence_locks.setdefault(job.id, asyncio.Lock())
        async with lock:
            async with AsyncSessionLocal() as db:
                record = await db.get(MissionJob, job.id)
                if record is None:
                    return
                record.status = job.status
                record.events = [self._event_to_dict(event) for event in job.events]
                record.result = job.result
                record.error = job.error
                record.finished_at = (
                    datetime.fromtimestamp(job.finished_at, tz=timezone.utc)
                    if job.finished_at else None
                )
                await db.commit()

    async def _load_job(self, job_id: str) -> Optional[Job]:
        from app.core.database import AsyncSessionLocal
        from app.models.mission_job import MissionJob

        async with AsyncSessionLocal() as db:
            record = await db.get(MissionJob, job_id)
            if record is None:
                return None
            job = self._job_from_record(record)
        self._jobs[job.id] = job
        return job

    async def _recover_jobs(self) -> None:
        """Recover queued work and safely terminalize interrupted running work."""
        from sqlalchemy import select
        from app.core.database import AsyncSessionLocal
        from app.models.mission_job import MissionJob

        async with AsyncSessionLocal() as db:
            records = (await db.execute(
                select(MissionJob).where(MissionJob.status.in_(["queued", "running", "awaiting_approval"]))
            )).scalars().all()
            for record in records:
                job = self._job_from_record(record)
                self._jobs[job.id] = job
                if job.status == "queued" and not self._queue.full():
                    self._queue.put_nowait(job)
                    continue
                if job.status == "awaiting_approval":
                    # Preserve HITL-paused missions across restarts when their
                    # durable SQLite checkpoint is still parked at hitl_gate.
                    sqlite_gen = None
                    try:
                        from app.agents.supervisor import get_supervisor_with_sqlite
                        sqlite_gen = get_supervisor_with_sqlite()
                        graph = await sqlite_gen.__anext__()
                        cfg = {"configurable": {"thread_id": self._thread_id(job)}}
                        snapshot = await graph.aget_state(cfg) if hasattr(graph, "aget_state") else None
                        next_nodes = tuple(getattr(snapshot, "next", ()) or ())
                        if snapshot is not None and "hitl_gate" in next_nodes:
                            values = getattr(snapshot, "values", {}) or {}
                            reason = values.get("approval_reason") or "Human approval required before proceeding."
                            from app.api.artifacts import HITLRequest, register_hitl_request, _load_hitl_record
                            if not await _load_hitl_record(job.id):
                                register_hitl_request(HITLRequest(
                                    mission_id=job.id,
                                    agent_name="supervisor",
                                    action_type="code_execution",
                                    action_description=reason,
                                    risk_level="high",
                                    user_id=job.user_id,
                                ))
                            logger.info("[JobQueue] Preserved awaiting_approval job=%s across restart", job.id)
                            continue
                    except Exception as chk_err:
                        logger.warning(
                            "[JobQueue] Could not verify checkpoint for awaiting_approval job=%s: %s",
                            job.id,
                            chk_err,
                        )
                    finally:
                        if sqlite_gen is not None:
                            try:
                                await sqlite_gen.aclose()
                            except Exception:
                                pass
                job.status = "error"
                job.error = "Mission interrupted by server restart; please start a new mission."
                job.finished_at = time.time()
                record.status = job.status
                record.error = job.error
                record.finished_at = datetime.fromtimestamp(job.finished_at, tz=timezone.utc)
                record.events = [self._event_to_dict(event) for event in job.events]
            await db.commit()
        if records:
            logger.info("[JobQueue] Recovered %d durable mission record(s)", len(records))


# ── Singleton ─────────────────────────────────────────────────────────────────
job_queue = JobQueue()
