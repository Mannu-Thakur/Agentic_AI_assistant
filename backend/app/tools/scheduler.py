"""
app/tools/scheduler.py — Parallel Tool Execution Scheduler (Phase 3).

Design:
  - Accepts a list of ToolTask objects that form a dependency DAG.
  - Executes independent tasks concurrently using asyncio.gather().
  - Injects outputs from upstream tasks into downstream task arguments
    via template variable substitution: "$tc_<id>.<field>".
  - Supports per-task timeouts, partial failure isolation, and retries.
  - Returns a ToolExecutionResult per task with status, output, latency_ms.

Example DAG:
  [
    {"id": "ocr",     "tool": "python_sandbox", "args": {"code": "..."}, "depends_on": []},
    {"id": "expense", "tool": "calculate",       "args": {"expr": "$tc_ocr.total"}, "depends_on": ["ocr"]},
    {"id": "total",   "tool": "python_sandbox", "args": {"code": "..."}, "depends_on": ["ocr"]},
  ]
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

logger = logging.getLogger("app.tools.scheduler")

# Variable substitution pattern: $tc_<task_id>.<field>
_VAR_PATTERN = re.compile(r"\$tc_(\w+)\.(\w+)")


@dataclass
class ToolTask:
    """Represents a single node in the tool execution DAG."""
    id: str                          # Unique identifier within this DAG
    tool: str                        # Registered tool name
    args: Dict[str, Any]             # Arguments (may contain $tc_... variables)
    depends_on: List[str] = field(default_factory=list)  # IDs of prerequisite tasks
    timeout: float = 30.0            # Per-task timeout in seconds
    retries: int = 1                 # Max retry attempts on transient failure


@dataclass
class ToolResult:
    """Execution result for a single ToolTask."""
    id: str
    tool: str
    status: str          # "success" | "error" | "timeout" | "skipped"
    output: str          # Raw tool output or error message
    latency_ms: float
    attempts: int = 1


class ToolScheduler:
    """
    DAG-based parallel tool execution scheduler.

    Usage:
        registry = ToolRegistry()
        tasks = [ToolTask(...), ToolTask(...)]
        results = await ToolScheduler(registry).run(tasks)
    """

    MAX_DAG_TASKS = 12
    MAX_CONCURRENCY = 5
    MAX_TASK_TIMEOUT = 60.0
    MAX_TASK_RETRIES = 3

    def __init__(
        self,
        registry,
        call_context: Optional[Dict[str, Any]] = None,
        max_concurrency: int = MAX_CONCURRENCY,
    ):
        """
        Args:
            registry: Tenant-scoped ToolRegistry with an async call_tool() method.
            call_context: Authenticated request context forwarded to each call.
            max_concurrency: Maximum tasks executing simultaneously in a level.
        """
        self._registry = registry
        self._call_context = dict(call_context or {})
        self._max_concurrency = max(1, min(int(max_concurrency), self.MAX_CONCURRENCY))

    async def run(self, tasks: List[ToolTask]) -> List[ToolResult]:
        """
        Execute all tasks in topological order, running independent tasks in parallel.

        Returns:
            List of ToolResult in the same order as input tasks.
        """
        if not tasks:
            return []
        if len(tasks) > self.MAX_DAG_TASKS:
            raise ValueError(
                f"Tool DAG contains {len(tasks)} tasks, exceeding limit {self.MAX_DAG_TASKS}."
            )

        # Build task lookup and validate DAG
        task_map: Dict[str, ToolTask] = {}
        for t in tasks:
            if t.id in task_map:
                raise ValueError(f"Duplicate task id '{t.id}' in tool DAG.")
            task_map[t.id] = t
        self._validate_dag(task_map)

        # Track results as they complete
        results: Dict[str, ToolResult] = {}

        # Process in topological levels (BFS)
        pending = set(task_map.keys())
        completed: set[str] = set()

        while pending:
            # Find all tasks whose dependencies are satisfied
            ready = [
                tid for tid in pending
                if all(dep in completed for dep in task_map[tid].depends_on)
            ]

            if not ready:
                # Circular dependency — break remaining tasks as "skipped"
                for tid in pending:
                    results[tid] = ToolResult(
                        id=tid, tool=task_map[tid].tool,
                        status="skipped", output="Circular dependency detected.",
                        latency_ms=0.0
                    )
                break

            # Execute all ready tasks concurrently (bounded by max_concurrency)
            sem = asyncio.Semaphore(self._max_concurrency)

            async def _run_bounded(tid: str) -> ToolResult:
                async with sem:
                    return await self._execute_task(task_map[tid], results)

            coros = [_run_bounded(tid) for tid in ready]
            batch_results_raw = await asyncio.gather(*coros, return_exceptions=True)

            batch_results = []
            for _i, _res in enumerate(batch_results_raw):
                if isinstance(_res, BaseException):
                    logger.error(f'[Scheduler] Task raised unexpectedly: {_res}')
                    # Create error result — map back to the ready task id
                    _tid = ready[_i]
                    batch_results.append(ToolResult(
                        id=_tid, tool=task_map[_tid].tool,
                        status='error', output=str(_res),
                        latency_ms=0.0,
                    ))
                else:
                    batch_results.append(_res)

            for res in batch_results:
                results[res.id] = res
                completed.add(res.id)
                pending.discard(res.id)

        # Return results in original task order
        return [results[t.id] for t in tasks if t.id in results]

    async def _execute_task(self, task: ToolTask, prior_results: Dict[str, ToolResult]) -> ToolResult:
        """Execute a single task, resolving variable substitutions and applying retries/timeout."""
        resolved_args = self._resolve_variables(task.args, prior_results)

        # Skip if any dependency failed
        for dep_id in task.depends_on:
            dep = prior_results.get(dep_id)
            if dep and dep.status in ("error", "timeout", "skipped"):
                logger.warning(
                    f"[Scheduler] Skipping task '{task.id}' — dependency '{dep_id}' failed ({dep.status})."
                )
                return ToolResult(
                    id=task.id, tool=task.tool,
                    status="skipped", output=f"Skipped: dependency '{dep_id}' failed.",
                    latency_ms=0.0
                )

        attempts = 0
        last_error = ""
        start = time.monotonic()
        max_retries = max(0, min(int(task.retries), self.MAX_TASK_RETRIES))
        task_timeout = max(0.01, min(float(task.timeout), self.MAX_TASK_TIMEOUT))

        while attempts <= max_retries:
            attempts += 1
            try:
                output = await asyncio.wait_for(
                    self._registry.call_tool(task.tool, resolved_args, **self._call_context),
                    timeout=task_timeout,
                )
                latency_ms = round((time.monotonic() - start) * 1000, 1)
                logger.info(
                    f"[Scheduler] '{task.id}' ({task.tool}) SUCCESS in {latency_ms}ms "
                    f"(attempt {attempts})"
                )
                return ToolResult(
                    id=task.id, tool=task.tool,
                    status="success", output=str(output),
                    latency_ms=latency_ms, attempts=attempts,
                )
            except asyncio.TimeoutError:
                last_error = f"Task '{task.id}' timed out after {task_timeout}s."
                logger.warning(f"[Scheduler] TIMEOUT: {last_error}")
                latency_ms = round((time.monotonic() - start) * 1000, 1)
                return ToolResult(
                    id=task.id, tool=task.tool,
                    status="timeout", output=last_error,
                    latency_ms=latency_ms, attempts=attempts,
                )
            except Exception as exc:
                last_error = str(exc)
                logger.warning(
                    f"[Scheduler] ERROR task '{task.id}' attempt {attempts}: {last_error}"
                )
                if attempts > max_retries:
                    break
                await asyncio.sleep(0.5 * attempts)  # exponential backoff

        latency_ms = round((time.monotonic() - start) * 1000, 1)
        return ToolResult(
            id=task.id, tool=task.tool,
            status="error", output=f"Failed after {attempts} attempt(s): {last_error}",
            latency_ms=latency_ms, attempts=attempts,
        )

    @staticmethod
    def _resolve_variables(args: Dict[str, Any], prior_results: Dict[str, ToolResult]) -> Dict[str, Any]:
        """
        Substitute $tc_<task_id>.<field> variables in argument values.

        Example: "$tc_ocr.output" → prior_results["ocr"].output
        Supported fields: output, status
        """
        def _resolve_str(val: str) -> str:
            def replace(m: re.Match) -> str:
                ref_id, attr = m.group(1), m.group(2)
                if attr not in ("output", "status"):
                    return m.group(0)
                ref = prior_results.get(ref_id)
                if ref is None:
                    return m.group(0)  # no substitution
                return str(getattr(ref, attr))
            return _VAR_PATTERN.sub(replace, val)

        resolved: Dict[str, Any] = {}
        for key, val in args.items():
            if isinstance(val, str):
                resolved[key] = _resolve_str(val)
            else:
                resolved[key] = val
        return resolved

    @classmethod
    def _validate_dag(cls, task_map: Dict[str, ToolTask]) -> None:
        """Validate DAG bounds and ensure all dependency references exist."""
        if len(task_map) > cls.MAX_DAG_TASKS:
            raise ValueError(
                f"Tool DAG contains {len(task_map)} tasks, exceeding limit {cls.MAX_DAG_TASKS}."
            )
        for tid, task in task_map.items():
            for dep in task.depends_on:
                if dep not in task_map:
                    raise ValueError(
                        f"Task '{tid}' depends on unknown task '{dep}'."
                    )
