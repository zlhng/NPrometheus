import os


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


def _str(name: str, default: str = "") -> str:
    return os.getenv(name, "").strip() or default


def _int(name: str, default: int | None) -> int | None:
    value = os.getenv(name, "").strip()
    return int(value) if value else default


QDRANT_URL = os.getenv("QDRANT_URL", "http://qdrant:6333")
COLLECTION = os.getenv("COLLECTION", "nprometheus")

# ---- Model servers (OpenAI-compatible base URLs, ending in /v1) -------------
# Default deployment: one RunPod GPU pod running three vLLM servers (runpod/start.sh),
# reached through RunPod's proxy, e.g. https://<pod-id>-8001.proxy.runpod.net/v1
CHAT_URL = _str("CHAT_URL").rstrip("/")
CHAT_API_KEY = _str("CHAT_API_KEY")
CHAT_MODEL = _str("CHAT_MODEL", "Qwen/Qwen3.8-27B")

# The chat model also reads images, so vision defaults to the same server.
VISION_URL = _str("VISION_URL", CHAT_URL).rstrip("/")
VISION_API_KEY = _str("VISION_API_KEY", CHAT_API_KEY)
VISION_MODEL = _str("VISION_MODEL", CHAT_MODEL)

EMBED_URL = _str("EMBED_URL", CHAT_URL).rstrip("/")
EMBED_API_KEY = _str("EMBED_API_KEY", CHAT_API_KEY)
EMBED_MODEL = _str("EMBED_MODEL", "Qwen/Qwen3-Embedding-4B")
# Optional shorter vectors (Qwen3-Embedding supports Matryoshka sizes); empty = full size.
EMBED_DIMENSIONS = _int("EMBED_DIMENSIONS", None)

# Empty RERANK_URL: rerank on the CPU with LOCAL_RERANK_MODEL instead (slower, less accurate).
RERANK_URL = _str("RERANK_URL").rstrip("/")
RERANK_API_KEY = _str("RERANK_API_KEY", CHAT_API_KEY)
RERANK_MODEL = _str("RERANK_MODEL", "Qwen/Qwen3-Reranker-0.6B")
# "qwen3" wraps query/documents in Qwen3-Reranker's prompt; "none" sends them as-is.
RERANK_TEMPLATE = _str("RERANK_TEMPLATE", "qwen3").lower()
RERANK_INSTRUCTION = _str(
    "RERANK_INSTRUCTION",
    "Given a developer question, judge whether this source code or documentation passage helps answer it",
)
LOCAL_RERANK_MODEL = _str("LOCAL_RERANK_MODEL", "BAAI/bge-reranker-base")

# Context window of the chat model; must match --max-model-len on the server.
NUM_CTX = _int("NUM_CTX", 32768)
MAX_TOKENS = _int("MAX_TOKENS", None)
# Qwen "thinking" output: false/true, or empty to send nothing (servers that reject the field).
THINK = None if os.getenv("THINK", "false").strip() == "" else _bool("THINK", False)

# Qwen3-Embedding is instruction-tuned: queries get a task prefix, documents do not.
QUERY_PREFIX = os.getenv(
    "QUERY_PREFIX",
    "Instruct: Given a developer question, retrieve the source code or "
    "documentation passages that answer it\nQuery: ",
)

GRAPH_DB = os.getenv("GRAPH_DB", "/data/graph/symbols.db")
MODEL_CACHE = os.getenv("MODEL_CACHE", "/data/models")
CANDIDATES = int(os.getenv("CANDIDATES", "40"))
TOP_K = int(os.getenv("TOP_K", "8"))
