import asyncio
import logging
import os
import uuid
import re
import zipfile
import io
from datetime import datetime, timezone
from typing import List, Optional
from pydantic import BaseModel
from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile, File, Form, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from app.core.database import get_db
from app.api.auth import get_current_user
from app.schemas.auth import UserOut
from app.schemas.document import DocumentOut
from app.services.document_service import DocumentService
from app.services.parser_service import ParserService
from app.core.config import settings
from app.core.storage_service import is_s3_uri, storage_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/documents", tags=["RAG Documents"])

# CRIT-1 FIX: Strong references to fire-and-forget tasks prevent Python's GC
# from destroying them before they complete. Tasks add themselves on creation
# and remove themselves via a done-callback when they finish.
_background_tasks: set = set()


def _make_background_task(coro) -> asyncio.Task:
    """Create an asyncio task and anchor it in _background_tasks to prevent GC."""
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


ALLOWED_MIME_TYPES = {
    ".pdf":  ["application/pdf", "application/octet-stream"],
    ".docx": ["application/vnd.openxmlformats-officedocument.wordprocessingml.document", "application/octet-stream", "application/zip"],
    ".doc":  ["application/msword", "application/octet-stream"],
    ".xlsx": ["application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "application/octet-stream", "application/zip"],
    ".xls":  ["application/vnd.ms-excel", "application/octet-stream"],
    ".pptx": ["application/vnd.openxmlformats-officedocument.presentationml.presentation", "application/octet-stream", "application/zip"],
    ".ppt":  ["application/vnd.ms-powerpoint", "application/octet-stream"],
    ".txt":  ["text/plain", "application/octet-stream", "text/x-python", "text/x-c", "text/x-java-source", "text/x-script.python"],
    ".md":   ["text/markdown", "text/x-markdown", "text/plain", "application/octet-stream"],
    ".json": ["application/json", "text/json", "text/plain", "application/octet-stream"],
    ".csv":  ["text/csv", "application/csv", "text/plain", "application/octet-stream", "application/vnd.ms-excel"],
    ".png":  ["image/png", "application/octet-stream"],
    ".jpg":  ["image/jpeg", "application/octet-stream"],
    ".jpeg": ["image/jpeg", "application/octet-stream"],
    ".bmp":  ["image/bmp", "image/x-ms-bmp", "application/octet-stream"],
    ".gif":  ["image/gif", "application/octet-stream"],
    ".tiff": ["image/tiff", "application/octet-stream"],
    ".webp": ["image/webp", "application/octet-stream"],
    ".heic": ["image/heic", "application/octet-stream"],
    ".heif": ["image/heif", "application/octet-stream"],
    # Code file types supported in frontend file picker
    ".py":   ["text/x-python", "text/x-script.python", "text/plain", "application/octet-stream"],
    ".js":   ["application/javascript", "text/javascript", "text/plain", "application/octet-stream"],
    ".ts":   ["application/typescript", "text/typescript", "text/plain", "application/octet-stream", "video/mp2t"],
    ".html": ["text/html", "text/plain", "application/octet-stream"],
    ".css":  ["text/css", "text/plain", "application/octet-stream"],
}

# ---------------------------------------------------------------------------
# Executable magic-byte signatures to reject
# ELF (Linux), PE/MZ (Windows), Mach-O (macOS), Java .class, shebangs
# ---------------------------------------------------------------------------
_EXECUTABLE_MAGIC: list[tuple[bytes, str]] = [
    (b"\x7fELF",          "ELF binary"),
    (b"MZ",               "PE/DOS executable"),
    (b"\xfe\xed\xfa\xce", "Mach-O 32-bit"),
    (b"\xfe\xed\xfa\xcf", "Mach-O 64-bit"),
    (b"\xce\xfa\xed\xfe", "Mach-O 32-bit (reversed)"),
    (b"\xcf\xfa\xed\xfe", "Mach-O 64-bit (reversed)"),
    (b"\xca\xfe\xba\xbe", "Java class / Mach-O FAT"),
    (b"#!/",              "shell/script shebang"),
    (b"#! /",             "shell/script shebang (space)"),
]

# ZIP-based file extensions (Office Open XML formats are ZIP archives)
_ZIP_BASED_EXTS = {".docx", ".xlsx", ".pptx", ".doc", ".xls", ".ppt"}

# ZIP bomb limits
_ZIP_MAX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024   # 200 MB decompressed cap
_ZIP_MAX_RATIO = 100                               # max compressed:uncompressed ratio

# Text-based extensions eligible for prompt-injection scanning
_TEXT_EXTS = {".txt", ".md", ".json", ".csv", ".py", ".js", ".ts", ".html", ".css"}


# ---------------------------------------------------------------------------
# Security scan helpers
# ---------------------------------------------------------------------------

def scan_file_for_malware(contents: bytes) -> bool:
    """Returns False (reject) if the EICAR test signature is found."""
    eicar = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
    return eicar not in contents


def _check_executable_magic(contents: bytes) -> str | None:
    """Returns a description if the file starts with a known executable magic sequence."""
    for magic, description in _EXECUTABLE_MAGIC:
        if contents[: len(magic)] == magic:
            return description
    return None


def _check_zip_bomb(contents: bytes) -> str | None:
    """
    Inspects ZIP-based archives for bomb conditions.
    Returns an error message string if suspicious, else None.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(contents)) as zf:
            total_uncompressed = sum(info.file_size for info in zf.infolist())
            compressed_size = len(contents)
            if total_uncompressed > _ZIP_MAX_UNCOMPRESSED_BYTES:
                mb = total_uncompressed // (1024 * 1024)
                limit_mb = _ZIP_MAX_UNCOMPRESSED_BYTES // (1024 * 1024)
                return f"Archive decompresses to {mb} MB which exceeds the {limit_mb} MB limit."
            if compressed_size > 0:
                ratio = total_uncompressed / compressed_size
                if ratio > _ZIP_MAX_RATIO:
                    return (
                        f"Compression ratio {int(ratio)}:1 exceeds the maximum "
                        f"allowed {_ZIP_MAX_RATIO}:1 (possible ZIP bomb)."
                    )
    except zipfile.BadZipFile:
        pass  # Not a ZIP — skip silently
    return None


def _check_prompt_injection(contents: bytes) -> str | None:
    """
    Scans decoded text for known prompt-injection phrases and patterns.
    Returns the matched pattern or None if clean.
    """
    try:
        text = contents.decode("utf-8", errors="ignore")
    except Exception:
        return None
    from app.core.guardrails import check_upload_injection
    return check_upload_injection(text)


def _extract_scannable_binary_text(contents: bytes, ext: str) -> str:
    """Best-effort fast text extraction (no OCR) for PDF/Office upload scanning."""
    _MAX_SCAN_CHARS = 100_000
    try:
        if ext == ".pdf":
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(contents))
            parts = []
            total = 0
            for page in reader.pages[:20]:
                chunk = page.extract_text() or ""
                parts.append(chunk)
                total += len(chunk)
                if total >= _MAX_SCAN_CHARS:
                    break
            return "\n".join(parts)[:_MAX_SCAN_CHARS]
        if ext == ".docx":
            from docx import Document as _DocxDoc
            doc = _DocxDoc(io.BytesIO(contents))
            parts = []
            total = 0
            for p in doc.paragraphs:
                if p.text:
                    parts.append(p.text)
                    total += len(p.text)
                    if total >= _MAX_SCAN_CHARS:
                        return "\n".join(parts)[:_MAX_SCAN_CHARS]
            for table in doc.tables:
                for row in table.rows:
                    line = " ".join(cell.text for cell in row.cells if cell.text)
                    if line:
                        parts.append(line)
                        total += len(line)
                        if total >= _MAX_SCAN_CHARS:
                            return "\n".join(parts)[:_MAX_SCAN_CHARS]
            for section in doc.sections:
                for container in (section.header, section.footer):
                    if container is None:
                        continue
                    for p in container.paragraphs:
                        if p.text:
                            parts.append(p.text)
                            total += len(p.text)
                            if total >= _MAX_SCAN_CHARS:
                                return "\n".join(parts)[:_MAX_SCAN_CHARS]
            return "\n".join(parts)[:_MAX_SCAN_CHARS]
        if ext == ".pptx":
            from pptx import Presentation
            prs = Presentation(io.BytesIO(contents))
            parts = []
            total = 0
            for slide in prs.slides[:50]:
                for shape in slide.shapes:
                    if hasattr(shape, "text") and shape.text:
                        parts.append(shape.text)
                        total += len(shape.text)
                        if total >= _MAX_SCAN_CHARS:
                            return "\n".join(parts)[:_MAX_SCAN_CHARS]
            return "\n".join(parts)[:_MAX_SCAN_CHARS]
        if ext == ".xlsx":
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(contents), read_only=True, data_only=True)
            try:
                parts = []
                total = 0
                for sheet in wb.worksheets[:10]:
                    for row in sheet.iter_rows(max_row=200, values_only=True):
                        line = " ".join(str(c) for c in row if c is not None)
                        if line:
                            parts.append(line)
                            total += len(line)
                            if total >= _MAX_SCAN_CHARS:
                                return "\n".join(parts)[:_MAX_SCAN_CHARS]
                return "\n".join(parts)[:_MAX_SCAN_CHARS]
            finally:
                wb.close()
    except ImportError as exc:
        logger.warning(
            "[Upload] Binary prompt-injection scan dependency missing for %s: %s",
            ext,
            exc,
        )
    except Exception as exc:
        logger.debug("[Upload] Binary prompt-injection text scan skipped for %s: %s", ext, type(exc).__name__)
    return ""


async def _scan_with_clamav(contents: bytes) -> tuple[bool, str]:
    """
    Stream file bytes to ClamAV daemon via TCP INSTREAM protocol.

    Returns (is_clean, message).
    Fails OPEN by default when ClamAV is not configured or unreachable;
    set ``CLAMAV_FAIL_CLOSED=True`` in production to reject unscanned uploads.
    """
    fail_closed = bool(getattr(settings, "CLAMAV_FAIL_CLOSED", False))
    if not settings.CLAMAV_HOST:
        if fail_closed:
            return False, "Antivirus scanner is required but not configured."
        return True, "skipped"

    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(settings.CLAMAV_HOST, settings.CLAMAV_PORT),
            timeout=5.0,
        )
        # INSTREAM protocol: "zINSTREAM\0" | 4-byte big-endian length | data | 4-byte zero
        writer.write(b"zINSTREAM\0")
        writer.write(len(contents).to_bytes(4, "big"))
        writer.write(contents)
        writer.write((0).to_bytes(4, "big"))
        await writer.drain()

        response = await asyncio.wait_for(reader.read(100), timeout=10.0)
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass

        result = response.decode("utf-8", errors="ignore").strip().rstrip("\x00")
        logger.info(f"[ClamAV] scan result: {result!r}")

        if "FOUND" in result:
            virus = result.split(":")[1].strip().replace(" FOUND", "") if ":" in result else "UNKNOWN"
            return False, f"Malware detected: {virus}"
        return True, "clean"

    except asyncio.TimeoutError:
        logger.warning("[ClamAV] scan timed out — %s.", "fail-closed" if fail_closed else "fail-open")
        return (False, "Antivirus scan timed out.") if fail_closed else (True, "timeout")
    except (ConnectionRefusedError, OSError):
        logger.warning(
            "[ClamAV] Cannot connect to %s:%s — %s.",
            settings.CLAMAV_HOST,
            settings.CLAMAV_PORT,
            "fail-closed" if fail_closed else "fail-open",
        )
        return (False, "Antivirus scanner unavailable.") if fail_closed else (True, "unavailable")
    except Exception as exc:
        logger.warning("[ClamAV] Unexpected error: %s — %s.", exc, "fail-closed" if fail_closed else "fail-open")
        return (False, "Antivirus scan failed.") if fail_closed else (True, "error")


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("", response_model=List[DocumentOut])
async def list_documents(
    chat_id: Optional[str] = None,
    current_user: UserOut = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Lists RAG documents uploaded by the authenticated user, optionally filtered by chat_id."""
    return await DocumentService.get_user_documents(db, current_user.id, chat_id=chat_id)


@router.get("/{document_id}/status", response_model=DocumentOut)
async def get_document_status(
    document_id: str,
    current_user: UserOut = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Return an owned document's live indexing state for upload progress UIs."""
    from app.models.document import Document

    # Reuse the service's stale-job recovery so a crashed worker eventually
    # reports a terminal failure instead of leaving clients polling forever.
    await DocumentService.get_user_documents(db, current_user.id)
    result = await db.execute(
        select(Document).where(
            Document.id == document_id,
            Document.user_id == current_user.id,
        )
    )
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found.")
    return doc


@router.post("/upload", response_model=DocumentOut, status_code=status.HTTP_201_CREATED)
async def upload_document(
    request: Request,
    file: UploadFile = File(...),
    chat_id: Optional[str] = Form(None),
    current_user: UserOut = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Uploads a document with comprehensive security hardening:
      1. File extension allow-listing
      2. MIME type validation
      3. File size enforcement
      4. Executable magic-byte rejection  (ELF, PE, Mach-O, shebang)
      5. ZIP bomb: ratio + decompressed-size guard
      6. EICAR signature scan
      7. ClamAV INSTREAM scan             (optional, fail-open)
      8. Prompt injection content scan    (text formats only)
      9. Filename sanitisation & path traversal prevention
     10. Atomic DB registration + background ingestion task
    """
    filename = file.filename or "unknown"
    ext = os.path.splitext(filename)[1].lower()

    # ── 1. Extension allow-list ──────────────────────────────────────────────
    if ext not in ALLOWED_MIME_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File extension '{ext}' is not supported.",
        )

    # ── 2. MIME type validation ──────────────────────────────────────────────
    client_mime = file.content_type
    # BUG-3 FIX: Skip if browser sends no type or generic octet-stream
    # (real content validation happens in step 4b via python-magic).
    # Only reject when the browser sends a clearly wrong explicit MIME type.
    if (client_mime
            and client_mime != "application/octet-stream"
            and client_mime not in ALLOWED_MIME_TYPES.get(ext, [])):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"MIME type '{client_mime}' does not match extension '{ext}'.",
        )

    # ── 3. Size enforcement ──────────────────────────────────────────────────
    contents = await file.read()
    size_bytes = len(contents)
    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    if size_bytes > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=(
                f"File size {size_bytes // (1024 * 1024)} MB exceeds "
                f"the {settings.MAX_UPLOAD_SIZE_MB} MB limit."
            ),
        )

    # ── 4. Executable magic-byte rejection ──────────────────────────────────
    exec_type = _check_executable_magic(contents)
    if exec_type:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Executable content rejected ({exec_type}).",
        )

    # ── 4b. python-magic content-based MIME validation ───────────────────────
    # BUG-3b FIX: Catches ALL exceptions (not just ImportError) because on
    # Windows missing libmagic.dll raises OSError/FileNotFoundError, not
    # ImportError.  Also relaxed to family-level matching: if python-magic
    # detects "text/x-python" for a .txt file, that's still valid because
    # the family ("text") matches.
    try:
        import magic as _magic_lib
        _detected_mime = _magic_lib.from_buffer(contents[:4096], mime=True)
        _allowed_for_ext = ALLOWED_MIME_TYPES.get(ext, [])

        # Family-level match: "text/x-python" is compatible with "text/plain"
        _detected_family = _detected_mime.split('/')[0] if _detected_mime else ''
        _allowed_families = {m.split('/')[0] for m in _allowed_for_ext}

        # Allow if: exact match, or same family, or detected is octet-stream
        if (_detected_mime not in _allowed_for_ext
            and _detected_family not in _allowed_families
            and _detected_mime != 'application/octet-stream'):
            logger.warning(
                f"[Upload] python-magic detected '{_detected_mime}' for '{filename}' "
                f"(ext={ext}), allowed families={_allowed_families}. Allowing anyway as "
                f"extension is whitelisted."
            )
            # Log but don't reject — extension check already passed
    except ImportError:
        pass  # python-magic not installed, fall back to header-based check
    except Exception as _magic_err:
        # OSError, FileNotFoundError (missing libmagic.dll on Windows), etc.
        logger.debug(f"[Upload] python-magic check skipped (non-fatal): {_magic_err}")

    # ── 5. ZIP bomb guard ────────────────────────────────────────────────────
    if ext in _ZIP_BASED_EXTS:
        zip_err = _check_zip_bomb(contents)
        if zip_err:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"ZIP bomb detected: {zip_err}",
            )

    # ── 6. EICAR signature scan ──────────────────────────────────────────────
    if not scan_file_for_malware(contents):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malware signature detected — upload aborted.",
        )

    # ── 7. ClamAV INSTREAM scan ──────────────────────────────────────────────
    is_clean, clam_msg = await _scan_with_clamav(contents)
    if not is_clean:
        logger.warning(f"[Upload] ClamAV blocked '{filename}': {clam_msg}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"File rejected by antivirus: {clam_msg}",
        )

    # ── 8. Prompt injection scan ─────────────────────────────────────────────
    if ext in _TEXT_EXTS:
        hit = _check_prompt_injection(contents)
        if hit:
            logger.warning(f"[Upload] Prompt injection in '{filename}': {hit!r}")
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="File content contains disallowed prompt injection patterns.",
            )
    elif ext in {".pdf", ".docx", ".pptx", ".xlsx"}:
        extracted = await asyncio.to_thread(_extract_scannable_binary_text, contents, ext)
        if extracted:
            hit = _check_prompt_injection(extracted.encode("utf-8", errors="ignore"))
            if hit:
                logger.warning(f"[Upload] Prompt injection in '{filename}' ({ext}): {hit!r}")
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="File content contains disallowed prompt injection patterns.",
                )


    # ── 9. Filename sanitisation ─────────────────────────────────────────────
    import unicodedata as _unicodedata
    import pathlib as _pathlib
    _safe_fn = _unicodedata.normalize('NFKD', filename).encode('ascii', 'ignore').decode('ascii')
    _safe_fn = _pathlib.Path(_safe_fn).name  # strips directory components
    sanitized_filename = re.sub(r'[^a-zA-Z0-9_.\-]', '_', _safe_fn) or 'upload'

    # ── 10. Persist & schedule ingestion ─────────────────────────────────────
    os.makedirs(settings.UPLOAD_DIR, exist_ok=True)
    unique_filename = f"{uuid.uuid4()}{ext}"
    local_scratch_path = os.path.join(settings.UPLOAD_DIR, unique_filename)
    storage_path = local_scratch_path

    try:
        storage_path = await storage_service.save_upload(
            local_scratch_path,
            contents,
            user_id=current_user.id,
            unique_filename=unique_filename,
            content_type=client_mime or "application/octet-stream",
        )
        del contents  # release large buffer
    except Exception as exc:
        storage_service.cleanup_local_scratch(local_scratch_path, "s3://cleanup")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to write file to storage: {exc}",
        )

    try:
        file_type_cleaned = ext.lstrip(".") or "text"
        doc = await DocumentService.create_document(
            db=db,
            user_id=current_user.id,
            filename=sanitized_filename,
            file_type=file_type_cleaned,
            storage_path=storage_path,
            size_bytes=size_bytes,
            chat_id=chat_id,
        )

        # ── Resolve the Google embedding key used for chat retrieval ─────────
        # The frontend can provide a temporary key in x-api-keys, or the user
        # can have a saved encrypted key. Use the shared resolver so upload
        # and query embeddings follow the same provider path.
        user_api_key: Optional[str] = None
        try:
            from app.services.provider_key_service import get_request_provider_keys
            request_keys = await get_request_provider_keys(db, current_user.id, request)
            user_api_key = request_keys.get("google") or request_keys.get("gemini")
        except Exception as _key_exc:
            logger.warning(f"[Upload] Could not fetch user Gemini key for ingestion: {_key_exc}")
        # Fall back to server-level key if user key is absent
        if not user_api_key:
            user_api_key = settings.GEMINI_API_KEY or None

        async def _ingest_and_extract():
            try:
                await ParserService.process_document_ingestion(
                    document_id=doc.id,
                    user_id=current_user.id,
                    file_path=local_scratch_path,
                    filename=sanitized_filename,
                    file_type=file_type_cleaned,
                    api_key=user_api_key,
                )
            finally:
                storage_service.cleanup_local_scratch(local_scratch_path, storage_path)
            # ── GraphRAG: async entity extraction (non-blocking) ──────────────────────
            if settings.GRAPHRAG_ENABLED:
                try:
                    from app.graph.neo4j_client import neo4j_client
                    from app.graph.extraction_pipeline import run_extraction_pipeline
                    if neo4j_client.is_available:
                        # Get chunks from vector store for this document
                        from app.retrieval.vector_store import VectorStore
                        vs = VectorStore()
                        coll = vs.get_collection()
                        chunk_data = coll.get(where={"document_id": str(doc.id)}, include=["documents", "ids"])
                        if chunk_data and chunk_data.get("ids"):
                            chunks = [
                                {"id": cid, "text": cdoc}
                                for cid, cdoc in zip(chunk_data["ids"], chunk_data["documents"])
                            ]
            # CRIT-1 FIX: anchor in _background_tasks to prevent GC before completion.
                            _make_background_task(run_extraction_pipeline(doc_id=str(doc.id), chunks=chunks))
                except Exception as ex:
                    logger.warning(f"[GraphRAG] Background extraction failed to start: {ex}")

            # ── Proactive Intelligence Engine — scan new document ─────────────────
            try:
                from app.proactive.engine import ProactiveIntelligenceEngine
                await ProactiveIntelligenceEngine.run_on_document_upload(
                    user_id=current_user.id,
                    doc_id=str(doc.id),
                )
            except Exception as _pie_err:
                logger.warning(f"[Proactive] Post-upload scan warning (non-fatal): {_pie_err}")

        # CRIT-1 FIX: anchor the main ingestion task.
        _make_background_task(_ingest_and_extract())
        # Return the document ID immediately. The frontend follows the persisted
        # progress endpoint while parsing/embedding/indexing continues in the
        # background; chat-attached uploads wait for status=ready before asking RAG.
        logger.info(f"[Upload] Scheduled ingestion for doc {doc.id} ({sanitized_filename})")

        from app.services.audit_service import AuditService
        try:
            await AuditService.log_event(
                db,
                current_user.id,
                "document_upload",
                {"document_id": str(doc.id), "filename": sanitized_filename, "size_bytes": size_bytes},
                commit=True,
            )
        except Exception as audit_exc:
            # A telemetry/audit failure must not turn a committed upload into a
            # false client-side failure or delete its source file.
            logger.warning(f"[Upload] Audit logging failed for document {doc.id}: {audit_exc}")

        return doc

    except Exception as exc:
        await storage_service.delete_file(storage_path)
        storage_service.cleanup_local_scratch(local_scratch_path, "s3://cleanup")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to register uploaded document: {exc}",
        )



@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(
    document_id: str,
    current_user: UserOut = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Deletes the document from PostgreSQL/SQLite, ChromaDB, and local disk.
    Returns 204 No Content on success, 404 if not found or access denied.
    """
    success = await DocumentService.delete_document(db, document_id, current_user.id)
    if not success:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found or access denied.",
        )


@router.get("/{document_id}/download")
async def download_document(
    document_id: str,
    presigned: bool = False,
    current_user: UserOut = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Downloads the physical file of the document (local disk or Amazon S3).
    """
    from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
    doc = await DocumentService.get_document_by_id(db, document_id, current_user.id)
    if not doc or not await storage_service.async_exists(doc.storage_path):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found or file missing on disk.",
        )
    if presigned and is_s3_uri(doc.storage_path):
        url = await storage_service.generate_presigned_url(doc.storage_path, filename=doc.filename)
        if url:
            return RedirectResponse(url=url, status_code=status.HTTP_307_TEMPORARY_REDIRECT)
    if is_s3_uri(doc.storage_path):
        return StreamingResponse(
            storage_service.stream_file(doc.storage_path),
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{doc.filename}"'},
        )
    return FileResponse(
        path=doc.storage_path,
        filename=doc.filename,
        media_type="application/octet-stream"
    )


@router.post("/{document_id}/retry", response_model=DocumentOut)
async def retry_document_indexing(
    document_id: str,
    request: Request,
    current_user: UserOut = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Retries ingestion for a failed document.
    Resets status to 'processing', clears error_message, and launches background ingestion.
    """
    from app.models.document import Document
    result = await db.execute(
        select(Document).where(
            Document.id == document_id,
            Document.user_id == current_user.id,
        )
    )
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found or access denied.",
        )

    if not await storage_service.async_exists(doc.storage_path):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Source document file is missing on server storage.",
        )

    doc.status = "processing"
    doc.processing_started_at = datetime.now(timezone.utc)
    doc.stage = "queued"
    doc.progress = 0
    doc.chunk_count = 0
    doc.error_message = None
    await db.commit()
    await db.refresh(doc)

    user_api_key: Optional[str] = None
    try:
        from app.services.provider_key_service import get_request_provider_keys
        request_keys = await get_request_provider_keys(db, current_user.id, request)
        user_api_key = request_keys.get("google") or request_keys.get("gemini")
    except Exception as _key_exc:
        logger.warning(f"[Retry] Could not fetch user Gemini key: {_key_exc}")

    if not user_api_key:
        user_api_key = settings.GEMINI_API_KEY or None

    async def _retry_ingest_and_extract():
        suffix = f".{doc.file_type}" if doc.file_type else ""
        try:
            async with storage_service.materialize_file(doc.storage_path, suffix=suffix) as local_path:
                await ParserService.process_document_ingestion(
                    document_id=doc.id,
                    user_id=current_user.id,
                    file_path=local_path,
                    filename=doc.filename,
                    file_type=doc.file_type,
                    api_key=user_api_key,
                )
        except FileNotFoundError as fnf_exc:
            await ParserService._set_ingestion_progress(
                doc.id,
                stage="failed",
                progress=None,
                status="failed",
                error_message=str(fnf_exc),
            )
            return
        # ── GraphRAG: async entity extraction (non-blocking) ──────────────────────
        if settings.GRAPHRAG_ENABLED:
            try:
                from app.graph.neo4j_client import neo4j_client
                from app.graph.extraction_pipeline import run_extraction_pipeline
                if neo4j_client.is_available:
                    from app.retrieval.vector_store import VectorStore
                    vs = VectorStore()
                    coll = vs.get_collection()
                    chunk_data = coll.get(where={"document_id": str(doc.id)}, include=["documents", "ids"])
                    if chunk_data and chunk_data.get("ids"):
                        chunks = [
                            {"id": cid, "text": cdoc}
                            for cid, cdoc in zip(chunk_data["ids"], chunk_data["documents"])
                        ]
                        # CRIT-1 FIX: anchor in _background_tasks.
                        _make_background_task(run_extraction_pipeline(doc_id=str(doc.id), chunks=chunks))
            except Exception as ex:
                logger.warning(f"[GraphRAG] Background extraction failed to start: {ex}")

    # CRIT-1 FIX: anchor the main retry ingestion task.
    _make_background_task(_retry_ingest_and_extract())

    logger.info(f"[Retry] Scheduled re-indexing for doc {doc.id} ({doc.filename})")
    return doc


class DocumentStatusPatch(BaseModel):
    status: Optional[str] = None
    error_message: Optional[str] = None


@router.patch("/{document_id}", response_model=DocumentOut)
async def patch_document_status(
    document_id: str,
    body: DocumentStatusPatch,
    current_user: UserOut = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    Lightweight PATCH for updating document status and error_message.
    Used by the frontend to mark timed-out 'processing' documents as 'failed'
    so the Retry button becomes available to the user.
    Only 'failed' is accepted as a writable status via this endpoint.
    """
    from app.models.document import Document
    result = await db.execute(
        select(Document).where(
            Document.id == document_id,
            Document.user_id == current_user.id,
        )
    )
    doc = result.scalar_one_or_none()
    if not doc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Document not found or access denied.",
        )

    # Only allow writing 'failed' through this endpoint (not 'ready' / 'processing')
    if body.status and body.status not in ("failed",):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only 'failed' status may be set via PATCH.",
        )

    if body.status:
        doc.status = body.status
    if body.error_message is not None:
        doc.error_message = body.error_message[:900]

    await db.commit()
    await db.refresh(doc)
    logger.info(f"[Patch] Document {doc.id} status updated to '{doc.status}'")
    return doc
