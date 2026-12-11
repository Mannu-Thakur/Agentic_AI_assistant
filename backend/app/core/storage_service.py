"""
app/core/storage_service.py — Unified Local + Amazon S3 Storage Adapter.

Preserves local disk storage in development and zero-config deployments while
enabling durable Amazon S3 persistence (uploads + generated artifacts) whenever
AWS_S3_BUCKET is configured.

Because document parsers (PyMuPDF, pypdf, python-docx, pdf2image, pandas) expect
a local filesystem path, materialize_file() transparently provides a local path
for disk-backed files or streams S3 objects to a temporary file that is cleaned
up automatically upon context exit.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Optional, Tuple

from app.core.aws_iam import get_aws_client, is_boto3_available
from app.core.config import settings

logger = logging.getLogger("app.core.storage_service")

_S3_URI_PREFIX = "s3://"
_SAFE_KEY_PART_RE = re.compile(r"[^A-Za-z0-9._-]")


def is_s3_uri(path: Optional[str]) -> bool:
    return bool(path and path.startswith(_S3_URI_PREFIX))


def parse_s3_uri(uri: str) -> Tuple[str, str]:
    """Split s3://bucket/key into (bucket, key)."""
    if not is_s3_uri(uri):
        raise ValueError(f"Not an S3 URI: {uri!r}")
    without_scheme = uri[len(_S3_URI_PREFIX):]
    if "/" not in without_scheme:
        raise ValueError(f"Invalid S3 URI missing key: {uri!r}")
    bucket, key = without_scheme.split("/", 1)
    if not bucket or not key:
        raise ValueError(f"Invalid S3 URI: {uri!r}")
    return bucket, key


def build_s3_uri(bucket: str, key: str) -> str:
    return f"{_S3_URI_PREFIX}{bucket}/{key.lstrip('/')}"


def s3_enabled() -> bool:
    return bool(getattr(settings, "AWS_S3_BUCKET", None) and str(settings.AWS_S3_BUCKET).strip())


def _sanitize_key_part(value: str) -> str:
    cleaned = _SAFE_KEY_PART_RE.sub("_", (value or "").strip()).strip(".")
    return cleaned or "item"


def build_s3_key(*parts: str) -> str:
    prefix = (getattr(settings, "AWS_S3_PREFIX", "") or "").strip("/")
    safe_parts = [_sanitize_key_part(p) for p in parts if p]
    if prefix:
        return "/".join([prefix, *safe_parts])
    return "/".join(safe_parts)


def _local_fallback_candidate(storage_path: Optional[str]) -> Optional[str]:
    """Check storage_path and UPLOAD_DIR/<basename> on local disk."""
    if not storage_path or is_s3_uri(storage_path):
        return None
    if os.path.exists(storage_path):
        return storage_path
    fallback = os.path.join(settings.UPLOAD_DIR, os.path.basename(storage_path))
    if os.path.exists(fallback):
        return fallback
    return None


class StorageService:
    """Unified storage service backed by local disk and/or Amazon S3."""

    @staticmethod
    def _client():
        if not is_boto3_available():
            raise RuntimeError("AWS S3 is configured (AWS_S3_BUCKET) but boto3 is not installed.")
        return get_aws_client("s3", connect_timeout=5.0, read_timeout=30.0, max_attempts=3)

    @classmethod
    async def put_bytes(
        cls,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        bucket: Optional[str] = None,
    ) -> str:
        target_bucket = (bucket or settings.AWS_S3_BUCKET or "").strip()
        if not target_bucket:
            raise RuntimeError("AWS_S3_BUCKET is not configured.")

        def _upload() -> str:
            client = cls._client()
            client.put_object(
                Bucket=target_bucket,
                Key=key,
                Body=data,
                ContentType=content_type or "application/octet-stream",
                ServerSideEncryption="AES256",
            )
            return build_s3_uri(target_bucket, key)

        return await asyncio.to_thread(_upload)

    @classmethod
    async def get_bytes(cls, s3_uri: str) -> bytes:
        bucket, key = parse_s3_uri(s3_uri)

        def _download() -> bytes:
            client = cls._client()
            resp = client.get_object(Bucket=bucket, Key=key)
            body = resp["Body"]
            try:
                return body.read()
            finally:
                body.close()

        return await asyncio.to_thread(_download)

    @classmethod
    async def save_upload(
        cls,
        local_path: str,
        data: bytes,
        *,
        user_id: str,
        unique_filename: str,
        content_type: str = "application/octet-stream",
    ) -> str:
        """Persist an uploaded file to local disk and (if enabled) upload to S3.

        Returns the canonical storage_path (s3://... when S3 is enabled, otherwise local_path).
        """
        os.makedirs(os.path.dirname(local_path), exist_ok=True)
        with open(local_path, "wb") as fh:
            fh.write(data)

        if not s3_enabled():
            return local_path

        key = build_s3_key("uploads", str(user_id), unique_filename)
        return await cls.put_bytes(key, data, content_type=content_type)

    @staticmethod
    def cleanup_local_scratch(local_path: Optional[str], canonical_storage_path: Optional[str]) -> None:
        """Remove temporary local scratch copy once canonical storage is safely in S3."""
        if not local_path or not is_s3_uri(canonical_storage_path):
            return
        if local_path != canonical_storage_path and os.path.exists(local_path):
            try:
                os.remove(local_path)
            except Exception as exc:
                logger.warning("[Storage] Failed to clean local scratch %s: %s", local_path, exc)

    @classmethod
    async def async_exists(cls, storage_path: Optional[str]) -> bool:
        if not storage_path:
            return False
        if _local_fallback_candidate(storage_path) is not None:
            return True
        if not is_s3_uri(storage_path):
            return False

        bucket, key = parse_s3_uri(storage_path)

        def _head() -> bool:
            from botocore.exceptions import BotoCoreError, ClientError
            try:
                cls._client().head_object(Bucket=bucket, Key=key)
                return True
            except (ClientError, BotoCoreError):
                return False

        return await asyncio.to_thread(_head)

    @classmethod
    async def delete_file(cls, storage_path: Optional[str]) -> None:
        if not storage_path:
            return
        local_candidate = _local_fallback_candidate(storage_path)
        if local_candidate:
            try:
                os.remove(local_candidate)
            except Exception as exc:
                logger.error("Failed to delete local file %s: %s", local_candidate, exc)

        if is_s3_uri(storage_path):
            bucket, key = parse_s3_uri(storage_path)

            def _del() -> None:
                from botocore.exceptions import BotoCoreError, ClientError
                try:
                    cls._client().delete_object(Bucket=bucket, Key=key)
                except (ClientError, BotoCoreError) as exc:
                    logger.error("Failed to delete S3 object %s: %s", storage_path, exc)

            await asyncio.to_thread(_del)

    @classmethod
    @asynccontextmanager
    async def materialize_file(
        cls,
        storage_path: str,
        *,
        suffix: str = "",
        local_hint_path: Optional[str] = None,
    ) -> AsyncIterator[str]:
        """Yield a readable local file path for either disk or S3-backed storage."""
        if local_hint_path and os.path.exists(local_hint_path):
            yield local_hint_path
            return

        local_candidate = _local_fallback_candidate(storage_path)
        if local_candidate:
            yield local_candidate
            return

        if not is_s3_uri(storage_path):
            raise FileNotFoundError(f"File missing on disk: {storage_path}")

        data = await cls.get_bytes(storage_path)
        ext = suffix or Path(parse_s3_uri(storage_path)[1]).suffix
        fd, temp_path = tempfile.mkstemp(prefix="s3-materialize-", suffix=ext)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            yield temp_path
        finally:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except Exception as exc:
                    logger.warning("[Storage] Failed to remove temp file %s: %s", temp_path, exc)

    @classmethod
    async def stream_file(cls, storage_path: str, chunk_size: int = 65_536) -> AsyncIterator[bytes]:
        """Async byte-chunk generator for streaming local or S3 files in HTTP responses."""
        if is_s3_uri(storage_path):
            data = await cls.get_bytes(storage_path)
            for idx in range(0, len(data), chunk_size):
                yield data[idx : idx + chunk_size]
            return

        local_candidate = _local_fallback_candidate(storage_path)
        if not local_candidate:
            raise FileNotFoundError(f"File missing on disk: {storage_path}")
        with open(local_candidate, "rb") as fh:
            while True:
                chunk = await asyncio.to_thread(fh.read, chunk_size)
                if not chunk:
                    break
                yield chunk

    @classmethod
    async def generate_presigned_url(
        cls,
        storage_path: Optional[str],
        *,
        filename: Optional[str] = None,
        expires_in: Optional[int] = None,
    ) -> Optional[str]:
        """Generate a time-limited S3 presigned download URL for s3:// URIs."""
        if not is_s3_uri(storage_path):
            return None
        bucket, key = parse_s3_uri(storage_path or "")
        ttl = int(expires_in or settings.AWS_S3_PRESIGNED_TTL_SECONDS or 300)
        ttl = max(30, min(ttl, 3600))
        params = {"Bucket": bucket, "Key": key}
        if filename:
            safe_disp_name = _sanitize_key_part(filename)
            params["ResponseContentDisposition"] = f'attachment; filename="{safe_disp_name}"'

        def _sign() -> str:
            return cls._client().generate_presigned_url(
                "get_object",
                Params=params,
                ExpiresIn=ttl,
            )

        return await asyncio.to_thread(_sign)


storage_service = StorageService()
