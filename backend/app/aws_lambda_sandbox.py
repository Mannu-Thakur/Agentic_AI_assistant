"""
app/aws_lambda_sandbox.py — Standalone AWS Lambda Python code execution handler.

Deploy this single file directly to AWS Lambda (Python 3.11+ runtime, zero
third-party dependencies, no VPC attachment, 128 MB RAM, 5s timeout) so the
main application can safely execute computation-only Python snippets inside
an isolated AWS Firecracker microVM via IAM Task Role invocation.

Matches the strict AST policy of app/sandbox_service.py (no imports,
attributes, reflection, file writes, or network access).
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict

_MAX_CODE_CHARS = 20_000
_MAX_OUTPUT_BYTES = 65_536
_MAX_AST_NODES = 10_000
_SAFE_CALLS = {
    "abs", "all", "any", "bool", "dict", "enumerate", "float", "int",
    "len", "list", "max", "min", "print", "range", "round", "set",
    "sorted", "str", "sum", "tuple", "zip",
}
_ALLOWED_NODES = {
    ast.Module, ast.Expr, ast.Assign, ast.AugAssign, ast.Name, ast.Load,
    ast.Store, ast.Constant, ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare,
    ast.If, ast.For, ast.While, ast.Break, ast.Continue, ast.Pass, ast.List,
    ast.Tuple, ast.Set, ast.Dict, ast.Subscript, ast.Slice, ast.Call, ast.keyword,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
    ast.USub, ast.UAdd, ast.Not, ast.And, ast.Or, ast.Eq, ast.NotEq, ast.Lt,
    ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn,
}


class SandboxPolicyError(ValueError):
    """Raised when user/LLM code violates the computation-only AST policy."""


def validate_code(code: str) -> None:
    if not isinstance(code, str) or not code.strip():
        raise SandboxPolicyError("No Python code was provided.")
    if len(code) > _MAX_CODE_CHARS:
        raise SandboxPolicyError("Code exceeds the 20,000 character safety limit.")
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        raise SandboxPolicyError(f"Python syntax error: {exc.msg}") from exc
    nodes = list(ast.walk(tree))
    if len(nodes) > _MAX_AST_NODES:
        raise SandboxPolicyError("Program is too complex for the sandbox.")
    for node in nodes:
        if type(node) not in _ALLOWED_NODES:
            raise SandboxPolicyError(
                f"Sandbox policy blocks {type(node).__name__}. Imports, attributes, files, and network access are not available."
            )
        if isinstance(node, ast.Name) and (
            node.id.startswith("__") or node.id in {"globals", "locals", "vars", "help", "dir"}
        ):
            raise SandboxPolicyError("Sandbox policy blocks reflective Python names.")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in _SAFE_CALLS:
                raise SandboxPolicyError("Sandbox policy blocks this function call.")


def _limit_resources() -> None:
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
        resource.setrlimit(resource.RLIMIT_AS, (128 * 1024 * 1024, 128 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_FSIZE, (_MAX_OUTPUT_BYTES, _MAX_OUTPUT_BYTES))
        resource.setrlimit(resource.RLIMIT_NPROC, (16, 16))
        resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
    except Exception:
        pass


def execute_sandboxed(code: str) -> Dict[str, Any]:
    validate_code(code)
    with tempfile.TemporaryDirectory(prefix="lambda-sandbox-") as temp_dir:
        root = Path(temp_dir)
        script = root / "program.py"
        stdout_path = root / "stdout.txt"
        stderr_path = root / "stderr.txt"
        script.write_text(code, encoding="utf-8")
        with stdout_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
            try:
                proc = subprocess.run(
                    [sys.executable, "-I", "-S", str(script)],
                    stdin=subprocess.DEVNULL,
                    stdout=stdout,
                    stderr=stderr,
                    cwd=temp_dir,
                    env={"PATH": os.environ.get("PATH", "")},
                    timeout=4,
                    check=False,
                    close_fds=True,
                    start_new_session=True,
                    preexec_fn=_limit_resources if os.name == "posix" else None,
                )
            except subprocess.TimeoutExpired:
                return {
                    "statusCode": 200,
                    "output": "Execution timed out after 4 seconds.",
                    "exit_code": 124,
                    "timed_out": True,
                }
        stdout_text = stdout_path.read_bytes()[:_MAX_OUTPUT_BYTES].decode("utf-8", errors="replace").strip()
        stderr_text = stderr_path.read_bytes()[:_MAX_OUTPUT_BYTES].decode("utf-8", errors="replace").strip()
        if proc.returncode == 0:
            return {
                "statusCode": 200,
                "output": stdout_text or "[Execution completed with no output]",
                "exit_code": 0,
                "timed_out": False,
            }
        detail = stderr_text or stdout_text or "The sandbox process exited without diagnostic output."
        return {
            "statusCode": 200,
            "output": f"Runtime error (exit {proc.returncode}):\n{detail}",
            "exit_code": proc.returncode,
            "timed_out": False,
        }


def lambda_handler(event: Dict[str, Any], _context: Any = None) -> Dict[str, Any]:
    """AWS Lambda entrypoint supporting direct invoke and JSON body payloads."""
    payload = event or {}
    if isinstance(payload.get("body"), str):
        try:
            payload = json.loads(payload["body"])
        except json.JSONDecodeError:
            return {"statusCode": 422, "detail": "Invalid JSON request body."}
    code = payload.get("code", "")
    try:
        return execute_sandboxed(code)
    except SandboxPolicyError as exc:
        return {"statusCode": 422, "detail": str(exc)}
