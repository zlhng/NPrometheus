# NPrometheus

Local RAG stack over C# repos and engineering documents. See [README.md](README.md)
for the architecture and setup. This file holds what the code does not say.

## Repository

- Remote: `https://github.com/zlhng/NPrometheus` (public), branch `main`.
- The repo is public, so nothing taken from the indexed source code or manuals
  may be committed: no excerpts, method names or part numbers in examples,
  tests, docs or commit messages. Use generic placeholders.
- Deliberately git-ignored and present only on the working machine: `.env`,
  `data/repos/*`, `data/docs/*`, `eval/questions.yaml` (real eval questions;
  `eval/questions.example.yaml` is the committed template).

## Running and checking

- No Python on the Windows host and no `gh` CLI. Test Python inside a
  container, e.g. `docker run --rm -v <dir>:/src:ro python:3.12-slim python /src/x.py`.
- Apply a change to ingestion with `docker compose up -d --build ingest`.
  `services/common` is shared: changes there also need `rag` rebuilt.
- Watch ingestion with `docker compose logs -f ingest | grep -v httpx`.
  It ends each pass with `index up to date`.
- Restarting ingest mid-repo loses progress since the last manifest save
  (every 25 files); a full first ingest takes hours on the laptop below, so
  avoid needless restarts.

## Hardware limits of the development laptop

i5-8365U (4 cores), 16 GB RAM, GeForce MX250 with 2 GB, Ollama on the host
using Vulkan.

- Embedding (`qwen3-embedding:0.6b`) manages only 36-59 tokens/s in any
  configuration. CPU-only was fastest, so `.env` sets `EMBED_NUM_GPU=0`.
  Ollama's default partial GPU offload was the slowest. The setting is sent on
  every embed request, ingest and query alike, because differing options make
  Ollama reload the model.
- A much faster ingest needs a smaller embedding model, which means a
  download and a rebuilt index (see README, "Rebuild the index").
- `qwen3:14b` is unusable here; `.env` uses `qwen3:4b` with `NUM_CTX=4096`
  and `TOP_K=4`.
- Vision descriptions of PDF pages sometimes time out; those pages fall back
  to their text layer and are logged as `vision failed ... timed out`.

## Conventions

- The ingest container has no TTY: progress is whole log lines from
  `services/ingest/progress.py`, never carriage-return bars such as tqdm.
- Machine-specific tuning goes in `.env`, with a neutral default in
  `docker-compose.yml` and a documented entry in `.env.example`.
