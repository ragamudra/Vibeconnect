"""Embedding providers for vector retrieval.

* ``local`` (default): deterministic feature-hashing embedder (unigrams +
  bigrams + character trigrams, sublinear TF, L2-normalised). No key, no
  download, works offline. It is lexical, not semantic, but good enough for
  passage retrieval on one person's sources.
* ``openai``: text-embedding-3-small (or EMBEDDING_MODEL) on any OpenAI-compatible
  embeddings endpoint (EMBEDDING_BASE_URL, else OPENAI_BASE_URL; EMBEDDING_API_KEY, else OPENAI_API_KEY).
Falls back to ``local`` if the configured provider has no credentials.
"""
from __future__ import annotations

import hashlib
import logging
import math
import re

import httpx

from ..config import get_settings

log = logging.getLogger(__name__)
_WORD = re.compile(r"[a-z0-9]+")
_STOP = set("a an the of on at in to for and or is are was were be been has have had it its this that "
            "with by from as about into than then so such".split())


class Embedder:
    dim = 512

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]

    # Feature-class weights. Kept separate from counts so sublinear TF (1 + log count)
    # is always >= 1; mixing fractional weights into the log made rare n-grams negative.
    W_WORD, W_BIGRAM, W_TRIGRAM = 1.0, 0.7, 0.15
    name = "local-hash-512-v2"

    def _one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        words = [w for w in _WORD.findall(text.lower()) if w not in _STOP]
        counts: dict[tuple[str, float], int] = {}
        for i, w in enumerate(words):
            feats = [(w, self.W_WORD)]
            if i:
                feats.append((words[i - 1] + "_" + w, self.W_BIGRAM))
            if len(w) > 4:
                feats.extend(("#" + w[j:j + 3], self.W_TRIGRAM) for j in range(len(w) - 2))
            for f in feats:
                counts[f] = counts.get(f, 0) + 1
        for (f, weight), n in counts.items():
            h = int.from_bytes(hashlib.md5(f.encode()).digest()[:4], "little")
            vec[h % self.dim] += weight * (1 + math.log(n)) * (1 if (h >> 31) & 1 else -1)
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [round(v / norm, 5) for v in vec]


class OpenAIEmbedder(Embedder):
    def __init__(self, api_key: str, model: str, base_url: str = "https://api.openai.com/v1"):
        self.api_key, self.model = api_key, model or "text-embedding-3-small"
        self.base_url = base_url.rstrip("/")
        self.name = f"openai:{self.model}"

    def embed(self, texts):
        out = []
        for i in range(0, len(texts), 64):
            r = httpx.post(f"{self.base_url}/embeddings", timeout=60,
                           headers={"Authorization": f"Bearer {self.api_key}"},
                           json={"model": self.model, "input": texts[i:i + 64]})
            r.raise_for_status()
            out.extend(d["embedding"] for d in r.json()["data"])
        return out


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def get_embedder() -> Embedder:
    s = get_settings()
    key = s.embedding_api_key or s.openai_api_key or s.opencode_api_key
    if s.embedding_provider.lower() == "openai" and key:
        return OpenAIEmbedder(key, s.embedding_model, s.embedding_base_url or s.openai_base_url)
    return Embedder()
