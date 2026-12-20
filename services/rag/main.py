"""RAG service: retrieve, rerank, prompt. Exposes an OpenAI-compatible API so
OpenWebUI can use it as a model named "nprometheus"."""
import json
import logging
import time
import uuid

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

import retrieve as r
import verify
from common import config, ollama

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("rag")

MODEL_ID = "nprometheus"
# Characters of retrieved context allowed in the prompt (~4 chars per token,
# leaving half the window for the conversation and the answer).
CONTEXT_CHARS = config.NUM_CTX * 2

SYSTEM = """You are NPrometheus, an engineering assistant for an internal C# codebase, its documentation, and the machines and components those documents describe.
Answer using ONLY the numbered sources and the symbol graph below.
- Cite sources inline as [1], [2] after the statements they support.
- Name files, classes and methods exactly as they appear in the sources.
- Copy model numbers, part numbers, settings and measurements exactly as written in the sources, with their units.
- If the sources do not contain the answer, say so plainly and say what you would need to see. Do not guess.
- Be concise. Show code only when it helps."""

app = FastAPI(title="NPrometheus RAG")


@app.on_event("startup")
def _startup() -> None:
    try:
        r.warm_up()
    except Exception as e:  # e.g. first run without internet for the model download
        log.warning("reranker not loaded yet: %s", e)


# ------------------------------------------------------------------ prompt
def _label(h: dict) -> str:
    if h.get("source") == "code":
        return f"{h['path']}:{h['start_line']}-{h['end_line']}  {h['symbol']}"
    where = f" p.{h['page']}" if h.get("page") else (f" § {h['section']}" if h.get("section") else "")
    return f"{h['path']}{where}"


def build_messages(question: str, history: list[dict]) -> tuple[list[dict], list[dict]]:
    # A short follow-up ("and who calls it?") needs the previous question to be searchable.
    prev_user = [m["content"] for m in history if m["role"] == "user"]
    search_query = f"{prev_user[-1]}\n{question}" if prev_user and len(question) < 80 else question

    hits = r.retrieve(search_query, mode="rerank")
    graph_text = r.graph_context(search_query, hits)

    parts, used, budget = [], [], CONTEXT_CHARS - len(graph_text)
    for h in hits:
        block = f"[{len(used) + 1}] {_label(h)}\n{h['text']}"
        if used and len(block) > budget:
            break
        budget -= len(block)
        parts.append(block)
        used.append(h)

    context = "## Sources\n\n" + ("\n\n---\n\n".join(parts) if parts else "(nothing retrieved)")
    if graph_text:
        context += "\n\n## Symbol graph\n\n" + graph_text

    messages = [{"role": "system", "content": SYSTEM}]
    messages += history[-6:]
    messages.append({"role": "user", "content": f"{context}\n\n## Question\n\n{question}"})
    return messages, used


def sources_footer(hits: list[dict]) -> str:
    if not hits:
        return ""
    return "\n\n---\n**Sources**\n" + "\n".join(f"{i}. `{_label(h)}`" for i, h in enumerate(hits, 1))


# ------------------------------------------------------------------ API
class Message(BaseModel):
    role: str
    content: str | list | None = None


class ChatRequest(BaseModel):
    model: str = MODEL_ID
    messages: list[Message]
    stream: bool = False


class RetrieveRequest(BaseModel):
    query: str
    mode: str = "rerank"
    top_k: int | None = None


def _text(content) -> str:
    if isinstance(content, list):  # OpenAI multi-part content
        return "\n".join(p.get("text", "") for p in content if isinstance(p, dict))
    return content or ""


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/v1/models")
def models():
    return {"object": "list", "data": [{"id": MODEL_ID, "object": "model", "owned_by": "local"}]}


@app.post("/retrieve")
def retrieve_endpoint(req: RetrieveRequest):
    """Raw retrieval at a chosen layer (dense | bm25 | hybrid | rerank). Used by the eval."""
    if req.mode not in r.MODES:
        raise HTTPException(400, f"mode must be one of {r.MODES}")
    hits = r.retrieve(req.query, req.mode, req.top_k)
    return {"hits": hits, "graph": r.graph_context(req.query, hits)}


@app.post("/v1/chat/completions")
def chat(req: ChatRequest):
    msgs = [{"role": m.role, "content": _text(m.content)} for m in req.messages]
    if not msgs or msgs[-1]["role"] != "user":
        raise HTTPException(400, "last message must be from the user")
    question = msgs[-1]["content"]
    history = [m for m in msgs[:-1] if m["role"] in ("user", "assistant")]

    if question.lstrip().startswith("### Task:"):
        # OpenWebUI housekeeping (chat titles, tags, follow-ups): no retrieval needed.
        prompt, hits = msgs, []
    else:
        prompt, hits = build_messages(question, history)
    footer = sources_footer(hits)
    source_texts = [h.get("text", "") for h in hits]

    cid = f"chatcmpl-{uuid.uuid4().hex[:24]}"
    created = int(time.time())

    if not req.stream:
        answer = ollama.chat(prompt)
        content = answer + verify.footer(answer, source_texts) + footer
        return {
            "id": cid,
            "object": "chat.completion",
            "created": created,
            "model": MODEL_ID,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            # Not part of the OpenAI schema; clients ignore it. Read by the eval.
            "grounding": {
                "values": verify.checkable_values(answer) if hits else [],
                "unsupported": verify.unsupported(answer, source_texts) if hits else [],
            },
        }

    def chunk(delta: dict, finish: str | None = None) -> str:
        body = {
            "id": cid,
            "object": "chat.completion.chunk",
            "created": created,
            "model": MODEL_ID,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        return f"data: {json.dumps(body)}\n\n"

    def events():
        yield chunk({"role": "assistant", "content": ""})
        try:
            pieces = []
            for piece in ollama.chat_stream(prompt):
                pieces.append(piece)
                yield chunk({"content": piece})
            check = verify.footer("".join(pieces), source_texts)
            if check:
                yield chunk({"content": check})
            if footer:
                yield chunk({"content": footer})
        except Exception as e:
            log.exception("generation failed")
            yield chunk({"content": f"\n\n[error talking to Ollama at {config.OLLAMA_URL}: {e}]"})
        yield chunk({}, "stop")
        yield "data: [DONE]\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")
