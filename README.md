# NPrometheus: RAG over C# repos and engineering docs

Four stages: data sources → ingestion → storage → serving. Fix retrieval first;
bigger models come later.

| Stage | Component | Where it runs |
|---|---|---|
| 1. Data sources | C# repos, cloned and pulled from GitHub | `sync` container, OCI |
| | Docs (PDF, DOCX, MD, TXT), mirrored from a Cloudflare R2 bucket | `sync` container, OCI |
| 2. Ingestion | File watcher, doc parser, embedding calls | `ingest` container, OCI |
| | C# parser (Roslyn): symbol chunks + call graph | `roslyn` container (.NET 8), OCI |
| 3. Storage | Qdrant: dense vectors + BM25, hybrid search | `qdrant` container, OCI |
| | Symbol graph: where-used, callers | SQLite on the `graph_data` volume, OCI |
| 4. Serving | RAG service: retrieve, rerank, prompt | `rag` container, OCI |
| | Models: Qwen3.8-27B (chat + vision), Qwen3-Embedding-4B, Qwen3-Reranker-0.6B | vLLM on a **RunPod GPU pod** |
| | Open WebUI chat front end | `openwebui` container, OCI |
| | Public access with login | **Cloudflare Tunnel + Access** |
| | Eval set: score each layer | `eval` (run on demand) |

The OCI server (Always Free, Ampere A1 arm64) runs 24/7 at no cost. The GPU pod
only needs to run while people ask questions or new files are being indexed.
While it is stopped, Open WebUI stays up, search falls back to keywords, answers
report that the model is unreachable, and ingestion waits and retries.

## Setup

### 1. RunPod: the models

1. Create a **GPU pod** with the *RunPod PyTorch* template and a 48 GB GPU
   (L40S, RTX 6000 Ada or A6000). Set the **volume disk** (mounted at
   `/workspace`) to 120 GB or more and, under *Expose HTTP ports*, enter
   `8001,8002,8003`. Don't attach a network volume: a pod with one can only be
   terminated, not stopped, and every new pod gets new URLs.
2. Open the pod's web terminal and run:

   ```bash
   cd /workspace && git clone https://github.com/zlhng/NPrometheus.git
   ```

   ```bash
   export API_KEY=$(openssl rand -hex 24) && echo $API_KEY
   ```

   ```bash
   bash /workspace/NPrometheus/runpod/start.sh
   ```

   Keep the key: the OCI server needs it. The first run installs vLLM and
   downloads the models (15–25 min). It ends by printing the three URLs for the
   OCI `.env`. After you stop and start the pod, run the last command again
   (with the same `API_KEY`); it takes 2–5 min.

The pod ID, and with it the URLs, stays the same across stop and start. If
RunPod can't restart a stopped pod because its GPU is taken, create a new pod
the same way: it gets new URLs, so update `.env` on OCI and run
`docker compose up -d`.

**Before the first run, check the model IDs** at the top of `runpod/start.sh`
on huggingface.co. To use a different model, set `CHAT_MODEL`, `EMBED_MODEL` or
`RERANK_MODEL` before `start.sh` and the same names in the OCI `.env`. On an
80 GB GPU you can use `Qwen/Qwen3-Embedding-8B` (see the comment in the script);
changing the embedding model means rebuilding the index (see below).

### 2. Cloudflare: documents and access

1. **R2:** create a bucket (e.g. `nprometheus-docs`) and upload your document
   folders (`DocMaster/`, `DrawingMaster/`, ...) in the dashboard or with
   `rclone`. Create an R2 API token with *Object Read* on that bucket and note
   the account ID, access key ID and secret.
2. **Tunnel:** in Zero Trust → Networks → Tunnels, create a tunnel
   (*cloudflared*), copy its token, and add a public hostname, e.g.
   `nprometheus.example.com`, with service `http://openwebui:8080`.
3. **Access:** in Zero Trust → Access → Applications, add a self-hosted
   application for that hostname and allow only your team's emails.

### 3. OCI: the server

1. Create an Always Free **VM.Standard.A1.Flex** instance (4 OCPU, 24 GB,
   Ubuntu 24.04, 100 GB boot volume). No inbound ports besides SSH are needed:
   the tunnel connects outwards.
2. SSH in and run:

   ```bash
   git clone https://github.com/zlhng/NPrometheus.git && cd NPrometheus && bash deploy/oci/setup.sh
   ```

3. Log out and back in, then fill in `.env`: `GITHUB_REPOS`, `GITHUB_TOKEN`
   (fine-grained, read-only *Contents* on those repos), the `R2_*` values, the
   RunPod URLs and `CHAT_API_KEY`, and `CLOUDFLARE_TUNNEL_TOKEN`.
4. Start it and watch the first ingest finish (`index up to date`):

   ```bash
   docker compose up -d --build
   ```

   ```bash
   docker compose logs -f sync ingest
   ```

   Progress is logged as a bar with rate and ETA, one line every
   `PROGRESS_SECONDS` (default 2):

   ```
   repo OneDispenser [########----------------]  35% 980/2800 chunks 3.1/s ETA 9:47 | file 74/210 frmConfig.cs
   ```

5. Open your hostname, create the first Open WebUI account (it becomes the
   admin), and pick the model **nprometheus**. The raw chat model is also listed,
   for comparing an answer with and without retrieval.

## How it works

**Sync.** Every `SYNC_SECONDS` (default 300) the `sync` service shallow-clones or
pulls each repo in `GITHUB_REPOS` and mirrors the R2 bucket by ETag. Repos
removed from the list and objects removed from the bucket are deleted locally,
and ingest then drops them from the index.

**Ingestion.** The watcher polls both folders and keeps a hash manifest, so only
new and changed files are re-embedded.

- *C#*: Roslyn compiles each repo in memory and emits one chunk per symbol: a
  skeleton per type (header and member signatures) and one chunk per method,
  constructor, or property with logic. It also emits `calls`, `references` and
  `inherits` edges between symbols defined in the repo.
- *Docs*: text is split on headings and paragraphs. PDFs under a
  `DRAWING_HINTS` path, and any PDF page with almost no text layer, are
  rendered and described by the vision model (the chat model reads images);
  that description is what gets indexed. If the model server is down, the file
  is retried later rather than indexed without its drawings.

**Retrieval.** Dense and BM25 searches run in Qdrant and are fused (RRF); the
top `CANDIDATES` are reranked by Qwen3-Reranker on the GPU pod and the top
`TOP_K` go into the prompt. With `RERANK_URL` empty, a CPU reranker
(`LOCAL_RERANK_MODEL`) runs in the `rag` container instead. Questions shaped
like "who calls X" / "where is X used" are answered from the symbol graph
directly, since callers rarely resemble the question.

**Serving.** `rag` exposes an OpenAI-compatible API (`/v1/chat/completions`)
and appends a source list to each answer. It talks to the models through the
OpenAI-compatible API too, so any such server works (vLLM, Ollama's `/v1`, or a
hosted provider): set `CHAT_URL`, `EMBED_URL`, `RERANK_URL` and the model names.

## Eval

Copy [eval/questions.example.yaml](eval/questions.example.yaml) to
`eval/questions.yaml` and replace its entries with 15–20 questions whose answers
you know. `questions.yaml` is git-ignored because real questions quote your own
code and documents. Then, with the GPU pod running:

```bash
docker compose run --rm eval
```

It prints hit/miss per question for each layer (dense, bm25, hybrid, rerank,
answer) and a score per layer. The first layer where a question flips is the
one to fix; a miss at every layer means the content never made it into the index.

Run it before and after every change to chunking, models or prompts.

## Tests

No GPU, GitHub or Cloudflare needed:

```bash
pip install -r services/rag/requirements.txt -r services/sync/requirements.txt moto
```

```bash
python -m unittest discover -s tests -v
```

## Useful commands

```bash
# Retrieval only, no generation (on the OCI server)
curl -s localhost:8000/retrieve -H "content-type: application/json" -d "{\"query\":\"who calls ValveDriver.Open\",\"mode\":\"rerank\"}"
```

```bash
# Rebuild the index from scratch (changing EMBED_MODEL or EMBED_DIMENSIONS requires this)
docker compose down && docker volume rm nprometheus_qdrant_data nprometheus_ingest_state nprometheus_graph_data
```

## Known limits

- Roslyn compiles without NuGet/project references, so calls into external
  packages are not in the graph, and overload resolution that depends on
  external types can pick the wrong candidate.
- The graph is rebuilt per repo on every C# change; fine for one solution,
  slow for very large ones.
- Vision descriptions are capped at `VISION_MAX_PAGES` pages per PDF.
- The model servers must be restarted by hand (`runpod/start.sh`) after the pod
  starts.
- Your code and documents leave your network: they are stored on OCI and R2,
  and chunks of them are sent to the RunPod pod for embedding and answers.

## Later

Start the model servers automatically when the pod starts; SMB / SharePoint /
SQL sources; Postgres + pgvector; LangGraph.
