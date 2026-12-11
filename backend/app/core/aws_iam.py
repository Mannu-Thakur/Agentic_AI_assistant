"""
app/core/aws_iam.py — Centralized AWS IAM session & client factory.

Uses the standard AWS SDK default credential provider chain (ECS Task Role,
EC2 Instance Profile via IMDSv2, Lambda Execution Role, or standard local AWS
profiles/env) so zero static IAM credentials need to be embedded in app config.
All boto3 imports are lazy so environments without AWS integrations stay fast
and unaffected.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
from typing import Any, Dict, Optional

from app.core.config import settings

logger = logging.getLogger("app.core.aws_iam")

_lock = threading.Lock()
_session = None
_clients: Dict[tuple, Any] = {}


def is_boto3_available() -> bool:
    """Return True if boto3 and botocore are importable in this runtime."""
    try:
        import boto3  # noqa: F401
        import botocore  # noqa: F401
        return True
    except ImportError:
        return False


def get_aws_region() -> str:
    """Resolve the active AWS region from app settings or standard AWS env vars."""
    return (
        settings.AWS_REGION
        or os.getenv("AWS_REGION")
        or os.getenv("AWS_DEFAULT_REGION")
        or "us-east-1"
    )


def get_aws_session():
    """Return a cached boto3 Session relying on IAM roles / standard credential chain."""
    global _session
    if _session is not None:
        return _session
    with _lock:
        if _session is None:
            import boto3
            _session = boto3.session.Session(region_name=get_aws_region())
        return _session


def get_aws_client(
    service_name: str,
    *,
    connect_timeout: float = 5.0,
    read_timeout: float = 15.0,
    max_attempts: int = 3,
):
    """Return a cached thread-safe boto3 service client with standard retry & timeouts."""
    cache_key = (service_name, get_aws_region(), connect_timeout, read_timeout, max_attempts)
    client = _clients.get(cache_key)
    if client is not None:
        return client
    with _lock:
        client = _clients.get(cache_key)
        if client is None:
            from botocore.config import Config
            cfg = Config(
                region_name=get_aws_region(),
                connect_timeout=connect_timeout,
                read_timeout=read_timeout,
                retries={"max_attempts": max_attempts, "mode": "standard"},
            )
            client = get_aws_session().client(service_name, config=cfg)
            _clients[cache_key] = client
        return client


def reset_aws_clients() -> None:
    """Clear cached AWS session and clients (primarily for test isolation)."""
    global _session
    with _lock:
        _session = None
        _clients.clear()


async def verify_iam_identity() -> Dict[str, Any]:
    """Check IAM role / STS identity asynchronously without raising on failure."""
    if not is_boto3_available():
        return {"status": "unavailable", "reason": "boto3_not_installed"}

    def _probe() -> Dict[str, Any]:
        from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
        try:
            sts = get_aws_client("sts", connect_timeout=2.0, read_timeout=3.0, max_attempts=1)
            ident = sts.get_caller_identity()
            return {
                "status": "authenticated",
                "account": ident.get("Account"),
                "arn": ident.get("Arn"),
                "region": get_aws_region(),
            }
        except NoCredentialsError:
            return {"status": "unconfigured", "region": get_aws_region()}
        except (ClientError, BotoCoreError) as exc:
            return {"status": "unavailable", "error": type(exc).__name__, "region": get_aws_region()}
        except Exception as exc:
            return {"status": "unavailable", "error": type(exc).__name__, "region": get_aws_region()}

    return await asyncio.to_thread(_probe)
