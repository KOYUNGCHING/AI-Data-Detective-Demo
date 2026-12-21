"""Knowledge base: Markdown docs → chunks → BM25 over character bigrams (+ optional embeddings, fused with RRF).

AGENT_SPEC §10.2. No vector database: ~130 short documents fit in memory. The index is rebuilt when any document changes
(sha256 over all files) and cached under data/storage/knowledge/.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core.config import get_settings

log = logging.getLogger(__name__)
DOCS = Path(__file__).parent / "docs"
STOP = set("的了是在和與或及並而就也都要會可以這個那個一個我們你們他們什麼如何怎麼為什麼".replace("", " ").split())
CJK = re.compile(r"[\u4e00-\u9fff]+")
WORD = re.compile(r"[A-Za-z][A-Za-z0-9_'.+-]*|\d+(?:\.\d+)?")
FRONT = re.compile(r"^---\n(.*?)\n---\n", re.S)


def tokens(text: str) -> list[str]:
    t = text.lower()
    out = [w.strip(".'-") for w in WORD.findall(t) if len(w) > 1]
    for run in CJK.findall(t):
        chars = [c for c in run if c not in STOP] or list(run)
        out += chars if len(chars) == 1 else [chars[i] + chars[i + 1] for i in range(len(chars) - 1)]
    return out


def _front(text: str) -> tuple[dict[str, Any], str]:
    m = FRONT.match(text)
    if not m:
        return {}, text
    meta: dict[str, Any] = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            v = v.strip()
            meta[k.strip()] = [x.strip() for x in v.strip("[]").split(",") if x.strip()] if v.startswith("[") else v
    return meta, text[m.end():]


@dataclass
class Chunk:
    id: str
    doc: str
    title: str
    section: str
    text: str
    page: str | None
    tags: list[str] = field(default_factory=list)


def load_chunks(root: Path = DOCS, size: int = 320, overlap: int = 50) -> list[Chunk]:
    chunks: list[Chunk] = []
    for f in sorted(root.rglob("*.md")):
        meta, body = _front(f.read_text(encoding="utf-8"))
        rel = str(f.relative_to(root)).replace("\\", "/")
        title = str(meta.get("title") or f.stem)
        parts = re.split(r"^## +(.+)$", body, flags=re.M)
        sections = [("概要", parts[0])] + [(parts[i].strip(), parts[i + 1]) for i in range(1, len(parts) - 1, 2)]
        n = 0
        for sec, txt in sections:
            txt = txt.strip()
            if not txt:
                continue
            start = 0
            while start < len(txt):
                piece = txt[start:start + size]
                n += 1
                chunks.append(Chunk(f"{rel}#{n}", rel, title, sec, piece, meta.get("page") or None, list(meta.get("tags") or [])))
                if start + size >= len(txt):
                    break
                start += size - overlap
    return chunks


class Index:
    def __init__(self, chunks: list[Chunk]) -> None:
        self.chunks = chunks
        self.docs_tf = []
        df: Counter[str] = Counter()
        for c in chunks:
            boost = tokens(c.title) * 2 + tokens(" ".join(c.tags)) * 2 + tokens(c.section)
            tf = Counter(tokens(c.text) + boost)
            self.docs_tf.append(tf)
            df.update(tf.keys())
        self.n = len(chunks)
        self.avgdl = (sum(sum(t.values()) for t in self.docs_tf) / self.n) if self.n else 0
        self.idf = {t: math.log(1 + (self.n - d + 0.5) / (d + 0.5)) for t, d in df.items()}
        self.vectors: Any = None  # optional embeddings (numpy array), see _embed

    def bm25(self, query: str, k1: float = 1.5, b: float = 0.75) -> list[tuple[int, float]]:
        q = tokens(query)
        scores = []
        for i, tf in enumerate(self.docs_tf):
            dl = sum(tf.values())
            s = 0.0
            for t in q:
                if t in tf:
                    f = tf[t]
                    s += self.idf.get(t, 0) * f * (k1 + 1) / (f + k1 * (1 - b + b * dl / (self.avgdl or 1)))
            if s > 0:
                scores.append((i, s))
        scores.sort(key=lambda x: -x[1])
        return scores

    def search(self, query: str, k: int = 4, tags: list[str] | None = None) -> list[dict[str, Any]]:
        ranked = self.bm25(query)
        if self.vectors is not None:
            ranked = _rrf(ranked, _vector_rank(self, query))
        out, seen_docs = [], Counter()
        for i, score in ranked:
            c = self.chunks[i]
            if tags and not set(tags) & set(c.tags):
                continue
            if seen_docs[c.doc] >= 2:  # at most two chunks of the same document
                continue
            seen_docs[c.doc] += 1
            out.append({"chunk_id": c.id, "doc": c.doc, "title": c.title, "section": c.section, "page": c.page,
                        "text": c.text[:600], "score": round(score, 3)})
            if len(out) >= k:
                break
        return out


def _rrf(*ranks: list[tuple[int, float]], k: int = 60) -> list[tuple[int, float]]:
    agg: dict[int, float] = {}
    for r in ranks:
        for pos, (i, _s) in enumerate(r):
            agg[i] = agg.get(i, 0) + 1 / (k + pos + 1)
    return sorted(agg.items(), key=lambda x: -x[1])


def _vector_rank(ix: Index, query: str) -> list[tuple[int, float]]:
    try:
        import numpy as np

        qv = np.array(_embed([query])[0])
        sims = ix.vectors @ qv / (np.linalg.norm(ix.vectors, axis=1) * np.linalg.norm(qv) + 1e-9)
        order = np.argsort(-sims)[:50]
        return [(int(i), float(sims[i])) for i in order]
    except Exception as e:  # noqa: BLE001 — embeddings are optional; BM25 alone still works
        log.warning("vector search unavailable: %s", e)
        return []


def _embed(texts: list[str]) -> list[list[float]]:
    """Embeddings via the configured provider (OpenAI-compatible /embeddings). Raises if not configured."""
    import httpx

    st = get_settings()
    if st.embed_provider == "nvidia":
        url, model = "https://integrate.api.nvidia.com/v1/embeddings", st.embed_model or "nvidia/nv-embedqa-e5-v5"
        headers = {"Authorization": f"Bearer {st.llm_api_key}"}
        body: dict[str, Any] = {"model": model, "input": texts, "input_type": "query", "encoding_format": "float"}
    elif st.embed_provider == "ollama":
        url, model, headers = "http://127.0.0.1:11434/v1/embeddings", st.embed_model or "nomic-embed-text", {}
        body = {"model": model, "input": texts}
    else:
        raise RuntimeError("no embedding provider")
    r = httpx.post(url, json=body, headers=headers, timeout=30)
    r.raise_for_status()
    return [d["embedding"] for d in r.json()["data"]]


_lock = threading.Lock()
_index: Index | None = None
_digest: str | None = None


def digest(root: Path = DOCS) -> str:
    h = hashlib.sha256()
    for f in sorted(root.rglob("*.md")):
        h.update(str(f.relative_to(root)).encode())
        h.update(f.read_bytes())
    return h.hexdigest()


def get_index() -> Index:
    global _index, _digest
    d = digest()
    with _lock:
        if _index is None or d != _digest:
            _index = Index(load_chunks())
            _digest = d
            _maybe_vectors(_index, d)
    return _index


def _maybe_vectors(ix: Index, d: str) -> None:
    st = get_settings()
    if st.embed_provider in ("", "none") or not ix.chunks:
        return
    try:
        import numpy as np

        cache = Path(st.data_dir) / "knowledge"
        cache.mkdir(parents=True, exist_ok=True)
        f = cache / f"vectors-{st.embed_provider}-{d[:16]}.npy"
        if f.exists():
            ix.vectors = np.load(f)
            return
        vecs = []
        for i in range(0, len(ix.chunks), 32):
            vecs += _embed([f"{c.title} {c.section}\n{c.text}" for c in ix.chunks[i:i + 32]])
        ix.vectors = np.array(vecs, dtype="float32")
        np.save(f, ix.vectors)
        (cache / "index.json").write_text(json.dumps({"digest": d, "chunks": len(ix.chunks), "provider": st.embed_provider}))
    except Exception as e:  # noqa: BLE001
        log.warning("knowledge embeddings skipped: %s", e)
        ix.vectors = None


def search(query: str, k: int = 4, tags: list[str] | None = None) -> list[dict[str, Any]]:
    return get_index().search(query, k, tags)


def get_doc(path: str) -> dict[str, Any]:
    f = (DOCS / path).resolve()
    if DOCS.resolve() not in f.parents or not f.is_file() or f.suffix != ".md":
        raise FileNotFoundError(path)
    meta, body = _front(f.read_text(encoding="utf-8"))
    return {"doc": path, "title": meta.get("title") or f.stem, "page": meta.get("page"), "text": body[:6000]}


def stats() -> dict[str, Any]:
    ix = get_index()
    return {"documents": len({c.doc for c in ix.chunks}), "chunks": len(ix.chunks), "vectors": ix.vectors is not None}
