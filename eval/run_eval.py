"""Score each layer of the pipeline against eval/questions.yaml.

    docker compose run --rm eval                 # retrieval layers + answers
    docker compose run --rm eval python run_eval.py --no-answers   # retrieval only (fast)
    docker compose run --rm eval python run_eval.py --resume results/<run>.jsonl

Each question's result is appended to results/<run>.jsonl as soon as it is
scored, so a long run that stops (timeout, sleep, restart) loses at most one
question; --resume continues it, skipping questions already in that file. A
question whose request fails is recorded with its error and skipped.

Layers, in pipeline order:
    dense    vector search alone
    bm25     keyword search alone
    hybrid   both, fused
    rerank   hybrid candidates after the cross-encoder   <- what the chat model sees
    answer   the generated answer contains the expected phrases
    grounded share of the answer's values (numbers, part codes) that appear in
             the sources it was given; below 100% means it stated something
             the sources do not say (see "unsupported" in the results file)

Reading the table: the first layer where a question turns from miss to hit (or
hit to miss) is the layer to fix. A miss at every retrieval layer means the
content is not in the index (ingestion/chunking problem), not a ranking problem.
"""
import argparse
import json
import os
import sys
import time

import httpx
import yaml

RAG_URL = os.getenv("RAG_URL", "http://localhost:8000")
LAYERS = ["dense", "bm25", "hybrid", "rerank"]


def is_hit(hits: list[dict], q: dict) -> bool:
    for h in hits:
        path = h.get("path", "").lower()
        symbol = h.get("symbol", "").lower()
        if any(p.lower() in path for p in q.get("expect_paths") or []):
            return True
        if any(s.lower() in symbol for s in q.get("expect_symbols") or []):
            return True
    return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--questions", default="questions.yaml")
    ap.add_argument("--top-k", type=int, default=8)
    ap.add_argument("--no-answers", action="store_true", help="skip generation, score retrieval only")
    ap.add_argument("--resume", help="continue the run recorded in this results/*.jsonl file")
    ap.add_argument("--report", help="destination for the summary JSON")
    args = ap.parse_args()

    try:
        with open(args.questions, encoding="utf-8") as f:
            questions = yaml.safe_load(f) or []
    except FileNotFoundError:
        print(f"{args.questions} not found: copy questions.example.yaml to questions.yaml and fill it in", file=sys.stderr)
        return 2
    client = httpx.Client(base_url=RAG_URL, timeout=httpx.Timeout(3600, connect=15))

    os.makedirs("results", exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    # Both Compose and mobile evaluators share this directory.
    if sys.platform == "linux":
        import fcntl
        lock = open("results/.eval.lock", "a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("An evaluation is already running", file=sys.stderr)
            return 3
    log_path = args.resume or os.path.join("results", stamp + ".jsonl")
    done = {}
    if args.resume:
        with open(args.resume, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    r = json.loads(line)
                    if "error" not in r:
                        done[r["question"]] = r
        print(f"resuming {args.resume}: {len(done)} questions already scored", file=sys.stderr)
    log = open(log_path, "a", encoding="utf-8")

    rows, failed = [], 0
    for i, q in enumerate(questions, 1):
        if q["question"] in done:
            rows.append(done[q["question"]])
            continue
        try:
            while True:
                try:
                    row = score(client, q, args)
                    break
                except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadError) as exc:
                    print(f"[{i}/{len(questions)}] RAG unavailable ({exc}), retrying in 60s", file=sys.stderr)
                    time.sleep(60)
        except (httpx.HTTPError, KeyError, ValueError) as e:
            failed += 1
            print(f"[{i}/{len(questions)}] FAILED {type(e).__name__}: {e}", file=sys.stderr)
            log.write(json.dumps({"question": q["question"], "error": f"{type(e).__name__}: {e}"}) + "\n")
            log.flush()
            continue
        rows.append(row)
        log.write(json.dumps(row) + "\n")
        log.flush()
        print(f"[{i}/{len(questions)}] {q['question'][:70]}", file=sys.stderr)
    log.close()

    # ---- report
    def cell(v) -> str:
        if v is None:
            return "  -  "
        if isinstance(v, bool):
            return " hit " if v else " MISS"
        return f"{v:5.0%}"

    cols = LAYERS + ["answer", "grounded"]
    print()
    print(f"{'#':>2}  " + "  ".join(f"{c[:6]:>6}" for c in cols) + "  question")
    for i, row in enumerate(rows, 1):
        print(f"{i:>2}  " + "  ".join(f"{cell(row[c]):>6}" for c in cols) + f"  {row['question'][:60]}")
        if row.get("unsupported"):
            print(f"{'':>4}not in sources: {', '.join(row['unsupported'][:10])}")

    print("\nScore per layer")
    summary = {}
    for c in cols:
        vals = [float(row[c]) for row in rows if row[c] is not None]
        summary[c] = sum(vals) / len(vals) if vals else None
        shown = f"{summary[c]:.0%} ({len(vals)} scored)" if vals else "not scored"
        print(f"  {c:<7} {shown}")

    if failed:
        print(f"\n{failed} question(s) failed and are not scored; rerun with --resume {log_path} to retry them")
    out = args.report or os.path.join("results", stamp + ".json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"top_k": args.top_k, "summary": summary, "failed": failed, "rows": rows}, f, indent=2)
    print(f"\nDetails (retrieved chunks, answers): eval/{out.replace(os.sep, '/')}")
    return 0


def score(client: httpx.Client, q: dict, args) -> dict:
    row = {"question": q["question"]}
    has_retrieval_target = bool(q.get("expect_paths") or q.get("expect_symbols"))
    for layer in LAYERS:
        if not has_retrieval_target:
            row[layer] = None
            continue
        resp = client.post("/retrieve", json={"query": q["question"], "mode": layer, "top_k": args.top_k})
        resp.raise_for_status()
        hits = resp.json()["hits"]
        row[layer] = is_hit(hits, q)
        if layer == "rerank":
            row["retrieved"] = [f"{h['path']} {h.get('symbol', '')}".strip() for h in hits]

    phrases = q.get("expect_answer") or []
    row["answer"] = None
    row["grounded"] = None
    if phrases and not args.no_answers:
        resp = client.post(
            "/v1/chat/completions",
            json={"model": "nprometheus", "messages": [{"role": "user", "content": q["question"]}]},
        )
        resp.raise_for_status()
        body = resp.json()
        text = body["choices"][0]["message"]["content"]
        row["answer_text"] = text
        row["answer"] = sum(p.lower() in text.lower() for p in phrases) / len(phrases)
        grounding = body.get("grounding") or {}
        values = grounding.get("values") or []
        row["unsupported"] = grounding.get("unsupported") or []
        # Share of the answer's values (numbers, part codes) found in its sources.
        row["grounded"] = 1 - len(row["unsupported"]) / len(values) if values else None
    return row


if __name__ == "__main__":
    sys.exit(main())
