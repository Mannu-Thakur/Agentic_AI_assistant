"""
tests/test_aws_integrations.py — Verification suite for all integrated AWS features:
  1. IAM (role-based boto3 clients + STS probe + graceful fallback)
  2. RDS (PostgreSQL TLS normalization + Alembic sync args + read-only SQL guard)
  3. CloudWatch (EMF structured payload + PutMetricData stubbed batching)
  4. S3 (StorageService + documents upload/download/retry/delete + ArtifactStore sync)
  5. Lambda (standalone aws_lambda_sandbox handler + python_sandbox lambda mode)
  6. ELB / ALB (trusted X-Forwarded-For extraction + SSE keepalive heartbeats)
  7. Deployment templates (CloudFormation + EC2 compose override structural checks)
"""

from __future__ import annotations

import asyncio
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import boto3
import httpx
import pytest
from botocore.stub import Stubber
from starlette.requests import Request

from app.agents.artifacts import ArtifactStore
from app.agents.job_queue import Job, JobEvent, JobQueue
from app.aws_lambda_sandbox import lambda_handler
from app.core import aws_iam, cloudwatch, database, storage_service
from app.core.config import settings
from app.core.database import get_db
from app.main import _resolve_client_ip, app
from app.tools.local_tools import python_sandbox


@pytest.fixture(autouse=True)
def _reset_aws():
    aws_iam.reset_aws_clients()
    yield
    aws_iam.reset_aws_clients()


# ── 1. AWS IAM ────────────────────────────────────────────────────────────────

@pytest.mark.anyio
async def test_iam_verify_identity_with_stubbed_sts():
    sts_client = boto3.client("sts", region_name="us-east-1")
    with Stubber(sts_client) as stubber:
        stubber.add_response(
            "get_caller_identity",
            {
                "UserId": "AROAIAMTESTUSERID",
                "Account": "123456789012",
                "Arn": "arn:aws:sts::123456789012:assumed-role/ECSWorkspaceTaskRole/task1",
            },
        )
        with patch("app.core.aws_iam.get_aws_client", return_value=sts_client):
            info = await aws_iam.verify_iam_identity()

    assert info["status"] == "authenticated"
    assert info["account"] == "123456789012"
    assert "ECSWorkspaceTaskRole" in info["arn"]


@pytest.mark.anyio
async def test_iam_verify_identity_fails_open_when_unconfigured():
    from botocore.exceptions import NoCredentialsError

    def _raise_no_creds(*_args, **_kwargs):
        raise NoCredentialsError()

    with patch("app.core.aws_iam.get_aws_client", side_effect=_raise_no_creds):
        info = await aws_iam.verify_iam_identity()

    assert info["status"] == "unconfigured"


# ── 2. Amazon RDS (PostgreSQL) ────────────────────────────────────────────────

def test_rds_async_ssl_param_stripping_and_auto_tls(monkeypatch):
    raw_url = "postgresql+asyncpg://ai_user:pw@mydb.abc123.us-east-1.rds.amazonaws.com:5432/ai_workspace_db?sslmode=require&channel_binding=require"
    cleaned, tls = database._strip_asyncpg_ssl_params(raw_url)
    assert tls is True
    assert "sslmode=" not in cleaned
    assert "channel_binding=" not in cleaned
    assert cleaned.endswith("/ai_workspace_db")

    # Even without ?sslmode=require, RDS endpoints trigger TLS automatically
    raw_rds = "postgresql+asyncpg://ai_user:pw@mydb.abc123.us-east-1.rds.amazonaws.com:5432/ai_workspace_db"
    _, tls_rds = database._strip_asyncpg_ssl_params(raw_rds)
    assert tls_rds is True

    monkeypatch.setattr(
        settings,
        "DATABASE_URL",
        "postgresql://ai_user:pw@mydb.abc123.us-east-1.rds.amazonaws.com:5432/ai_workspace_db",
    )
    async_engine = database._build_async_engine()
    sync_engine = database._build_sync_engine()
    assert async_engine is not None
    assert sync_engine is not None


@pytest.mark.anyio
async def test_rds_execute_sql_rejects_sqlite_pragma_on_postgres():
    from app.tools.advanced_tools import execute_sql

    fake_db = AsyncMock()
    fake_db.bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    fake_cm = AsyncMock()
    fake_cm.__aenter__.return_value = fake_db
    fake_cm.__aexit__.return_value = False

    with patch("app.core.database.AsyncSessionLocal", return_value=fake_cm):
        res = await execute_sql("PRAGMA table_info(users)")

    assert "PRAGMA is SQLite-only" in res
    fake_db.execute.assert_not_awaited()


# ── 3. Amazon CloudWatch ──────────────────────────────────────────────────────

def test_cloudwatch_emf_payload_and_toggle(monkeypatch, caplog):
    monkeypatch.setattr(settings, "AWS_CLOUDWATCH_METRICS_ENABLED", False)
    assert cloudwatch.emit_emf_metric(metrics=[("TestMetric", 1.0, "Count")]) is None

    monkeypatch.setattr(settings, "AWS_CLOUDWATCH_METRICS_ENABLED", True)
    monkeypatch.setattr(settings, "AWS_CLOUDWATCH_NAMESPACE", "TestWorkspaceNS")
    with caplog.at_level("INFO", logger="app.core.cloudwatch"):
        payload = cloudwatch.emit_emf_metric(
            metrics=[("AgentTotalLatencyMs", 123.4, "Milliseconds")],
            dimensions={"LLMProvider": "gemini"},
        )
    assert payload is not None
    assert payload["_aws"]["CloudWatchMetrics"][0]["Namespace"] == "TestWorkspaceNS"
    assert payload["AgentTotalLatencyMs"] == 123.4
    assert payload["LLMProvider"] == "gemini"


@pytest.mark.anyio
async def test_cloudwatch_put_metric_data_stubbed(monkeypatch):
    monkeypatch.setattr(settings, "AWS_CLOUDWATCH_METRICS_ENABLED", True)
    monkeypatch.setattr(settings, "AWS_CLOUDWATCH_NAMESPACE", "TestWorkspaceNS")
    cw_client = boto3.client("cloudwatch", region_name="us-east-1")
    with Stubber(cw_client) as stubber:
        stubber.add_response("put_metric_data", {})
        with patch("app.core.cloudwatch.get_aws_client", return_value=cw_client):
            res = await cloudwatch.publish_runtime_metrics_to_cloudwatch()

    assert res["status"] == "ok"
    assert res["published"] >= 4
    assert res["namespace"] == "TestWorkspaceNS"


# ── 4. Amazon S3 Storage Adapter ──────────────────────────────────────────────

@pytest.mark.anyio
async def test_s3_storage_materialize_and_presign(monkeypatch):
    monkeypatch.setattr(settings, "AWS_S3_BUCKET", "my-workspace-bucket")
    monkeypatch.setattr(settings, "AWS_S3_PREFIX", "prod")

    s3_client = boto3.client(
        "s3",
        region_name="us-east-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )
    payload_bytes = b"Quarterly revenue rose 24% year-over-year."

    with Stubber(s3_client) as stubber:
        stubber.add_response(
            "put_object",
            {"ETag": '"abc123"'},
            {
                "Bucket": "my-workspace-bucket",
                "Key": "prod/uploads/user1/sample.txt",
                "Body": payload_bytes,
                "ContentType": "text/plain",
                "ServerSideEncryption": "AES256",
            },
        )
        stubber.add_response(
            "get_object",
            {"Body": io.BytesIO(payload_bytes)},
            {"Bucket": "my-workspace-bucket", "Key": "prod/uploads/user1/sample.txt"},
        )
        stubber.add_response(
            "head_object",
            {"ContentLength": len(payload_bytes)},
            {"Bucket": "my-workspace-bucket", "Key": "prod/uploads/user1/sample.txt"},
        )
        stubber.add_response(
            "delete_object",
            {},
            {"Bucket": "my-workspace-bucket", "Key": "prod/uploads/user1/sample.txt"},
        )
        with patch.object(storage_service.StorageService, "_client", return_value=s3_client):
            uri = await storage_service.storage_service.put_bytes(
                storage_service.build_s3_key("uploads", "user1", "sample.txt"),
                payload_bytes,
                content_type="text/plain",
            )
            assert uri == "s3://my-workspace-bucket/prod/uploads/user1/sample.txt"

            temp_path_seen = None
            async with storage_service.storage_service.materialize_file(uri, suffix=".txt") as local_p:
                temp_path_seen = local_p
                assert os.path.exists(local_p)
                assert Path(local_p).read_bytes() == payload_bytes
            assert temp_path_seen is not None and not os.path.exists(temp_path_seen)

            assert await storage_service.storage_service.async_exists(uri) is True
            presigned = await storage_service.storage_service.generate_presigned_url(
                uri, filename="report.txt"
            )
            assert presigned is not None and "my-workspace-bucket" in presigned
            await storage_service.storage_service.delete_file(uri)


@pytest.mark.anyio
async def test_s3_document_upload_download_delete_api(override_get_db, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "AWS_S3_BUCKET", "docs-bucket")
    monkeypatch.setattr(settings, "AWS_S3_PREFIX", "")
    monkeypatch.setattr(settings, "UPLOAD_DIR", str(tmp_path / "uploads"))

    mem_bucket: dict[str, bytes] = {}

    async def fake_put_bytes(key: str, data: bytes, **_kwargs) -> str:
        mem_bucket[key] = data
        return f"s3://docs-bucket/{key}"

    async def fake_get_bytes(uri: str) -> bytes:
        _, key = storage_service.parse_s3_uri(uri)
        return mem_bucket[key]

    async def fake_async_exists(path: str) -> bool:
        if storage_service.is_s3_uri(path):
            _, key = storage_service.parse_s3_uri(path)
            return key in mem_bucket
        return os.path.exists(path)

    async def fake_delete_file(path: str) -> None:
        if storage_service.is_s3_uri(path):
            _, key = storage_service.parse_s3_uri(path)
            mem_bucket.pop(key, None)

    app.dependency_overrides[get_db] = override_get_db
    with patch.object(storage_service.StorageService, "put_bytes", side_effect=fake_put_bytes), \
         patch.object(storage_service.StorageService, "get_bytes", side_effect=fake_get_bytes), \
         patch.object(storage_service.StorageService, "async_exists", side_effect=fake_async_exists), \
         patch.object(storage_service.StorageService, "delete_file", side_effect=fake_delete_file), \
         patch("app.api.documents.ParserService.process_document_ingestion", new=AsyncMock(return_value=None)):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            await ac.post("/api/v1/auth/register", json={
                "email": "s3doc@example.com", "password": "S3Password1!", "full_name": "S3"
            })
            tok = (await ac.post("/api/v1/auth/login", json={
                "email": "s3doc@example.com", "password": "S3Password1!"
            })).json()["access_token"]
            headers = {"Authorization": f"Bearer {tok}"}

            file_bytes = b"S3 durable document integration body."
            up = await ac.post(
                "/api/v1/documents/upload",
                headers=headers,
                files={"file": ("cloud_notes.txt", io.BytesIO(file_bytes), "text/plain")},
            )
            assert up.status_code == 201
            doc_id = up.json()["id"]
            await asyncio.sleep(0.05)  # allow background ingestion + local scratch cleanup
            assert len(mem_bucket) == 1

            dl = await ac.get(f"/api/v1/documents/{doc_id}/download", headers=headers)
            assert dl.status_code == 200
            assert dl.content == file_bytes

            dele = await ac.delete(f"/api/v1/documents/{doc_id}", headers=headers)
            assert dele.status_code == 204
            assert len(mem_bucket) == 0


@pytest.mark.anyio
async def test_artifact_store_s3_sync_and_restore(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "AWS_S3_BUCKET", "artifact-bucket")
    monkeypatch.setattr(settings, "AWS_S3_PREFIX", "")
    mem_bucket: dict[str, bytes] = {}

    async def fake_put_bytes(key: str, data: bytes, **_kwargs) -> str:
        mem_bucket[key] = data
        return f"s3://artifact-bucket/{key}"

    async def fake_get_bytes(uri: str) -> bytes:
        _, key = storage_service.parse_s3_uri(uri)
        return mem_bucket[key]

    async def fake_delete_file(path: str) -> None:
        if storage_service.is_s3_uri(path):
            _, key = storage_service.parse_s3_uri(path)
            mem_bucket.pop(key, None)

    fake_s3_client = MagicMock()
    fake_s3_client.get_object.side_effect = lambda Bucket, Key: {
        "Body": io.BytesIO(mem_bucket[Key])
    }

    with patch.object(storage_service.StorageService, "put_bytes", side_effect=fake_put_bytes), \
         patch.object(storage_service.StorageService, "get_bytes", side_effect=fake_get_bytes), \
         patch.object(storage_service.StorageService, "delete_file", side_effect=fake_delete_file), \
         patch.object(storage_service.StorageService, "_client", return_value=fake_s3_client):
        store1 = ArtifactStore(tmp_path / "run1", enable_s3=True)
        art = await store1.create(
            artifact_type="report",
            content="# Cloud Report\nAll metrics healthy.",
            agent="web_research",
            user_id="user_s3",
            session_id="sess_s3",
            filename="cloud_report.md",
        )
        assert art.metadata["s3_uri"].startswith("s3://artifact-bucket/artifacts/user_s3/sess_s3/")

        # Simulate brand-new container with empty local dir restoring from S3
        store2 = ArtifactStore(tmp_path / "run2", enable_s3=True)
        restored = store2.get(art.id)
        assert restored is not None
        assert store2.get_path(art.id) is None  # not on disk yet
        restored_path = await store2.async_get_path(art.id)
        assert restored_path is not None and restored_path.is_file()
        assert "All metrics healthy" in restored_path.read_text(encoding="utf-8")

        assert await store2.delete(art.id) is True
        assert not any(k.endswith("cloud_report.md") for k in mem_bucket)


# ── 5. AWS Lambda Isolated Code Sandbox ───────────────────────────────────────

def test_lambda_sandbox_handler_executes_safe_and_blocks_unsafe():
    ok = lambda_handler({"code": "vals = [x * 2 for x in range(4)]\nprint(sum(vals))"})
    # ListComp is not in _ALLOWED_NODES (deliberate strict computation subset) — verify loop works:
    assert ok["statusCode"] == 422

    loop_ok = lambda_handler({"code": "total = 0\nfor x in [1, 2, 3, 4]:\n    total += x\nprint(total)"})
    assert loop_ok["statusCode"] == 200
    assert loop_ok["exit_code"] == 0
    assert loop_ok["output"] == "10"

    blocked = lambda_handler({"code": "import os\nprint(os.getcwd())"})
    assert blocked["statusCode"] == 422
    assert "Import" in blocked["detail"]


@pytest.mark.anyio
async def test_python_sandbox_lambda_mode_stubbed(monkeypatch):
    monkeypatch.setattr(settings, "ENABLE_CODE_EXECUTION", True)
    monkeypatch.setattr(settings, "SANDBOX_MODE", "lambda")
    monkeypatch.setattr(settings, "AWS_LAMBDA_SANDBOX_FUNCTION", "ai-workspace-python-sandbox")

    lambda_client = boto3.client("lambda", region_name="us-east-1")
    ok_payload = json.dumps({"statusCode": 200, "output": "42", "exit_code": 0}).encode("utf-8")
    blocked_payload = json.dumps({"statusCode": 422, "detail": "Import blocked"}).encode("utf-8")

    with Stubber(lambda_client) as stubber:
        stubber.add_response(
            "invoke",
            {"StatusCode": 200, "Payload": io.BytesIO(ok_payload)},
            {
                "FunctionName": "ai-workspace-python-sandbox",
                "InvocationType": "RequestResponse",
                "Payload": json.dumps({"code": "print(6 * 7)"}).encode("utf-8"),
            },
        )
        stubber.add_response(
            "invoke",
            {"StatusCode": 200, "Payload": io.BytesIO(blocked_payload)},
            {
                "FunctionName": "ai-workspace-python-sandbox",
                "InvocationType": "RequestResponse",
                "Payload": json.dumps({"code": "import sys"}).encode("utf-8"),
            },
        )
        with patch("app.core.aws_iam.get_aws_client", return_value=lambda_client):
            res_ok = await python_sandbox("print(6 * 7)")
            res_blocked = await python_sandbox("import sys")

    assert res_ok == "42"
    assert res_blocked.startswith("Sandbox policy blocked execution:")


# ── 6. AWS ELB (ALB Proxy IP & SSE Keepalive) ────────────────────────────────

def _make_request(peer_host: str, xff: str | None = None) -> Request:
    headers = []
    if xff is not None:
        headers.append((b"x-forwarded-for", xff.encode("ascii")))
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/v1/health",
        "headers": headers,
        "client": (peer_host, 12345),
    }
    return Request(scope)


def test_elb_trusted_proxy_ip_resolution_blocks_spoofing(monkeypatch):
    monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", True)
    monkeypatch.setattr(settings, "TRUSTED_PROXY_CIDRS", "10.20.0.0/16,127.0.0.1/32")

    # Request from AWS ALB private VPC IP with spoofed left-hand IP: picks real right-most IP
    req_alb = _make_request("10.20.1.50", "8.8.8.8, 203.0.113.42")
    assert _resolve_client_ip(req_alb) == "203.0.113.42"

    # Request from untrusted public IP attempting XFF spoofing: ignores header
    req_spoof = _make_request("198.51.100.99", "127.0.0.1")
    assert _resolve_client_ip(req_spoof) == "198.51.100.99"

    # Feature disabled: always uses peer IP
    monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", False)
    assert _resolve_client_ip(req_alb) == "10.20.1.50"


@pytest.mark.anyio
async def test_mission_sse_emits_keepalive_without_advancing_event_ids():
    jq = JobQueue()
    job = Job(
        id="job-keepalive-test",
        query="test",
        user_id="u1",
        session_id="s1",
        model="gemini",
        api_keys={},
        status="running",
    )
    jq._jobs[job.id] = job

    async def _finish_later():
        await asyncio.sleep(0.12)
        job.events.append(JobEvent(event_type="mission_complete", data={"response": "done"}))
        job.status = "complete"
        job._event_signal.set()

    finisher = asyncio.create_task(_finish_later())
    seen = []
    async for ev in jq.tail_events(job.id, from_index=0, timeout=2.0, keepalive_interval=0.04):
        seen.append(ev.event_type)
    await finisher

    assert "_keepalive" in seen
    assert seen[-1] == "mission_complete"


# ── 7. AWS Deployment Blueprint Validation ────────────────────────────────────

def test_aws_deployment_templates_present_and_valid():
    repo_root = Path(__file__).resolve().parents[2]
    cfn_path = repo_root / "deploy" / "aws" / "cloudformation-vpc-alb-ecs-rds.yaml"
    lambda_cfn_path = repo_root / "deploy" / "aws" / "lambda-sandbox-template.yaml"
    ec2_compose_path = repo_root / "deploy" / "aws" / "docker-compose.ec2.yml"

    assert cfn_path.is_file()
    assert lambda_cfn_path.is_file()
    assert ec2_compose_path.is_file()

    cfn_text = cfn_path.read_text(encoding="utf-8")
    assert "DesiredCount: 1" in cfn_text
    assert "idle_timeout.timeout_seconds" in cfn_text
    assert "/api/v1/health" in cfn_text
    assert "PublicAccessBlockConfiguration:" in cfn_text
    assert "NatGateway:" in cfn_text
    assert "S3GatewayEndpoint:" in cfn_text

    ec2_text = ec2_compose_path.read_text(encoding="utf-8")
    assert "RDS_DATABASE_URL" in ec2_text
    assert "awslogs" in ec2_text
