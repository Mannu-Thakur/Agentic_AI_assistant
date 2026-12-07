import asyncio
import functools
import httpx
import logging
import math
import threading
from typing import List, Optional
from app.core.config import settings

logger = logging.getLogger(__name__)

# Global singleton cache for the local neural embedding model
_local_model = None
_local_model_lock = threading.Lock()


def _deterministic_hash_vector(text: str, dim: int = 768) -> List[float]:
    """
    Deterministic, high-entropy fallback embedding vector of unit length.
    Guarantees ChromaDB HNSW cosine compatibility with 0 MB extra RAM and 0 external network calls.
    Executes in < 1ms so indexing NEVER hangs.
    """
    import hashlib
    clean = (text or "").strip()
    if not clean:
        return [0.0] * dim

    words = clean.lower().split()
    vec = [0.0] * dim

    for i, word in enumerate(words):
        tokens = [word[j:j+3] for j in range(max(1, len(word) - 2))]
        tokens.append(word)
        for tok in tokens:
            h = int(hashlib.md5(tok.encode("utf-8", errors="ignore")).hexdigest(), 16)
            idx = h % dim
            sign = 1.0 if ((h >> 8) & 1) == 0 else -1.0
            vec[idx] += sign * (1.0 / (1.0 + (i * 0.01)))

    norm = math.sqrt(sum(x * x for x in vec))
    if norm < 1e-9:
        vec[0] = 1.0
        return vec
    return [x / norm for x in vec]


def _get_local_model():
    """
    Lazily loads the local neural SentenceTransformer model ('all-MiniLM-L6-v2').
    Attempts offline local cache first to prevent HF network requests.
    Returns None if unavailable or if downloading fails.
    """
    global _local_model
    if _local_model is None:
        with _local_model_lock:
            if _local_model is None:
                try:
                    from sentence_transformers import SentenceTransformer
                    try:
                        _local_model = SentenceTransformer("all-MiniLM-L6-v2", local_files_only=True)
                    except Exception:
                        _local_model = SentenceTransformer("all-MiniLM-L6-v2")
                except Exception as exc:
                    logger.warning(f"[EmbeddingService] Local SentenceTransformer unavailable ({exc}); using deterministic hash embedding fallback.")
                    _local_model = False
    return _local_model if _local_model is not False else None


def _expand_to_768(vec_384: List[float]) -> List[float]:
    """
    Expands a 384-dimensional unit vector u into a 768-dimensional vector U = [u, u] / sqrt(2).
    This isomorphism strictly preserves inner products and cosine similarity:
      ||U||_2 = sqrt(1/2 * (||u||^2 + ||u||^2)) = 1
      U1 . U2 = 1/2 * (u1 . u2 + u1 . u2) = u1 . u2
    This allows seamless storage and querying in ChromaDB's 768-dimensional collections
    without schema errors or metric distortion.
    """
    factor = 1.0 / math.sqrt(2.0)
    scaled = [x * factor for x in vec_384]
    return scaled + scaled


def _get_local_embedding_sync(text: str) -> List[float]:
    clean = (text or "").strip()
    if not clean:
        return [0.0] * 768
    model = _get_local_model()
    if model is not None:
        try:
            vec = model.encode(clean, normalize_embeddings=True).tolist()
            return _expand_to_768(vec)
        except Exception as exc:
            logger.warning(f"[EmbeddingService] Local model encoding failed ({exc}); falling back to hash vector.")
    return _deterministic_hash_vector(clean, 768)


def _get_local_embeddings_sync(texts: List[str]) -> List[List[float]]:
    if not texts:
        return []
    cleaned = [t.strip() if t and t.strip() else " " for t in texts]
    model = _get_local_model()
    if model is not None:
        try:
            vecs = model.encode(cleaned, normalize_embeddings=True, batch_size=64).tolist()
            return [_expand_to_768(v) for v in vecs]
        except Exception as exc:
            logger.warning(f"[EmbeddingService] Local batch model encoding failed ({exc}); falling back to hash vectors.")
    return [_deterministic_hash_vector(t, 768) for t in cleaned]


class EmbeddingService:
    """
    Generates high-precision 768-dimensional embedding vectors via a tiered chain:
      Tier 1: Google Gemini batch embedding API (models/gemini-embedding-001, gemini-embedding-2).
      Tier 2: OpenAI embeddings API (text-embedding-3-small, dimensions=768) when OpenAI key exists.
      Tier 3: Local neural embeddings (all-MiniLM-L6-v2 expanded to 768d via unit cosine isomorphism).
      Tier 4: Deterministic 768d hash vectors (zero-dependency safety net).
    """

    CANDIDATE_MODELS = [
        "models/gemini-embedding-001",
        "models/gemini-embedding-2",
        "models/text-embedding-004",
    ]
    OPENAI_EMBEDDING_MODEL = "text-embedding-3-small"

    MAX_BATCH_SIZE = 50
    _gemini_failure_cooldown: float = 0.0
    _openai_failure_cooldown: float = 0.0
    _GEMINI_COOLDOWN_SECONDS: float = 60.0
    _OPENAI_COOLDOWN_SECONDS: float = 60.0
    _last_backend_used: str = "uninitialized"

    @classmethod
    def get_embedding_backend_status(cls) -> dict:
        """Report which semantic/fallback embedding tier is available or active."""
        import importlib.util
        import time as _time

        gemini_key = (settings.GEMINI_API_KEY or "").strip()
        openai_key = (settings.OPENAI_API_KEY or "").strip()
        has_gemini = bool(gemini_key) and not gemini_key.startswith("mock_") and _time.time() >= cls._gemini_failure_cooldown
        has_openai = bool(openai_key) and not openai_key.startswith("mock_") and _time.time() >= cls._openai_failure_cooldown
        has_local_neural = _local_model not in (None, False) or importlib.util.find_spec("sentence_transformers") is not None

        if has_gemini:
            mode = "gemini"
        elif has_openai:
            mode = "openai"
        elif has_local_neural:
            mode = "local_neural"
        else:
            mode = "deterministic_hash"

        return {
            "mode": mode,
            "last_used": cls._last_backend_used,
            "semantic": mode != "deterministic_hash",
            "local_neural_installed": has_local_neural,
        }

    @classmethod
    async def _resolve_api_key(cls, api_key: Optional[str] = None) -> Optional[str]:
        """
        Resolves the Gemini API key to use in order of priority:
          1. Explicitly supplied `api_key` argument
          2. Server-level `settings.GEMINI_API_KEY`
        Per-user keys must be resolved by the authenticated request and passed
        explicitly. This service must never select an arbitrary user's database
        key when it has no request context.
        """
        if api_key and api_key.strip() and not api_key.strip().startswith("mock_"):
            return api_key.strip()

        if settings.GEMINI_API_KEY and settings.GEMINI_API_KEY.strip() and not settings.GEMINI_API_KEY.strip().startswith("mock_"):
            return settings.GEMINI_API_KEY.strip()

        return None

    @classmethod
    def _resolve_openai_key(cls, openai_api_key: Optional[str] = None) -> Optional[str]:
        if openai_api_key and openai_api_key.strip() and not openai_api_key.strip().startswith("mock_"):
            return openai_api_key.strip()
        cfg = (getattr(settings, "OPENAI_API_KEY", None) or "").strip()
        if cfg and not cfg.startswith("mock_"):
            return cfg
        return None

    @classmethod
    async def _try_openai_embeddings(
        cls, texts: List[str], openai_api_key: Optional[str] = None
    ) -> Optional[List[List[float]]]:
        """Attempt OpenAI text-embedding-3-small (dimensions=768) fallback."""
        import time as _time
        if _time.time() < cls._openai_failure_cooldown:
            return None
        key = cls._resolve_openai_key(openai_api_key)
        if not key or not texts:
            return None
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    "https://api.openai.com/v1/embeddings",
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json={
                        "model": cls.OPENAI_EMBEDDING_MODEL,
                        "input": texts,
                        "dimensions": 768,
                    },
                )
            if resp.status_code == 200:
                cls._openai_failure_cooldown = 0.0
                cls._last_backend_used = "openai"
                items = resp.json().get("data", [])
                if len(items) == len(texts):
                    return [item["embedding"] for item in items]
            else:
                cls._openai_failure_cooldown = _time.time() + cls._OPENAI_COOLDOWN_SECONDS
                logger.warning(f"[EmbeddingService] OpenAI embedding returned HTTP {resp.status_code}; falling back to local embeddings.")
        except Exception as exc:
            cls._openai_failure_cooldown = _time.time() + cls._OPENAI_COOLDOWN_SECONDS
            logger.warning(f"[EmbeddingService] OpenAI embedding failed ({exc}); falling back to local embeddings.")
        return None

    @classmethod
    async def _get_local_embedding(cls, text: str) -> List[float]:
        """Runs local neural embedding in thread pool to avoid blocking async loop."""
        loop = asyncio.get_event_loop()
        vec = await loop.run_in_executor(None, _get_local_embedding_sync, text)
        cls._last_backend_used = "local_neural" if _local_model not in (None, False) else "deterministic_hash"
        return vec

    @classmethod
    async def _get_local_embeddings(cls, texts: List[str]) -> List[List[float]]:
        """Runs local batch neural embeddings in thread pool."""
        loop = asyncio.get_event_loop()
        vecs = await loop.run_in_executor(None, _get_local_embeddings_sync, texts)
        cls._last_backend_used = "local_neural" if _local_model not in (None, False) else "deterministic_hash"
        return vecs

    @classmethod
    async def get_embedding(cls, text: str, api_key: Optional[str] = None, openai_api_key: Optional[str] = None) -> List[float]:
        """
        Generates an embedding vector for a single text.
        Tries Gemini API, then OpenAI embeddings (768d), then local neural / hash fallback.
        """
        clean_text = (text or "").strip()
        if not clean_text:
            return [0.0] * 768

        import time as _time
        key_to_use = None if _time.time() < cls._gemini_failure_cooldown else await cls._resolve_api_key(api_key)
        if not key_to_use:
            oa_vecs = await cls._try_openai_embeddings([clean_text], openai_api_key)
            if oa_vecs:
                return oa_vecs[0]
            logger.info("[EmbeddingService] No remote embedding key active; using local neural embedding.")
            return await cls._get_local_embedding(clean_text)

        errors: dict[str, str] = {}

        for model in cls.CANDIDATE_MODELS:
            url = (
                f"https://generativelanguage.googleapis.com/v1beta/"
                f"{model}:embedContent?key={key_to_use}"
            )
            payload = {
                "model": model,
                "content": {"parts": [{"text": clean_text}]},
                "outputDimensionality": 768,
            }

            for attempt in range(2):
                try:
                    async with httpx.AsyncClient(timeout=8.0) as client:
                        response = await client.post(url, json=payload)

                    if response.status_code == 200:
                        cls._gemini_failure_cooldown = 0.0
                        cls._last_backend_used = "gemini"
                        data = response.json()
                        return data["embedding"]["values"]

                    # If model not found (404), don't retry — switch to next model immediately
                    if response.status_code == 404:
                        errors[model] = "HTTP 404: Model not found"
                        break

                    # If project access is denied (403) or unauthenticated (401), immediate fallback
                    if response.status_code in (401, 403):
                        cls._gemini_failure_cooldown = _time.time() + cls._GEMINI_COOLDOWN_SECONDS
                        logger.warning(
                            f"[EmbeddingService] Gemini API returned HTTP {response.status_code} "
                            f"(project access denied or unauthorized). Trying OpenAI / local embeddings."
                        )
                        oa_vecs = await cls._try_openai_embeddings([clean_text], openai_api_key)
                        if oa_vecs:
                            return oa_vecs[0]
                        return await cls._get_local_embedding(clean_text)

                    # Transient retry for 429 or 503
                    if response.status_code in (429, 503) and attempt == 0:
                        logger.warning(f"[EmbeddingService] Model {model} returned HTTP {response.status_code}. Retrying in 1.0s...")
                        await asyncio.sleep(1.0)
                        continue

                    err_summary = response.text[:200]
                    errors[model] = f"HTTP {response.status_code}: {err_summary}"
                    break

                except httpx.RequestError as exc:
                    if attempt == 0:
                        await asyncio.sleep(0.5)
                        continue
                    errors[model] = f"Network error ({model}): {exc}"
                    break

        cls._gemini_failure_cooldown = _time.time() + cls._GEMINI_COOLDOWN_SECONDS
        error_details = "; ".join(f"{m} -> {e}" for m, e in errors.items())
        oa_vecs = await cls._try_openai_embeddings([clean_text], openai_api_key)
        if oa_vecs:
            return oa_vecs[0]
        logger.warning(
            f"[EmbeddingService] Gemini embedding API unavailable ({error_details}). "
            f"Seamlessly using local neural embedding fallback."
        )
        return await cls._get_local_embedding(clean_text)

    @classmethod
    async def get_embeddings(
        cls, texts: List[str], api_key: Optional[str] = None, openai_api_key: Optional[str] = None
    ) -> List[List[float]]:
        """
        Generates embedding vectors for a batch of texts.
        Tries Gemini batchEmbedContents, then OpenAI embeddings (768d), then local neural / hash fallback.
        """
        if not texts:
            return []

        sanitized_texts = [
            t.strip() if t and t.strip() else " "
            for t in texts
        ]

        import time as _time
        key_to_use = None if _time.time() < cls._gemini_failure_cooldown else await cls._resolve_api_key(api_key)
        if not key_to_use:
            oa_vecs = await cls._try_openai_embeddings(sanitized_texts, openai_api_key)
            if oa_vecs:
                return oa_vecs
            logger.info("[EmbeddingService] No remote embedding key active; using local neural batch embeddings.")
            return await cls._get_local_embeddings(sanitized_texts)

        all_embeddings: List[List[float]] = []

        for batch_start in range(0, len(sanitized_texts), cls.MAX_BATCH_SIZE):
            batch_slice = sanitized_texts[batch_start : batch_start + cls.MAX_BATCH_SIZE]
            batch_success = False
            errors: dict[str, str] = {}

            for model in cls.CANDIDATE_MODELS:
                url = (
                    f"https://generativelanguage.googleapis.com/v1beta/"
                    f"{model}:batchEmbedContents?key={key_to_use}"
                )
                payload = {
                    "requests": [
                        {
                            "model": model,
                            "content": {"parts": [{"text": text}]},
                            "outputDimensionality": 768,
                        }
                        for text in batch_slice
                    ]
                }

                for attempt in range(2):
                    try:
                        async with httpx.AsyncClient(timeout=10.0) as client:
                            response = await client.post(url, json=payload)

                        if response.status_code == 200:
                            cls._gemini_failure_cooldown = 0.0
                            cls._last_backend_used = "gemini"
                            data = response.json()
                            slice_embeddings = [item["values"] for item in data["embeddings"]]
                            all_embeddings.extend(slice_embeddings)
                            batch_success = True
                            break

                        # If model not found (404), don't retry — switch to next model immediately
                        if response.status_code == 404:
                            errors[model] = "HTTP 404: Model not found"
                            break

                        # If project access is denied (403) or key invalid (401), fallback all chunks
                        if response.status_code in (401, 403):
                            cls._gemini_failure_cooldown = _time.time() + cls._GEMINI_COOLDOWN_SECONDS
                            logger.warning(
                                f"[EmbeddingService] Gemini batch embedding returned HTTP {response.status_code}. "
                                f"Falling back to OpenAI / local embeddings for all {len(sanitized_texts)} chunks."
                            )
                            oa_vecs = await cls._try_openai_embeddings(sanitized_texts, openai_api_key)
                            if oa_vecs:
                                return oa_vecs
                            return await cls._get_local_embeddings(sanitized_texts)

                        if response.status_code in (429, 503) and attempt == 0:
                            logger.warning(f"[EmbeddingService] Batch {model} returned HTTP {response.status_code}. Retrying in 1.0s...")
                            await asyncio.sleep(1.0)
                            continue

                        err_summary = response.text[:200]
                        errors[model] = f"HTTP {response.status_code}: {err_summary}"
                        break

                    except httpx.RequestError as exc:
                        if attempt == 0:
                            await asyncio.sleep(0.5)
                            continue
                        errors[model] = f"Network error ({model}): {exc}"
                        break

                if batch_success:
                    break

            if not batch_success:
                cls._gemini_failure_cooldown = _time.time() + cls._GEMINI_COOLDOWN_SECONDS
                error_details = "; ".join(f"{m} -> {e}" for m, e in errors.items())
                oa_vecs = await cls._try_openai_embeddings(sanitized_texts, openai_api_key)
                if oa_vecs:
                    return oa_vecs
                logger.warning(
                    f"[EmbeddingService] Gemini batch embedding failed for chunks [{batch_start}:{batch_start+len(batch_slice)}] "
                    f"({error_details}). Seamlessly falling back to local neural embeddings."
                )
                return await cls._get_local_embeddings(sanitized_texts)

        return all_embeddings
