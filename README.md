# NPrometheus: on-prem RAG

Docker stack for the four-stage architecture: data sources → ingestion → storage → serving.
Fix retrieval first; bigger hardware comes later.

| Stage | Component | Where it runs |
|---|---|---|
| 1. Data sources | C# repos, docs (PDF, DOCX, MD) | host folders, mounted read-only |
| 2. Ingestion | File watcher, doc parser, embedder | `ingest` container (Python) |
| | C# parser (Roslyn): symbol chunks + call graph | `roslyn` container (.NET 8) |
| 3. Storage | Qdrant: dense vectors + BM25, hybrid search | `qdrant` container |
| | Symbol graph: where-used, callers | SQLite on the `graph_data` volume |
| 4. Serving | RAG service: retrieve, rerank, prompt | `rag` container |
| | Ollama: Qwen3, Qwen2.5-VL, embeddings | **host** (not in Docker) |
| | OpenWebUI chat front end | `openwebui` container |
| | Eval set: score each layer | `eval` (run on demand) |

## Setup

1. Install Docker Desktop and Ollama on the host, then pull the models:

   ```bash
   ollama pull qwen3:14b
   ollama pull qwen2.5vl:7b
   ollama pull qwen3-embedding:0.6b
   ```

2. Copy `.env.example` to `.env` and set the two paths:

   - `REPOS_PATH`: a folder whose sub-folders are repos, e.g. `C:/src` containing `OneDispenser/`
   - `DOCS_PATH`: a folder containing `DocMaster/`, `DrawingMaster/`, ...

3. Start it:

   ```bash
   docker compose up -d --build
   ```

4. Watch the first ingest finish (`index up to date`):

   ```bash
   docker compose logs -f ingest
   ```

   Progress is logged as a bar with rate and ETA, one line every
   `PROGRESS_SECONDS` (default 2):

   ```
   repo OneDispenser [########----------------]  35% 980/2800 chunks 3.1/s ETA 9:47 | file 74/210 frmConfig.cs
   ```

5. Open http://localhost:3000 and pick the model **nprometheus**. The raw Ollama
   models are also listed, for comparing an answer with and without retrieval.

If containers cannot reach Ollama, set `OLLAMA_HOST=0.0.0.0` in the host
environment and restart Ollama.

The first start downloads the BM25 and reranker models (a few hundred MB) into
the `model_cache` volume. After that the stack runs without internet access.

## How it works

**Ingestion.** The watcher polls both folders (file events do not cross the
Windows → Docker mount) and keeps a hash manifest, so only new and changed
files are re-embedded.

- *C#*: Roslyn compiles each repo in memory and emits one chunk per symbol: a
  skeleton per type (header and member signatures) and one chunk per method,
  constructor, or property with logic. It also emits `calls`, `references` and
  `inherits` edges between symbols defined in the repo.
- *Docs*: text is split on headings and paragraphs. PDFs under a
  `DRAWING_HINTS` path, and any PDF page with almost no text layer, are
  rendered and described by Qwen2.5-VL; that description is what gets indexed.

**Retrieval.** Dense and BM25 searches run in Qdrant and are fused (RRF); the
top `CANDIDATES` are reranked by a cross-encoder and the top `TOP_K` go into the
prompt. Questions shaped like "who calls X" / "where is X used" are answered
from the symbol graph directly, since callers rarely resemble the question.

**Serving.** `rag` exposes an OpenAI-compatible API (`/v1/chat/completions`),
sets `num_ctx` on every Ollama request, and appends a source list to each answer.

## Eval

Copy [eval/questions.example.yaml](eval/questions.example.yaml) to
`eval/questions.yaml` and replace its entries with 15–20 questions whose answers
you know. `questions.yaml` is git-ignored because real questions quote your own
code and documents. Then:

```bash
docker compose run --rm eval
```

It prints hit/miss per question for each layer (dense, bm25, hybrid, rerank,
answer) and a score per layer. The first layer where a question flips is the
one to fix; a miss at every layer means the content never made it into the index.

Run it before and after every change to chunking, models or prompts.

## Useful commands

```bash
# Retrieval only, no generation
curl -s localhost:8000/retrieve -H "content-type: application/json" -d "{\"query\":\"who calls ValveDriver.Open\",\"mode\":\"rerank\"}"
```

```bash
# Rebuild the index from scratch (changing EMBED_MODEL requires this)
docker compose down && docker volume rm nprometheus_qdrant_data nprometheus_ingest_state nprometheus_graph_data
```

## Known limits

- Roslyn compiles without NuGet/project references, so calls into external
  packages are not in the graph, and overload resolution that depends on
  external types can pick the wrong candidate.
- The graph is rebuilt per repo on every C# change; fine for one solution,
  slow for very large ones.
- Vision descriptions are capped at `VISION_MAX_PAGES` pages per PDF.

## Later

GitHub / SMB / SharePoint / SQL sources; Postgres + pgvector; LangGraph.
