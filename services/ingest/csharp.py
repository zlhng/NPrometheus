"""C# ingestion: ask the Roslyn service for symbols + graph, turn symbols into chunks."""
import os

import httpx

ROSLYN_URL = os.getenv("ROSLYN_URL", "http://roslyn:8080")
MAX_SYMBOL_CHARS = 6000  # longer method bodies are split by lines
PART_LINES = 80
PART_OVERLAP = 10


def analyze(repo_dir: str) -> dict:
    """{symbols: [...], edges: [...], files: [...]} with file paths relative to repo_dir."""
    r = httpx.post(f"{ROSLYN_URL}/analyze", json={"root": repo_dir}, timeout=1800)
    r.raise_for_status()
    return r.json()


def _parts(text: str) -> list[str]:
    if len(text) <= MAX_SYMBOL_CHARS:
        return [text]
    lines = text.splitlines()
    step = PART_LINES - PART_OVERLAP
    return ["\n".join(lines[i : i + PART_LINES]) for i in range(0, max(len(lines) - PART_OVERLAP, 1), step)]


def chunks_for_file(repo: str, rel_path: str, symbols: list[dict]) -> list[dict]:
    """One chunk per symbol (type skeleton, method, constructor, property with logic)."""
    chunks = []
    for s in symbols:
        header = f"// {s['kind']} {s['id']}\n// File: {rel_path} (lines {s['startLine']}-{s['endLine']})\n"
        for part, body in enumerate(_parts(s["text"])):
            chunks.append(
                {
                    "source": "code",
                    "repo": repo,
                    "path": rel_path,
                    "symbol": s["id"],
                    "name": s["name"],
                    "kind": s["kind"],
                    "container": s["container"],
                    "start_line": s["startLine"],
                    "end_line": s["endLine"],
                    "part": part,
                    "text": body,
                    "embed_text": header + body,
                }
            )
    return chunks
