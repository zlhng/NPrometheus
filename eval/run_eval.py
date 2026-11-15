"""Score each layer of the pipeline against eval/questions.yaml.

    docker compose run --rm eval                 # retrieval layers + answers
    docker compose run --rm eval python run_eval.py --no-answers   # retrieval only (fast)

Layers, in pipeline order:
    dense    vector search alone
    bm25     keyword search alone
    hybrid   both, fused
    rerank   hybrid candidates after the cross-encoder   <- what the chat model sees
    answer   the generated answer contains the expected phrases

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
    args = ap.parse_args()

    try:
        with open(args.questions, encoding="utf-8") as f:
            questions = yaml.safe_load(f) or []
    except FileNotFoundError:
        print(f"{args.questions} not found: copy questions.example.yaml to questions.yaml and fill it in", file=sys.stderr)
        return 2
    client = httpx.Client(base_url=RAG_URL, timeout=900)

    rows = []
    for i, q in enumerate(questions, 1):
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
        if phrases and not args.no_answers:
            resp = client.post(
                "/v1/chat/completions",
                json={"model": "nprometheus", "messages": [{"role": "user", "content": q["question"]}]},
            )
            resp.raise_for_status()
            text = resp.json()["choices"][0]["message"]["content"]
            row["answer_text"] = text
            row["answer"] = sum(p.lower() in text.lower() for p in phrases) / len(phrases)
        rows.append(row)
        print(f"[{i}/{len(questions)}] {q['question'][:70]}", file=sys.stderr)

    # ---- report
    def cell(v) -> str:
        if v is None:
            return "  -  "
        if isinstance(v, bool):
            return " hit " if v else " MISS"
        return f"{v:5.0%}"

    cols = LAYERS + ["answer"]
    print()
    print(f"{'#':>2}  " + "  ".join(f"{c:>6}" for c in cols) + "  question")
    for i, row in enumerate(rows, 1):
        print(f"{i:>2}  " + "  ".join(f"{cell(row[c]):>6}" for c in cols) + f"  {row['question'][:60]}")

    print("\nScore per layer")
    summary = {}
    for c in cols:
        vals = [float(row[c]) for row in rows if row[c] is not None]
        summary[c] = sum(vals) / len(vals) if vals else None
        shown = f"{summary[c]:.0%} ({len(vals)} scored)" if vals else "not scored"
        print(f"  {c:<7} {shown}")

    os.makedirs("results", exist_ok=True)
    out = os.path.join("results", time.strftime("%Y%m%d-%H%M%S") + ".json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"top_k": args.top_k, "summary": summary, "rows": rows}, f, indent=2)
    print(f"\nDetails (retrieved chunks, answers): eval/{out.replace(os.sep, '/')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
