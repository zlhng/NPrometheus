"""Sync service: keeps the repos and docs folders in step with their sources.

- C# repos: shallow clones of GitHub repositories, pulled every SYNC_SECONDS.
- Documents: a mirror of a Cloudflare R2 bucket (S3 API), by ETag.

The ingest service watches both folders and indexes whatever changes, so this
service never talks to Qdrant or the models.
"""
import base64
import json
import logging
import os
import shutil
import subprocess
import time

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("sync")

REPOS_DIR = os.getenv("REPOS_DIR", "/data/repos")
DOCS_DIR = os.getenv("DOCS_DIR", "/data/docs")
STATE_DIR = os.getenv("STATE_DIR", "/data/sync-state")
SYNC_SECONDS = int(os.getenv("SYNC_SECONDS", "300"))
GITHUB_HOST = os.getenv("GITHUB_HOST", "https://github.com").rstrip("/")


# ------------------------------------------------------------------ GitHub repos
def parse_repos(spec: str) -> list[dict]:
    """'owner/name[@branch], ...' -> [{owner, name, branch}]."""
    repos = []
    for item in (s.strip() for s in spec.replace("\n", ",").split(",")):
        if not item:
            continue
        path, _, branch = item.partition("@")
        owner, _, name = path.strip().strip("/").partition("/")
        if not owner or not name or "/" in name:
            raise ValueError(f"GITHUB_REPOS entry '{item}' is not owner/name[@branch]")
        repos.append({"owner": owner, "name": name.removesuffix(".git"), "branch": branch.strip()})
    names = [r["name"] for r in repos]
    dupes = {n for n in names if names.count(n) > 1}
    if dupes:
        raise ValueError(f"GITHUB_REPOS has two repos with the same name: {', '.join(sorted(dupes))}")
    return repos


def _git(args: list[str], token: str, cwd: str | None = None) -> str:
    cmd = ["git"]
    if token:
        # Passed per command, so the token is never written into .git/config.
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        cmd += ["-c", f"http.extraHeader=Authorization: Basic {basic}"]
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    r = subprocess.run(cmd + args, cwd=cwd, env=env, capture_output=True, text=True, timeout=1800)
    if r.returncode:
        err = r.stderr.strip().replace(token, "***") if token else r.stderr.strip()
        raise RuntimeError(f"git {args[0]} failed: {err}")
    return r.stdout.strip()


def sync_repo(repo: dict, token: str, host: str = GITHUB_HOST) -> bool:
    """Clone or update one repo. Returns True when its checkout changed."""
    dest = os.path.join(REPOS_DIR, repo["name"])
    url = f"{host}/{repo['owner']}/{repo['name']}.git"
    if not os.path.isdir(os.path.join(dest, ".git")):
        shutil.rmtree(dest, ignore_errors=True)
        tmp = os.path.join(REPOS_DIR, f".{repo['name']}.cloning")  # hidden: ingest skips it
        shutil.rmtree(tmp, ignore_errors=True)
        args = ["clone", "--depth", "1", "--single-branch"]
        if repo["branch"]:
            args += ["--branch", repo["branch"]]
        _git(args + [url, tmp], token)
        os.replace(tmp, dest)
        log.info("cloned %s/%s", repo["owner"], repo["name"])
        return True

    branch = repo["branch"] or _git(["rev-parse", "--abbrev-ref", "HEAD"], token, dest)
    before = _git(["rev-parse", "HEAD"], token, dest)
    _git(["fetch", "--depth", "1", url, branch], token, dest)
    after = _git(["rev-parse", "FETCH_HEAD"], token, dest)
    if after == before:
        return False
    _git(["checkout", "-q", "-B", branch, "FETCH_HEAD"], token, dest)
    _git(["reset", "-q", "--hard", "FETCH_HEAD"], token, dest)
    _git(["clean", "-q", "-fd"], token, dest)
    log.info("updated %s/%s %s -> %s", repo["owner"], repo["name"], before[:8], after[:8])
    return True


def sync_repos(spec: str, token: str, host: str = GITHUB_HOST) -> int:
    """Returns the number of repos that failed."""
    repos = parse_repos(spec)
    os.makedirs(REPOS_DIR, exist_ok=True)
    failed = 0
    for repo in repos:
        try:
            sync_repo(repo, token, host)
        except Exception as e:
            failed += 1
            log.error("repo %s/%s: %s", repo["owner"], repo["name"], e)
    # Repos dropped from the list are deleted, and ingest drops them from the index.
    wanted = {r["name"] for r in repos}
    for name in os.listdir(REPOS_DIR):
        path = os.path.join(REPOS_DIR, name)
        if name not in wanted and not name.startswith(".") and os.path.isdir(path):
            log.info("removing %s (no longer in GITHUB_REPOS)", name)
            shutil.rmtree(path, ignore_errors=True)
    return failed


# ------------------------------------------------------------------ R2 documents
def r2_client():
    import boto3
    from botocore.config import Config

    endpoint = os.getenv("R2_ENDPOINT") or f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        region_name="auto",
        config=Config(retries={"max_attempts": 5, "mode": "standard"}),
    )


def _load_state(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save_state(path: str, state: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(path + ".tmp", path)


def _local_path(key: str, prefix: str) -> str | None:
    """Where an object goes under DOCS_DIR; None for folder markers and unsafe keys."""
    rel = key[len(prefix) :].lstrip("/")
    if not rel or rel.endswith("/"):
        return None
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    return os.path.join(DOCS_DIR, *parts)


def sync_docs(s3, bucket: str, prefix: str = "") -> dict:
    """Mirror bucket/prefix into DOCS_DIR. Only files this service downloaded are ever deleted."""
    state_path = os.path.join(STATE_DIR, "r2.json")
    state = _load_state(state_path)  # key -> etag of the local copy
    seen, stats = set(), {"downloaded": 0, "deleted": 0, "failed": 0}

    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents", []):
            key, etag = obj["Key"], obj["ETag"].strip('"')
            dest = _local_path(key, prefix)
            if dest is None:
                continue
            seen.add(key)
            if state.get(key) == etag and os.path.exists(dest):
                continue
            try:
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                tmp = dest + ".part"
                s3.download_file(bucket, key, tmp)
                os.replace(tmp, dest)
                state[key] = etag
                _save_state(state_path, state)
                stats["downloaded"] += 1
                log.info("downloaded %s", key)
            except Exception as e:
                stats["failed"] += 1
                log.error("download %s failed: %s", key, e)

    for key in [k for k in state if k not in seen]:
        dest = _local_path(key, prefix)
        if dest and os.path.exists(dest):
            os.remove(dest)
            log.info("deleted %s (removed from bucket)", key)
        del state[key]
        stats["deleted"] += 1
        _save_state(state_path, state)
    return stats


# ------------------------------------------------------------------ main loop
def main() -> None:
    repos_spec = os.getenv("GITHUB_REPOS", "")
    token = os.getenv("GITHUB_TOKEN", "")
    bucket = os.getenv("R2_BUCKET", "")
    prefix = os.getenv("R2_PREFIX", "")
    if not repos_spec:
        log.warning("GITHUB_REPOS is empty: no repos to index")
    if not bucket:
        log.warning("R2_BUCKET is empty: no documents to index")
    s3 = r2_client() if bucket else None

    while True:
        if repos_spec:
            try:
                sync_repos(repos_spec, token)
            except ValueError as e:  # bad GITHUB_REPOS: retrying will not help
                log.error("%s", e)
        if s3 is not None:
            try:
                stats = sync_docs(s3, bucket, prefix)
                if any(stats.values()):
                    log.info("R2 sync: %s", stats)
            except Exception as e:
                log.error("R2 sync failed: %s", e)
        time.sleep(SYNC_SECONDS)


if __name__ == "__main__":
    main()
