import hashlib
import hmac
import io
import json
import re
import subprocess
import threading
import time
import traceback
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse as Reply

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
key = Path("/key").read_text().strip()
assert len(key) >= 32
limit = 32 << 20
busy = threading.Lock()
status = "Idle"
root = Path("/data")


async def save_pdf(request):
    sha256, sha1 = hashlib.sha256(), hashlib.sha1()
    size = 0
    header = bytearray()
    tmp = root / "docs" / ".mobile-upload.part"
    try:
        with tmp.open("wb") as out:
            async for chunk in request.stream():
                size += len(chunk)
                if size > 200 << 20:
                    return Reply("PDF exceeds 200 MiB", 413)
                header.extend(chunk[:5-len(header)])
                sha256.update(chunk)
                sha1.update(chunk)
                out.write(chunk)
        if header != b"%PDF-":
            return Reply("Expected a PDF", 400)
        name = "mobile-" + sha256.hexdigest()[:20] + ".pdf"
        tmp.replace(root / "docs" / name)
        return {"docs/" + name: sha1.hexdigest()}
    finally:
        tmp.unlink(missing_ok=True)


def publish_repo(repo):
    archive = bytearray()
    with httpx.stream("GET", f"https://codeload.github.com/{repo}/zip/HEAD", timeout=60) as res:
        res.raise_for_status()
        for block in res.iter_bytes(65536):
            archive.extend(block)
            if len(archive) > limit:
                raise ValueError("Repository archive exceeds 32 MiB")
    name = repo.replace("/", "-") + "-" + hashlib.sha256(archive).hexdigest()[:12]
    folder = root / "repos"
    expected = {}
    with TemporaryDirectory(dir=folder / "bin") as stage, zipfile.ZipFile(io.BytesIO(archive)) as z:
        size = 0
        for info in z.infolist():
            parts = info.filename.split("/")[1:]
            if not parts or not parts[-1].endswith(".cs") or parts[-1].startswith("~$"):
                continue
            if set(parts) & {"bin", "obj", ".git", ".vs", "node_modules", "packages"}:
                continue
            if any(p in {"", ".", ".."} or re.search(r"[\\:]", p) for p in parts):
                raise ValueError("Unsafe source path")
            size += info.file_size
            if size > 100 << 20 or len(expected) >= 10000:
                raise ValueError("Source exceeds 100 MiB or 10000 files")
            path = Path(stage, *parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            body = z.read(info)
            with path.open("xb") as f:
                f.write(body)
            expected["repos/" + name + "/" + "/".join(parts)] = hashlib.sha1(body).hexdigest()
        if not expected:
            raise ValueError("No C# source found")
        if not (folder / name).exists():
            Path(stage).rename(folder / name)
    return expected


def confirm_pdf(rel):
    global status
    from common import store, config

    def count():
        return store.client.count(config.COLLECTION, count_filter=store._path_filter(rel), exact=True).count

    cache = Path("/ocr") / hashlib.file_digest((root / rel).open("rb"), "sha256").hexdigest()
    if not (cache / "pages").is_file():
        if not count():
            raise ValueError("PDF yielded zero chunks. Run OCR before evaluation.")
        return
    pages = int((cache / "pages").read_text())
    for _ in range(25920):
        ready = len(list(cache.glob("*.txt")))
        status = f"Waiting for OCR: {ready}/{pages} pages"
        if (cache / "complete").exists():
            break
        time.sleep(10)
    else:
        raise ValueError("OCR timed out")
    chunks = []
    for page in range(1, pages + 1):
        text = (cache / f"{page}.txt").read_text().strip()
        for offset in range(0, len(text), 1600):
            piece = text[offset:offset + 1800]
            chunks.append(dict(source="doc", path=rel, title=Path(rel).name, page=page,
                               part=len(chunks), text=piece, ocr=True,
                               embed_text=f"Document: {rel} (page {page})\n\n{piece}"))
            if offset + 1800 >= len(text):
                break
    if not chunks:
        raise ValueError("OCR yielded no text")
    for i in range(0, len(chunks), 16):
        status = f"Indexing OCR: {i}/{len(chunks)} chunks"
        store.upsert_chunks(chunks[i:i + 16])
    if count() != len(chunks):
        raise ValueError("Indexed OCR count mismatch")
    print(f"Indexed {len(chunks)} chunks from {len({c['page'] for c in chunks})}/{pages} pages", flush=True)


pending = Path("results/.mobile-pending")


def evaluate():
    global status
    if pending.exists():
        name = pending.read_text().strip()
        if not re.fullmatch(r"[0-9]{8}-[0-9]{6}", name):
            raise ValueError("Invalid evaluation checkpoint")
    else:
        name = time.strftime("%Y%m%d-%H%M%S")
        pending.write_text(name)
    log = Path("results") / (name + ".jsonl")
    report = log.with_suffix(".json")
    log.touch(exist_ok=True)
    for attempt in range(3):
        status = f"Running full evaluation {name}, pass {attempt + 1}"
        result = subprocess.run(["python", "-u", "run_eval.py", "--resume", str(log),
                                 "--report", str(report)])
        if result.returncode == 3:
            raise RuntimeError("Another evaluator holds the results lock")
        result.check_returncode()
        failed = json.loads(report.read_text())["failed"]
        if not failed:
            break
    pending.unlink()
    status = f"Finished with {failed} failed questions. See eval/{report}"


def resume_pending():
    global status
    try:
        evaluate()
    except Exception as exc:
        traceback.print_exc()
        status = f"Resume failed: {exc}"
    finally:
        busy.release()


def run(expected, repo):
    global status
    try:
        if repo:
            (root / "repos/bin").mkdir(exist_ok=True)
            expected = publish_repo(repo)
        status = f"Waiting for indexing of {len(expected)} file(s)"
        for _ in range(51840):
            try:
                manifest = json.loads(Path("/state/manifest.json").read_text())
                if all(manifest.get(k) == v for k, v in expected.items()):
                    break
            except FileNotFoundError:
                pass
            time.sleep(5)
        else:
            raise ValueError("Indexing timed out after 72 hours")
        if not repo:
            confirm_pdf(next(iter(expected)))
        evaluate()
    except Exception as exc:
        traceback.print_exc()
        status = "Failed: " + str(exc).splitlines()[0][:200] if str(exc) else "Failed. Check mobile logs."
    finally:
        busy.release()


@app.api_route("/{action}", methods=["GET", "POST"])
async def handle(action: str, request: Request):
    global status
    if not hmac.compare_digest(request.headers.get("authorization", "").encode(), ("Bearer " + key).encode()):
        return Reply("Invalid upload key", 401)
    if action == "status":
        return Reply(status)
    if request.method != "POST" or action not in {"pdf", "github"}:
        return Reply("Unknown request", 404)
    maximum = 200 << 20 if action == "pdf" else 1024
    if not 0 < int(request.headers.get("content-length", "0")) <= maximum:
        return Reply("Upload size outside allowed range", 413)
    if not busy.acquire(False):
        return Reply("Busy. Try again later. " + status, 409)
    started = False
    try:
        repo = expected = None
        if action == "github":
            data = await request.body()
            repo = data.decode(errors="replace").removeprefix("https://github.com/").rstrip("/").removesuffix(".git")
            if not re.fullmatch(r"[a-zA-Z0-9-]+/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*", repo):
                return Reply("Use https://github.com/owner/repo", 400)
        else:
            expected = await save_pdf(request)
            if isinstance(expected, Reply):
                return expected
        status = "Preparing import"
        threading.Thread(target=run, args=(expected, repo), daemon=True).start()
        started = True
        return Reply("Accepted. Tap Check latest job for progress.", 202)
    finally:
        if not started:
            busy.release()


if __name__ == "__main__":
    if pending.exists() and busy.acquire(False):
        threading.Thread(target=resume_pending, daemon=True).start()
    uvicorn.run(app, host="0.0.0.0", port=8787)
