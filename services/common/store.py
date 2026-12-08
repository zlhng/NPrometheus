"""Qdrant access: one collection holding a dense vector and a BM25 sparse vector per chunk."""
import logging
import re
import uuid
from functools import lru_cache

from fastembed import SparseTextEmbedding
from qdrant_client import QdrantClient, models

from . import config, llm

DENSE = "dense"
SPARSE = "bm25"

log = logging.getLogger("store")
client = QdrantClient(url=config.QDRANT_URL, timeout=60)


@lru_cache(maxsize=1)
def _bm25() -> SparseTextEmbedding:
    return SparseTextEmbedding("Qdrant/bm25", cache_dir=config.MODEL_CACHE)


_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{3,}")


def lexical_text(text: str) -> str:
    """Text fed to BM25. Identifiers are also added split into words, so
    'DispenseController' matches a query for 'dispense controller' and vice versa."""
    extra = []
    for ident in set(_IDENT.findall(text)):
        parts = [p for p in _CAMEL.sub(" ", ident).replace("_", " ").split() if p]
        if len(parts) > 1:
            extra.append(" ".join(parts))
    return text + "\n" + " ".join(extra)


def _sparse(vec) -> models.SparseVector:
    return models.SparseVector(indices=vec.indices.tolist(), values=vec.values.tolist())


class EmbeddingMismatch(RuntimeError):
    pass


def ensure_collection() -> None:
    dim = len(llm.embed(["dimension probe"])[0])
    if client.collection_exists(config.COLLECTION):
        have = client.get_collection(config.COLLECTION).config.params.vectors[DENSE].size
        if have != dim:
            raise EmbeddingMismatch(
                f"collection '{config.COLLECTION}' holds {have}-dim vectors but {config.EMBED_MODEL} "
                f"returns {dim}: the embedding model changed. Rebuild the index (see README)."
            )
        return
    client.create_collection(
        config.COLLECTION,
        vectors_config={DENSE: models.VectorParams(size=dim, distance=models.Distance.COSINE)},
        sparse_vectors_config={SPARSE: models.SparseVectorParams(modifier=models.Modifier.IDF)},
    )
    for field in ("path", "source", "repo"):
        client.create_payload_index(config.COLLECTION, field, models.PayloadSchemaType.KEYWORD)


def _path_filter(path: str) -> models.Filter:
    return models.Filter(must=[models.FieldCondition(key="path", match=models.MatchValue(value=path))])


def delete_path(path: str) -> None:
    client.delete(config.COLLECTION, points_selector=models.FilterSelector(filter=_path_filter(path)))


def upsert_chunks(chunks: list[dict], on_progress=None) -> None:
    """Each chunk is a payload dict with at least 'path' and 'text'.
    'embed_text' (optional) is what gets embedded; it is not stored.
    `on_progress(n)` is called as each batch of n chunks is embedded, the slow step."""
    if not chunks:
        return
    texts = [c.pop("embed_text", None) or c["text"] for c in chunks]
    dense = llm.embed(texts, on_batch=on_progress)
    sparse = list(_bm25().embed([lexical_text(t) for t in texts]))
    points = []
    for i, c in enumerate(chunks):
        key = f"{c['path']}|{c.get('symbol', '')}|{c.get('page', '')}|{c.get('part', 0)}"
        points.append(
            models.PointStruct(
                id=str(uuid.uuid5(uuid.NAMESPACE_URL, key)),
                vector={DENSE: dense[i], SPARSE: _sparse(sparse[i])},
                payload=c,
            )
        )
    for i in range(0, len(points), 64):
        client.upsert(config.COLLECTION, points=points[i : i + 64])


def search(query: str, limit: int, mode: str = "hybrid") -> list[dict]:
    """mode: 'dense', 'bm25' or 'hybrid' (reciprocal rank fusion of both).

    In hybrid mode an unreachable embedding server (GPU pod stopped) degrades
    to keyword search instead of failing."""
    dense_q = None
    if mode != "bm25":
        try:
            dense_q = llm.embed_query(query)
        except Exception as e:
            if mode == "dense":
                raise
            log.warning("embedding server unavailable, keyword search only: %s", e)
            mode = "bm25"
    sparse_q = _sparse(next(iter(_bm25().query_embed(lexical_text(query))))) if mode != "dense" else None

    if mode == "dense":
        res = client.query_points(config.COLLECTION, query=dense_q, using=DENSE, limit=limit, with_payload=True)
    elif mode == "bm25":
        res = client.query_points(config.COLLECTION, query=sparse_q, using=SPARSE, limit=limit, with_payload=True)
    else:
        res = client.query_points(
            config.COLLECTION,
            prefetch=[
                models.Prefetch(query=dense_q, using=DENSE, limit=limit),
                models.Prefetch(query=sparse_q, using=SPARSE, limit=limit),
            ],
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            limit=limit,
            with_payload=True,
        )
    return [{**p.payload, "score": p.score} for p in res.points]
