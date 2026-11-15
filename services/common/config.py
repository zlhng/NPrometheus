import os


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


OLLAMA_URL = os.getenv("OLLAMA_URL", "http://host.docker.internal:11434").rstrip("/")
QDRANT_URL = os.getenv("QDRANT_URL", "http://qdrant:6333")
COLLECTION = os.getenv("COLLECTION", "nprometheus")

EMBED_MODEL = os.getenv("EMBED_MODEL", "qwen3-embedding:0.6b")
# Layers of the embedding model to put on the GPU; empty leaves it to Ollama, 0 is CPU only.
EMBED_NUM_GPU = int(os.environ["EMBED_NUM_GPU"]) if os.getenv("EMBED_NUM_GPU", "").strip() else None
CHAT_MODEL = os.getenv("CHAT_MODEL", "qwen3:14b")
VISION_MODEL = os.getenv("VISION_MODEL", "qwen2.5vl:7b")
NUM_CTX = int(os.getenv("NUM_CTX", "16384"))
THINK = _bool("THINK", False)

# Qwen3-Embedding is instruction-tuned: queries get a task prefix, documents do not.
QUERY_PREFIX = os.getenv(
    "QUERY_PREFIX",
    "Instruct: Given a developer question, retrieve the source code or "
    "documentation passages that answer it\nQuery: ",
)

GRAPH_DB = os.getenv("GRAPH_DB", "/data/graph/symbols.db")
MODEL_CACHE = os.getenv("MODEL_CACHE", "/data/models")
RERANK_MODEL = os.getenv("RERANK_MODEL", "BAAI/bge-reranker-base")
CANDIDATES = int(os.getenv("CANDIDATES", "40"))
TOP_K = int(os.getenv("TOP_K", "8"))
