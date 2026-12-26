"""Lightweight ONNX sentence encoder used by the local memory store.

``chromadb``'s built-in ``ONNXMiniLM_L6_V2`` ships the *fp32* MiniLM graph
(90 MB of weights, ~100 MB resident). The int8-quantised variant of the exact
same model produces near-identical embeddings from a 23 MB file, which keeps
Hero's resident set roughly 140 MB lighter while staying on the API-only
model path.

The pooling maths is deliberately identical to chromadb's implementation
(attention-masked mean pooling followed by L2 normalisation) so vectors
written by this encoder remain comparable with the ones already stored in
``hero_memory_onnx``.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import urllib.request
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

_MODEL_URL = (
    "https://huggingface.co/Xenova/all-MiniLM-L6-v2/resolve/main/onnx/model_quantized.onnx"
)
_TOKENIZER_URL = (
    "https://huggingface.co/Xenova/all-MiniLM-L6-v2/resolve/main/tokenizer.json"
)
_CHROMA_TOKENIZER = (
    Path.home()
    / ".cache/chroma/onnx_models/all-MiniLM-L6-v2/onnx/tokenizer.json"
)


def _download(url: str, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), suffix=".part")
    os.close(fd)  # release the handle so the file can be reopened on Windows
    tmp = Path(tmp_name)
    try:
        with urllib.request.urlopen(url, timeout=180) as response, tmp.open("wb") as fh:
            shutil.copyfileobj(response, fh)
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)


class QuantizedMiniLM:
    """Chroma-compatible embedding function backed by int8 MiniLM."""

    def __init__(self, model_dir: Path | None = None) -> None:
        self._model_dir = Path(model_dir) if model_dir else (
            Path.home() / ".hero" / "models" / "all-MiniLM-L6-v2"
        )
        self._session = None
        self._tokenizer = None

    # -- assets -----------------------------------------------------------
    @property
    def model_path(self) -> Path:
        return self._model_dir / "model_quantized.onnx"

    @property
    def tokenizer_path(self) -> Path:
        local = self._model_dir / "tokenizer.json"
        if local.exists():
            return local
        if _CHROMA_TOKENIZER.exists():
            return _CHROMA_TOKENIZER
        _download(_TOKENIZER_URL, local)
        return local

    def _ensure_assets(self) -> None:
        if not self.model_path.exists():
            log.info("Downloading int8 MiniLM encoder (~23 MB, one time)…")
            _download(_MODEL_URL, self.model_path)
        if not self._model_dir.joinpath("tokenizer.json").exists():
            _download(_TOKENIZER_URL, self._model_dir / "tokenizer.json")

    # -- runtime ----------------------------------------------------------
    def _ensure_session(self):
        if self._session is not None:
            return self._session
        import onnxruntime as ort

        self._ensure_assets()
        options = ort.SessionOptions()
        options.log_severity_level = 3
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        options.enable_cpu_mem_arena = False
        options.enable_mem_pattern = False
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        try:
            self._session = ort.InferenceSession(
                str(self.model_path),
                sess_options=options,
                providers=["CPUExecutionProvider"],
            )
        except Exception as exc:
            # A truncated download would poison the cache - refetch once.
            log.warning("int8 encoder failed to load (%s); refetching", exc)
            self.model_path.unlink(missing_ok=True)
            self._ensure_assets()
            self._session = ort.InferenceSession(
                str(self.model_path),
                sess_options=options,
                providers=["CPUExecutionProvider"],
            )
        return self._session

    def _ensure_tokenizer(self):
        if self._tokenizer is not None:
            return self._tokenizer
        from tokenizers import Tokenizer

        tokenizer = Tokenizer.from_file(str(self.tokenizer_path))
        tokenizer.enable_truncation(max_length=256)
        tokenizer.enable_padding(pad_id=0, pad_token="[PAD]", length=256)
        self._tokenizer = tokenizer
        return tokenizer

    # -- embedding --------------------------------------------------------
    def embed(self, texts: list[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, 384), dtype=np.float32)
        session = self._ensure_session()
        tokenizer = self._ensure_tokenizer()
        encodings = tokenizer.encode_batch(list(texts))
        input_ids = np.array([e.ids for e in encodings], dtype=np.int64)
        attention = np.array([e.attention_mask for e in encodings], dtype=np.int64)
        type_ids = np.array([e.type_ids for e in encodings], dtype=np.int64)
        feed = {
            "input_ids": input_ids,
            "attention_mask": attention,
            "token_type_ids": type_ids,
        }
        names = {i.name for i in session.get_inputs()}
        feed = {k: v for k, v in feed.items() if k in names}
        outputs = session.run(None, feed)
        hidden = outputs[0]
        mask = np.expand_dims(attention, axis=-1).astype(np.float32)
        summed = np.sum(hidden * mask, axis=1) / np.clip(
            np.sum(mask, axis=1), a_min=1e-9, a_max=None
        )
        norms = np.linalg.norm(summed, axis=1, keepdims=True)
        return (summed / np.clip(norms, a_min=1e-9, a_max=None)).astype(np.float32)

    def __call__(self, input: list[str]) -> list[list[float]]:
        return [row.tolist() for row in self.embed(list(input))]

    # -- chroma protocol --------------------------------------------------
    def embed_documents(self, input: list[str]) -> list[list[float]]:
        return self.__call__(input)

    def embed_query(self, input: list[str]) -> list[list[float]]:
        return self.__call__(input)

    @staticmethod
    def name() -> str:
        return "hero_minilm_int8"

    @staticmethod
    def default_space() -> str:
        return "cosine"

    def get_config(self) -> dict:
        return {"model": "all-MiniLM-L6-v2", "precision": "int8"}

    @staticmethod
    def build_from_config(config: dict) -> "QuantizedMiniLM":
        return QuantizedMiniLM()


def build_quantized_encoder(model_dir: Path | None = None):
    """Return a chroma-compatible EF, or ``None`` if the runtime is missing."""
    try:
        import onnxruntime  # noqa: F401
        from tokenizers import Tokenizer  # noqa: F401
    except Exception as exc:  # pragma: no cover - optional dependency
        log.warning("Quantized ONNX encoder unavailable: %s", exc)
        return None
    encoder = QuantizedMiniLM(model_dir)
    try:
        # Fetch now so a network hiccup degrades to the fp32 path instead of
        # failing mid-reply.
        encoder._ensure_assets()
    except Exception as exc:
        log.warning("Could not fetch the int8 encoder (%s)", exc)
        return None
    return encoder
