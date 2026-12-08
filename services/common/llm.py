"""Client for the model servers (vLLM on RunPod by default).

Chat, vision and embeddings use the OpenAI-compatible API, so any server that
speaks it works: vLLM, Ollama's /v1, or a hosted provider. Reranking uses the
/rerank endpoint (Jina/Cohere shape) that vLLM serves for reranker models.
Each role has its own URL and key, because vLLM serves one model per process.
"""
import base64
import json
from typing import Iterator

import httpx

from . import config

_TIMEOUT = httpx.Timeout(600, connect=15)


class Endpoint:
    def __init__(self, url: str, api_key: str):
        self.url = url
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.client = httpx.Client(base_url=url, headers=headers, timeout=_TIMEOUT) if url else None

    def post(self, path: str, body: dict) -> dict:
        if self.client is None:
            raise RuntimeError("no URL configured for this model role")
        r = self.client.post(path, json=body)
        r.raise_for_status()
        return r.json()


chat_ep = Endpoint(config.CHAT_URL, config.CHAT_API_KEY)
vision_ep = Endpoint(config.VISION_URL, config.VISION_API_KEY)
embed_ep = Endpoint(config.EMBED_URL, config.EMBED_API_KEY)
rerank_ep = Endpoint(config.RERANK_URL, config.RERANK_API_KEY)


# ------------------------------------------------------------------ embeddings
def embed(texts: list[str], batch: int = 32, on_batch=None) -> list[list[float]]:
    """`on_batch(n)` is called after each request with the number of texts it embedded."""
    out: list[list[float]] = []
    extra = {"dimensions": config.EMBED_DIMENSIONS} if config.EMBED_DIMENSIONS else {}
    for i in range(0, len(texts), batch):
        part = texts[i : i + batch]
        data = embed_ep.post("/embeddings", {"model": config.EMBED_MODEL, "input": part, **extra})["data"]
        out.extend(d["embedding"] for d in sorted(data, key=lambda d: d["index"]))
        if on_batch:
            on_batch(len(part))
    return out


def embed_query(text: str) -> list[float]:
    return embed([config.QUERY_PREFIX + text])[0]


# ------------------------------------------------------------------ chat
def _chat_body(messages: list[dict], model: str, stream: bool, temperature: float) -> dict:
    body = {"model": model, "messages": messages, "stream": stream, "temperature": temperature}
    if config.MAX_TOKENS:
        body["max_tokens"] = config.MAX_TOKENS
    if config.THINK is not None:
        # Qwen chat templates read this to switch "thinking" output on or off (vLLM).
        body["chat_template_kwargs"] = {"enable_thinking": config.THINK}
    return body


def chat(messages: list[dict], model: str | None = None, temperature: float = 0.2) -> str:
    body = _chat_body(messages, model or config.CHAT_MODEL, False, temperature)
    return chat_ep.post("/chat/completions", body)["choices"][0]["message"]["content"] or ""


def chat_stream(messages: list[dict], model: str | None = None, temperature: float = 0.2) -> Iterator[str]:
    if chat_ep.client is None:
        raise RuntimeError("CHAT_URL is not set")
    body = _chat_body(messages, model or config.CHAT_MODEL, True, temperature)
    with chat_ep.client.stream("POST", "/chat/completions", json=body) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            choices = json.loads(data).get("choices") or [{}]
            piece = (choices[0].get("delta") or {}).get("content")
            if piece:
                yield piece


def describe_image(png: bytes, prompt: str) -> str:
    """Send one image to the vision model (used for drawings)."""
    url = "data:image/png;base64," + base64.b64encode(png).decode()
    msg = {
        "role": "user",
        "content": [{"type": "image_url", "image_url": {"url": url}}, {"type": "text", "text": prompt}],
    }
    body = _chat_body([msg], config.VISION_MODEL, False, 0.0)
    return vision_ep.post("/chat/completions", body)["choices"][0]["message"]["content"] or ""


# ------------------------------------------------------------------ rerank
# Qwen3-Reranker is a causal LM scored on "yes"/"no"; vLLM expects the caller to
# wrap query and document in its prompt template (see the vLLM Qwen3 reranker example).
_QWEN3_PREFIX = (
    "<|im_start|>system\nJudge whether the Document meets the requirements based on the Query "
    'and the Instruct provided. Note that the answer can only be "yes" or "no".<|im_end|>\n<|im_start|>user\n'
)
_QWEN3_SUFFIX = "<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n"


def _rerank_inputs(query: str, docs: list[str]) -> tuple[str, list[str]]:
    if config.RERANK_TEMPLATE == "qwen3":
        q = f"{_QWEN3_PREFIX}<Instruct>: {config.RERANK_INSTRUCTION}\n<Query>: {query}\n"
        return q, [f"<Document>: {d}{_QWEN3_SUFFIX}" for d in docs]
    return query, docs


def rerank_remote(query: str, docs: list[str]) -> list[float]:
    """Relevance score per document, in the order given."""
    q, d = _rerank_inputs(query, docs)
    results = rerank_ep.post("/rerank", {"model": config.RERANK_MODEL, "query": q, "documents": d})["results"]
    scores = [0.0] * len(docs)
    for res in results:
        scores[res["index"]] = float(res["relevance_score"])
    return scores
