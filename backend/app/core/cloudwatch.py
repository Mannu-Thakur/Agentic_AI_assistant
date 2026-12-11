"""
app/core/cloudwatch.py — Non-blocking Amazon CloudWatch metrics & EMF emitter.

Two complementary mechanisms:
  1. Embedded Metric Format (EMF) JSON log lines written to stdout when
     AWS_CLOUDWATCH_METRICS_ENABLED=true. CloudWatch Logs automatically parses
     EMF payloads into custom CloudWatch metrics with zero network overhead on
     the request path.
  2. Explicit async PutMetricData publisher (publish_runtime_metrics_to_cloudwatch)
     for scheduled / health-check metric snapshots via IAM role credentials.

Both helpers fail open so CloudWatch issues never degrade user requests.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Dict, List, Optional, Sequence

from app.core.aws_iam import get_aws_client, is_boto3_available
from app.core.config import settings

logger = logging.getLogger("app.core.cloudwatch")


def build_emf_payload(
    *,
    metrics: Sequence[tuple[str, float, str]],
    dimensions: Optional[Dict[str, str]] = None,
    extra_fields: Optional[Dict[str, Any]] = None,
    namespace: Optional[str] = None,
) -> Dict[str, Any]:
    """Construct a CloudWatch Embedded Metric Format (EMF) v1 dictionary."""
    ns = namespace or settings.AWS_CLOUDWATCH_NAMESPACE or "OmniAgenticWorkspace"
    dim_map = {str(k): str(v) for k, v in (dimensions or {}).items() if v is not None}
    dim_keys = list(dim_map.keys())

    metric_defs = [
        {"Name": name, "Unit": unit}
        for name, _val, unit in metrics
    ]
    payload: Dict[str, Any] = {
        "_aws": {
            "Timestamp": int(time.time() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": ns,
                    "Dimensions": [dim_keys] if dim_keys else [[]],
                    "Metrics": metric_defs,
                }
            ],
        },
        **dim_map,
    }
    for name, val, _unit in metrics:
        payload[name] = val
    if extra_fields:
        payload.update(extra_fields)
    return payload


def emit_emf_metric(
    *,
    metrics: Sequence[tuple[str, float, str]],
    dimensions: Optional[Dict[str, str]] = None,
    extra_fields: Optional[Dict[str, Any]] = None,
    namespace: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Emit an EMF metric log line when CloudWatch metrics are enabled."""
    if not settings.AWS_CLOUDWATCH_METRICS_ENABLED or not metrics:
        return None
    try:
        payload = build_emf_payload(
            metrics=metrics,
            dimensions=dimensions,
            extra_fields=extra_fields,
            namespace=namespace,
        )
        logger.info(json.dumps(payload))
        return payload
    except Exception as exc:
        logger.debug("CloudWatch EMF emission skipped: %s", type(exc).__name__)
        return None


def _build_runtime_metric_data() -> List[Dict[str, Any]]:
    """Collect current in-memory request and provider metrics for CloudWatch PutMetricData."""
    from app.core.metrics import metrics_collector
    from app.providers.provider_metrics import provider_metrics

    env_dim = {"Name": "Environment", "Value": settings.ENVIRONMENT}
    items: List[Dict[str, Any]] = []

    with metrics_collector.lock:
        total_requests = sum(metrics_collector.request_counter.values())
        error_5xx = sum(
            count
            for (_m, _p, status), count in metrics_collector.request_counter.items()
            if int(status) >= 500
        )
        durations = list(metrics_collector.request_durations)
        db_errors = metrics_collector.db_errors

    avg_latency = (sum(durations) / len(durations)) if durations else 0.0
    items.extend([
        {"MetricName": "HttpRequestsTotal", "Dimensions": [env_dim], "Value": float(total_requests), "Unit": "Count"},
        {"MetricName": "Http5xxTotal", "Dimensions": [env_dim], "Value": float(error_5xx), "Unit": "Count"},
        {"MetricName": "HttpLatencyAvgMs", "Dimensions": [env_dim], "Value": round(avg_latency, 2), "Unit": "Milliseconds"},
        {"MetricName": "DbConnectionErrors", "Dimensions": [env_dim], "Value": float(db_errors), "Unit": "Count"},
    ])

    summary = provider_metrics.get_summary().get("providers", {})
    for pname, stats in summary.items():
        p_dims = [env_dim, {"Name": "Provider", "Value": str(pname)}]
        items.extend([
            {"MetricName": "ProviderCallsTotal", "Dimensions": p_dims, "Value": float(stats.get("total_calls", 0)), "Unit": "Count"},
            {"MetricName": "ProviderFailuresTotal", "Dimensions": p_dims, "Value": float(stats.get("failures", 0)), "Unit": "Count"},
            {"MetricName": "ProviderRateLimitHits", "Dimensions": p_dims, "Value": float(stats.get("rate_limit_hits", 0)), "Unit": "Count"},
        ])
    return items


async def publish_runtime_metrics_to_cloudwatch() -> Dict[str, Any]:
    """Push a batched snapshot of runtime metrics to CloudWatch PutMetricData."""
    if not settings.AWS_CLOUDWATCH_METRICS_ENABLED:
        return {"status": "disabled"}
    if not is_boto3_available():
        return {"status": "skipped", "reason": "boto3_not_installed"}

    metric_data = _build_runtime_metric_data()
    if not metric_data:
        return {"status": "empty", "published": 0}

    def _send() -> Dict[str, Any]:
        from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError
        try:
            cw = get_aws_client("cloudwatch", connect_timeout=3.0, read_timeout=5.0, max_attempts=2)
            ns = settings.AWS_CLOUDWATCH_NAMESPACE or "OmniAgenticWorkspace"
            published = 0
            # CloudWatch PutMetricData allows up to 1000 metrics per call; batch at 20 safely.
            for idx in range(0, len(metric_data), 20):
                batch = metric_data[idx : idx + 20]
                cw.put_metric_data(Namespace=ns, MetricData=batch)
                published += len(batch)
            return {"status": "ok", "published": published, "namespace": ns}
        except NoCredentialsError:
            return {"status": "unconfigured", "published": 0}
        except (ClientError, BotoCoreError) as exc:
            logger.warning("CloudWatch PutMetricData failed (non-fatal): %s", type(exc).__name__)
            return {"status": "error", "error": type(exc).__name__, "published": 0}
        except Exception as exc:
            logger.warning("CloudWatch PutMetricData unexpected failure: %s", type(exc).__name__)
            return {"status": "error", "error": type(exc).__name__, "published": 0}

    return await asyncio.to_thread(_send)
