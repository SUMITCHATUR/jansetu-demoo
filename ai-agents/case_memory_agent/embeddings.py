from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any, Protocol, Sequence

from .config import get_case_memory_config

# Avoid Windows hf_xet transfer stalls and symlink noise when loading SentenceTransformer weights
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")


logger = logging.getLogger("uvicorn.error")


class EmbeddingProvider(Protocol):
    model_name: str

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        ...


class SentenceTransformerEmbeddingProvider:
    """
    Lazy-loaded multilingual Sentence Transformers provider.
    Default model (configurable via EMBEDDING_MODEL_NAME):
    sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
    """

    def __init__(self, model_name: str | None = None, device: str = "cpu") -> None:
        config = get_case_memory_config()
        self.model_name = model_name or config.embedding_model_name
        self.device = device
        self._model = None
        self._lock = threading.Lock()

    def _load_model(self):
        if self._model is not None:
            return self._model
        with self._lock:
            if self._model is None:
                from sentence_transformers import SentenceTransformer

                logger.info(
                    "Loading multilingual SentenceTransformer model '%s' on %s",
                    self.model_name,
                    self.device,
                )
                try:
                    # Prefer local HuggingFace cache first to avoid remote Hub latency spikes.
                    self._model = SentenceTransformer(
                        self.model_name,
                        device=self.device,
                        local_files_only=True,
                    )
                except Exception:
                    logger.info(
                        "Local cache miss for '%s'; loading from HuggingFace Hub.",
                        self.model_name,
                    )
                    self._model = SentenceTransformer(
                        self.model_name,
                        device=self.device,
                    )
            return self._model

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        model = self._load_model()
        vectors = model.encode(
            list(texts),
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        return [vec.tolist() for vec in vectors]


_DEFAULT_PROVIDER_LOCK = threading.Lock()
_DEFAULT_PROVIDER: SentenceTransformerEmbeddingProvider | None = None
_CUSTOM_PROVIDER_OVERRIDE: EmbeddingProvider | None = None


def set_embedding_provider_override(provider: EmbeddingProvider | None) -> None:
    """Used in unit tests or custom deployments to override the default embedding provider."""
    global _CUSTOM_PROVIDER_OVERRIDE
    _CUSTOM_PROVIDER_OVERRIDE = provider


def get_embedding_provider(model_name: str | None = None) -> EmbeddingProvider:
    global _DEFAULT_PROVIDER
    if _CUSTOM_PROVIDER_OVERRIDE is not None:
        return _CUSTOM_PROVIDER_OVERRIDE

    resolved_name = model_name or get_case_memory_config().embedding_model_name
    with _DEFAULT_PROVIDER_LOCK:
        if _DEFAULT_PROVIDER is None or _DEFAULT_PROVIDER.model_name != resolved_name:
            _DEFAULT_PROVIDER = SentenceTransformerEmbeddingProvider(model_name=resolved_name)
        return _DEFAULT_PROVIDER


def warmup_embedding_provider(model_name: str | None = None) -> dict[str, Any]:
    """Pre-initialize and warm the cached embedding provider without altering behavior."""
    if _CUSTOM_PROVIDER_OVERRIDE is not None:
        return {"status": "OVERRIDDEN", "model_name": _CUSTOM_PROVIDER_OVERRIDE.model_name}
    started = time.perf_counter()
    provider = get_embedding_provider(model_name)
    provider.encode(["warmup"])
    elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
    return {
        "status": "WARMED",
        "model_name": provider.model_name,
        "duration_ms": elapsed_ms,
    }
