"""File watcher: keeps the index in step with the repos and docs folders.

Scans by polling rather than inotify, because file events do not cross the
Windows -> Docker bind-mount boundary. A manifest of content hashes means only
new and changed files are re-embedded, including across restarts.
"""
import hashlib
import json
import logging
import os
import time
from collections import defaultdict

import csharp
import docs
from common import graph, store
from progress import Bar, Overall

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("ingest")
failures = 0  # files or repos that failed in the current pass

REPOS_DIR = os.getenv("REPOS_DIR", "/data/repos")
DOCS_DIR = os.getenv("DOCS_DIR", "/data/docs")
STATE_DIR = os.getenv("STATE_DIR", "/data/state")
POLL_SECONDS = int(os.getenv("POLL_SECONDS", "5"))
MANIFEST = os.path.join(STATE_DIR, "manifest.json")
SKIP_DIRS = {"bin", "obj", ".git", ".vs", "node_modules", "packages"}


def note_failure() -> None:
    global failures
    failures += 1


def file_hash(path: str) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def load_manifest() -> dict:
    try:
        with open(MANIFEST, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_manifest(m: dict) -> None:
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = MANIFEST + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(m, f)
    os.replace(tmp, MANIFEST)


def walk(root: str, exts: set[str]):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if os.path.splitext(name)[1].lower() in exts and not name.startswith("~$"):
                yield os.path.join(dirpath, name)


def snapshot(root: str, exts: set[str]) -> dict[str, tuple[float, int]]:
    """Cheap change detector: path -> (mtime, size)."""
    snap = {}
    for path in walk(root, exts):
        try:
            st = os.stat(path)
            snap[path] = (st.st_mtime, st.st_size)
        except OSError:
            pass
    return snap


# ---------------------------------------------------------------- documents
def plan_docs(manifest: dict) -> dict:
    """Hash every document and work out which ones need (re)ingesting."""
    seen = set()
    pending = []  # (path, rel, digest) of new and changed documents
    hashed = 0
    for path in walk(DOCS_DIR, docs.DOC_EXTS):
        rel = "docs/" + os.path.relpath(path, DOCS_DIR).replace("\\", "/")
        seen.add(rel)
        try:
            digest = file_hash(path)
        except OSError:
            log.exception("failed on %s (will retry)", rel)
            note_failure()
            continue
        hashed += 1
        if manifest.get(rel) != digest:
            pending.append((path, rel, digest))
    return {"seen": seen, "pending": pending, "total": hashed}


def sync_docs(manifest: dict, plan: dict, overall: Overall) -> None:
    seen, pending = plan["seen"], plan["pending"]

    bar = Bar("docs", len(pending), overall=overall)
    for path, rel, digest in pending:
        try:
            log.info("ingesting %s", rel)
            chunks = docs.parse(path, rel)
            store.delete_path(rel)
            embedding = Bar(f"  embedding {os.path.basename(rel)}", len(chunks), unit="chunks", quiet=True,
                            overall=overall)
            store.upsert_chunks(chunks, on_progress=embedding.advance)
            manifest[rel] = digest
            save_manifest(manifest)
            overall.advance()
            bar.advance(note=f"{os.path.basename(rel)}: {len(chunks)} chunks")
        except Exception:
            log.exception("failed on %s (will retry)", rel)
            note_failure()
            bar.advance(note=f"{os.path.basename(rel)}: FAILED")

    for rel in [k for k in manifest if k.startswith("docs/") and k not in seen]:
        log.info("removing %s", rel)
        store.delete_path(rel)
        del manifest[rel]
        save_manifest(manifest)


# ---------------------------------------------------------------- C# repos
def plan_repo(repo: str, manifest: dict) -> dict:
    """Hash every .cs file in a repo and work out which ones changed or went away."""
    repo_dir = os.path.join(REPOS_DIR, repo)
    prefix = f"repos/{repo}/"

    hashes = {}
    for path in walk(repo_dir, {".cs"}):
        rel = prefix + os.path.relpath(path, repo_dir).replace("\\", "/")
        try:
            hashes[rel] = file_hash(path)
        except OSError:
            pass

    known = {k for k in manifest if k.startswith(prefix)}
    changed = [rel for rel, h in hashes.items() if manifest.get(rel) != h]
    removed = known - set(hashes)
    return {"hashes": hashes, "changed": changed, "removed": removed}


def sync_repo(repo: str, manifest: dict, plan: dict, overall: Overall) -> None:
    repo_dir = os.path.join(REPOS_DIR, repo)
    prefix = f"repos/{repo}/"
    hashes, changed, removed = plan["hashes"], plan["changed"], plan["removed"]
    if not changed and not removed:
        return

    log.info("repo %s: %d changed, %d removed; analysing", repo, len(changed), len(removed))
    result = csharp.analyze(repo_dir)

    # The graph is rebuilt whole: one edited file can change edges anywhere.
    graph.replace_repo(repo, result["symbols"], result["edges"])

    by_file = defaultdict(list)
    for s in result["symbols"]:
        by_file[prefix + s["file"]].append(s)

    for rel in removed:
        store.delete_path(rel)
        del manifest[rel]

    # Chunked up front so the bar can count chunks: embedding time follows
    # chunk count, and one large file can hold hundreds of them.
    file_chunks = {rel: csharp.chunks_for_file(repo, rel, by_file.get(rel, [])) for rel in changed}
    bar = Bar(f"repo {repo}", sum(len(c) for c in file_chunks.values()), unit="chunks", overall=overall)
    for n, rel in enumerate(changed, 1):
        bar.note = f"file {n}/{len(changed)} {rel[len(prefix):]}"
        store.delete_path(rel)
        store.upsert_chunks(file_chunks.pop(rel), on_progress=bar.advance)
        manifest[rel] = hashes[rel]
        overall.advance()
        if n % 25 == 0:
            save_manifest(manifest)
    save_manifest(manifest)
    log.info("repo %s: done (%d symbols, %d edges) | %s", repo, len(result["symbols"]), len(result["edges"]), overall)


def list_repos() -> list[str]:
    return sorted(
        d
        for d in os.listdir(REPOS_DIR)
        if os.path.isdir(os.path.join(REPOS_DIR, d)) and d not in SKIP_DIRS and not d.startswith(".")
    )


def plan_repos(manifest: dict) -> dict[str, dict]:
    plans = {}
    for repo in list_repos():
        try:
            plans[repo] = plan_repo(repo, manifest)
        except Exception:
            log.exception("repo %s failed (will retry)", repo)
            note_failure()
    return plans


def sync_repos(manifest: dict, plans: dict[str, dict], overall: Overall) -> None:
    repos = list_repos()
    for repo, plan in plans.items():
        try:
            sync_repo(repo, manifest, plan, overall)
        except Exception:
            log.exception("repo %s failed (will retry)", repo)
            note_failure()

    # Repos that were deleted or unmounted.
    gone = {k.split("/")[1] for k in manifest if k.startswith("repos/")} - set(repos)
    for repo in gone:
        log.info("removing repo %s", repo)
        for rel in [k for k in manifest if k.startswith(f"repos/{repo}/")]:
            store.delete_path(rel)
            del manifest[rel]
        graph.replace_repo(repo, [], [])
        save_manifest(manifest)


def wait_for_dependencies() -> None:
    while True:
        try:
            store.ensure_collection()
            return
        except store.EmbeddingMismatch as e:
            log.error("%s", e)
            time.sleep(300)
        except Exception as e:
            log.warning("waiting for Qdrant and the embedding server (is the RunPod pod running?): %s", e)
            time.sleep(10)


def main() -> None:
    wait_for_dependencies()
    manifest = load_manifest()
    last = None
    log.info("watching %s and %s every %ss", REPOS_DIR, DOCS_DIR, POLL_SECONDS)
    while True:
        snap = (snapshot(REPOS_DIR, {".cs"}), snapshot(DOCS_DIR, docs.DOC_EXTS))
        if snap != last:
            # Let a burst of writes (git pull, file copy) settle before ingesting.
            time.sleep(POLL_SECONDS)
            settled = (snapshot(REPOS_DIR, {".cs"}), snapshot(DOCS_DIR, docs.DOC_EXTS))
            if settled == snap:
                global failures
                failures = 0
                # Everything is hashed before any work starts, so the bars can
                # show a position in the whole data folder, not just this pass.
                repo_plans = plan_repos(manifest)
                doc_plan = plan_docs(manifest)
                total = sum(len(p["hashes"]) for p in repo_plans.values()) + doc_plan["total"]
                todo = sum(len(p["changed"]) for p in repo_plans.values()) + len(doc_plan["pending"])
                overall = Overall(total, total - todo)
                if todo:
                    log.info("%d of %d files already indexed, %d to do", total - todo, total, todo)
                sync_repos(manifest, repo_plans, overall)
                sync_docs(manifest, doc_plan, overall)
                if failures:
                    # Leave `last` unset so the failed items are retried.
                    log.warning("%d item(s) failed; retrying in 60s | %s", failures, overall)
                    time.sleep(60)
                else:
                    last = settled
                    log.info("index up to date (%d files)", total)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
