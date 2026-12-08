"""Retrieval pipeline: hybrid search -> cross-encoder rerank -> symbol-graph lookup."""
import logging
import re
from functools import lru_cache

from fastembed.rerank.cross_encoder import TextCrossEncoder

from common import config, graph, llm, store

log = logging.getLogger("retrieve")

MODES = ("dense", "bm25", "hybrid", "rerank")

_GRAPH_INTENT = re.compile(
    r"who calls|what calls|callers?\b|called (by|from)|where\b.*\bused|where-used|"
    r"usages?\b|references? to|depends? on|implement(s|ations?|ed by)|derived|subclass",
    re.I,
)
# Things that look like code identifiers: PascalCase/camelCase, snake_case, or dotted names.
_IDENTIFIER = re.compile(r"\b(?:[A-Za-z_]\w*\.)+[A-Za-z_]\w*\b|\b[A-Z][a-z0-9]+[A-Z]\w*\b|\b[a-z]+[A-Z]\w*\b|\b\w+_\w+\b")


@lru_cache(maxsize=1)
def _reranker() -> TextCrossEncoder:
    return TextCrossEncoder(config.LOCAL_RERANK_MODEL, cache_dir=config.MODEL_CACHE)


def warm_up() -> None:
    if not config.RERANK_URL:
        _reranker()


def _scores(query: str, docs: list[str]) -> list[float]:
    if config.RERANK_URL:
        return llm.rerank_remote(query, docs)
    return [float(s) for s in _reranker().rerank(query, docs)]


def rerank(query: str, hits: list[dict], top_k: int) -> list[dict]:
    if not hits:
        return []
    # Rerank on the same text that was embedded-ish: location line + body.
    docs = [f"{h['path']} {h.get('symbol', '')}\n{h['text']}"[:4000] for h in hits]
    try:
        scores = _scores(query, docs)
    except Exception as e:  # reranker down (GPU pod stopped): keep the hybrid order
        log.warning("reranker unavailable, using hybrid order: %s", e)
        return hits[:top_k]
    ranked = sorted(zip(hits, scores), key=lambda x: x[1], reverse=True)
    return [{**h, "score": float(s)} for h, s in ranked[:top_k]]


def retrieve(query: str, mode: str = "rerank", top_k: int | None = None) -> list[dict]:
    """Run the pipeline up to the given layer. Used by chat (mode='rerank') and by the eval."""
    top_k = top_k or config.TOP_K
    if mode == "rerank":
        return rerank(query, store.search(query, config.CANDIDATES, "hybrid"), top_k)
    return store.search(query, top_k, mode)


def _fmt(n: dict) -> str:
    loc = f" ({n['file']}:{n['start_line']})" if n.get("file") else ""
    return f"  - [{n['edge']}] {n['id']}{loc}"


def graph_context(query: str, hits: list[dict]) -> str:
    """Where-used / caller facts from the symbol graph.

    Vector search cannot answer "who calls X": callers rarely look similar to
    the question. If the question has that shape, look the symbols up directly.
    Otherwise just annotate the top code hits with their callers.
    """
    blocks = []
    if _GRAPH_INTENT.search(query):
        for ident in dict.fromkeys(_IDENTIFIER.findall(query)):
            for sym in graph.find_symbols(ident, limit=3):
                used_by = graph.used_by(sym["id"], limit=40)
                uses = graph.uses(sym["id"], limit=25)
                lines = [f"{sym['kind']} {sym['id']} ({sym['file']}:{sym['start_line']})"]
                lines.append(" Used by:" if used_by else " Used by: nothing found in the indexed repos")
                lines += [_fmt(n) for n in used_by]
                if uses:
                    lines.append(" Uses:")
                    lines += [_fmt(n) for n in uses]
                blocks.append("\n".join(lines))
    else:
        for h in [h for h in hits if h.get("source") == "code"][:4]:
            used_by = graph.used_by(h["symbol"], limit=8)
            if used_by:
                blocks.append(f"{h['symbol']}\n Used by:\n" + "\n".join(_fmt(n) for n in used_by))
    return "\n\n".join(blocks)
