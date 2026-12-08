"""sync service: GitHub clone/pull (against a local repo) and R2 mirror (mocked S3)."""
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "services", "sync"))

import main as sync  # noqa: E402


def git(*args, cwd=None):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class RepoSyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = self.tmp.name
        # A "GitHub" laid out as <host>/<owner>/<name>.git
        self.host = "file://" + os.path.join(root, "gh")
        self.work = os.path.join(root, "work")
        bare = os.path.join(root, "gh", "acme", "App.git")
        git("init", "-q", "--bare", "-b", "main", bare)
        git("clone", "-q", bare, self.work)
        for k, v in (("user.email", "t@example.com"), ("user.name", "t")):
            git("config", k, v, cwd=self.work)
        self.commit("A.cs", "class A {}")
        git("push", "-q", "origin", "HEAD:main", cwd=self.work)
        sync.REPOS_DIR = os.path.join(root, "repos")

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self, name, text):
        with open(os.path.join(self.work, name), "w") as f:
            f.write(text)
        git("add", ".", cwd=self.work)
        git("commit", "-q", "-m", name, cwd=self.work)

    def test_parse_repos(self):
        self.assertEqual(
            sync.parse_repos("acme/App@dev, acme/Lib.git\n"),
            [{"owner": "acme", "name": "App", "branch": "dev"}, {"owner": "acme", "name": "Lib", "branch": ""}],
        )
        with self.assertRaises(ValueError):
            sync.parse_repos("justname")
        with self.assertRaises(ValueError):
            sync.parse_repos("a/App,b/App")

    def test_clone_update_and_remove(self):
        repo = {"owner": "acme", "name": "App", "branch": ""}
        dest = os.path.join(sync.REPOS_DIR, "App")
        os.makedirs(os.path.join(sync.REPOS_DIR, "Old"))

        self.assertEqual(sync.sync_repos("acme/App", "", self.host), 0)
        self.assertTrue(os.path.exists(os.path.join(dest, "A.cs")))
        self.assertFalse(os.path.exists(os.path.join(sync.REPOS_DIR, "Old")))  # not listed: removed

        self.assertFalse(sync.sync_repo(repo, "", self.host))  # nothing new

        self.commit("B.cs", "class B {}")
        git("rm", "-q", "A.cs", cwd=self.work)
        git("commit", "-q", "-m", "rm A", cwd=self.work)
        git("push", "-q", "origin", "HEAD:main", cwd=self.work)
        self.assertTrue(sync.sync_repo(repo, "", self.host))
        self.assertTrue(os.path.exists(os.path.join(dest, "B.cs")))
        self.assertFalse(os.path.exists(os.path.join(dest, "A.cs")))

    def test_bad_repo_is_counted_not_raised(self):
        self.assertEqual(sync.sync_repos("acme/Missing", "", self.host), 1)


class DocsSyncTest(unittest.TestCase):
    def setUp(self):
        try:
            import boto3
            from moto import mock_aws
        except ImportError:
            self.skipTest("boto3/moto not installed")
        self.mock = mock_aws()
        self.mock.start()
        self.s3 = boto3.client("s3", region_name="us-east-1")
        self.s3.create_bucket(Bucket="docs")
        self.tmp = tempfile.TemporaryDirectory()
        sync.DOCS_DIR = os.path.join(self.tmp.name, "docs")
        sync.STATE_DIR = os.path.join(self.tmp.name, "state")

    def tearDown(self):
        self.mock.stop()
        self.tmp.cleanup()

    def put(self, key, body):
        self.s3.put_object(Bucket="docs", Key=key, Body=body)

    def read(self, *parts):
        with open(os.path.join(sync.DOCS_DIR, *parts), "rb") as f:
            return f.read()

    def test_mirror(self):
        self.put("DocMaster/spec.md", b"v1")
        self.put("DrawingMaster/", b"")  # folder marker
        self.put("../escape.md", b"x")  # unsafe key
        stats = sync.sync_docs(self.s3, "docs")
        self.assertEqual(stats, {"downloaded": 1, "deleted": 0, "failed": 0})
        self.assertEqual(self.read("DocMaster", "spec.md"), b"v1")
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "escape.md")))

        self.assertEqual(sync.sync_docs(self.s3, "docs")["downloaded"], 0)  # unchanged

        self.put("DocMaster/spec.md", b"v2")
        sync.sync_docs(self.s3, "docs")
        self.assertEqual(self.read("DocMaster", "spec.md"), b"v2")

        open(os.path.join(sync.DOCS_DIR, "local-only.md"), "w").close()
        self.s3.delete_object(Bucket="docs", Key="DocMaster/spec.md")
        self.assertEqual(sync.sync_docs(self.s3, "docs")["deleted"], 1)
        self.assertFalse(os.path.exists(os.path.join(sync.DOCS_DIR, "DocMaster", "spec.md")))
        # A file the sync did not download is left alone.
        self.assertTrue(os.path.exists(os.path.join(sync.DOCS_DIR, "local-only.md")))

    def test_prefix(self):
        self.put("nprometheus/a.md", b"a")
        self.put("other/b.md", b"b")
        sync.sync_docs(self.s3, "docs", "nprometheus/")
        self.assertEqual(self.read("a.md"), b"a")
        self.assertFalse(os.path.exists(os.path.join(sync.DOCS_DIR, "other")))


if __name__ == "__main__":
    unittest.main()
