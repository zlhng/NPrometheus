"""Thin client for the Ollama instance running on the host."""
import base64
import json
import os
from typing import Iterator

import httpx

from . import config

_client = httpx.Client(base_url=config.OLLAMA_URL, timeout=httpx.Timeout(600, connect=10))


def embed(texts: list[str], batch: int = 16, on_batch=None) -> list[list[float]]:
    """`on_batch(n)` is called after each request with the number of texts it embedded."""
    out: list[list[float]] = []
    # Sent on every request, ingest and query alike: a request with different
    # options makes Ollama reload the model.
    options = {} if config.EMBED_NUM_GPU is None else {"options": {"num_gpu": config.EMBED_NUM_GPU}}
    for i in range(0, len(texts), batch):
        r = _client.post("/api/embed", json={"model": config.EMBED_MODEL, "input": texts[i : i + batch], **options})
        r.raise_for_status()
        out.extend(r.json()["embeddings"])
        if on_batch:
            on_batch(len(texts[i : i + batch]))
    return out


def embed_query(text: str) -> list[float]:
    return embed([config.QUERY_PREFIX + text])[0]


def _chat_body(messages: list[dict], model: str, stream: bool, temperature: float) -> dict:
    body = {
        "model": model,
        "messages": messages,
        "stream": stream,
        # num_ctx is set on every request: Ollama's default window is small and
        # silently drops the start of the prompt, i.e. the retrieved context.
        "options": {"num_ctx": config.NUM_CTX, "temperature": temperature},
    }
    if model == config.CHAT_MODEL:
        body["think"] = config.THINK
    return body


def chat(messages: list[dict], model: str | None = None, temperature: float = 0.2) -> str:
    # Each token resets the idle timeout while the caller still gets a full answer.
    return "".join(chat_stream(messages, model, temperature))


def chat_stream(messages: list[dict], model: str | None = None, temperature: float = 0.2) -> Iterator[str]:
    body = _chat_body(messages, model or config.CHAT_MODEL, True, temperature)
    timeout = httpx.Timeout(float(os.getenv("OLLAMA_CHAT_TIMEOUT", "1800")), connect=10)
    with _client.stream("POST", "/api/chat", json=body, timeout=timeout) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line:
                continue
            event = json.loads(line)
            if event.get("error"):
                raise RuntimeError(event["error"])
            piece = event.get("message", {}).get("content", "")
            if piece:
                yield piece
            if event.get("done"):
                return
        raise RuntimeError("Ollama closed the stream before completion")


def describe_image(png: bytes, prompt: str) -> str:
    """Send one image to the vision model (used for drawings)."""
    msg = {"role": "user", "content": prompt, "images": [base64.b64encode(png).decode()]}
    return chat([msg], model=config.VISION_MODEL, temperature=0.0)
