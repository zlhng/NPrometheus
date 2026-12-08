"""With the GPU pod stopped, search and rerank degrade instead of failing.
Uses Qdrant's in-memory mode and a stand-in BM25 encoder, so no downloads."""
import os
import re
import sys
import types
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "services"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "services", "rag"))


class FakeBm25:
    """Stand-in for fastembed's BM25: one sparse dimension per lower-cased word."""

    @staticmethod
    def _vec(text):
        import zlib

        import numpy as np

        idx = sorted({zlib.crc32(w.encode()) % 100_000 for w in re.findall(r"[a-z]+", text.lower())})
        return types.SimpleNamespace(indices=np.array(idx), values=np.ones(len(idx)))

    def embed(self, texts):
        return [self._vec(t) for t in texts]

    def query_embed(self, text):
        return [self._vec(text)]


def fake_embed(texts, batch=32, on_batch=None):
    # 3-dim vectors: enough for Qdrant, meaningless for ranking.
    return [[1.0, float(len(t) % 7), 0.5] for t in texts]


class FallbackTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cache = tempfile.mkdtemp()
        os.environ.update(MODEL_CACHE=cls.cache, RERANK_URL="http://127.0.0.1:9/v1", COLLECTION="t")
        for m in [m for m in sys.modules if m.startswith("common") or m == "retrieve"]:
            del sys.modules[m]
        from qdrant_client import QdrantClient

        from common import llm, store
        import retrieve

        cls.llm, cls.store, cls.retrieve = llm, store, retrieve
        store.client = QdrantClient(location=":memory:")
        store._bm25 = lambda: FakeBm25()
        with mock.patch.object(llm, "embed", fake_embed):
            store.ensure_collection()
            store.upsert_chunks(
                [
                    {"path": "repos/App/Valve.cs", "symbol": "ValveDriver.Open", "text": "void Open() { valve.Open(); }"},
                    {"path": "docs/manual.md", "text": "Calibrate the dispenser before the first run."},
                ]
            )

    def test_hybrid_falls_back_to_keywords(self):
        with mock.patch.object(self.llm, "embed", side_effect=ConnectionError("pod stopped")):
            hits = self.store.search("calibrate dispenser", 5, "hybrid")
            self.assertEqual(hits[0]["path"], "docs/manual.md")
            with self.assertRaises(ConnectionError):
                self.store.search("calibrate", 5, "dense")

    def test_rerank_keeps_hybrid_order_when_reranker_down(self):
        hits = [{"path": "a", "text": "x"}, {"path": "b", "text": "y"}, {"path": "c", "text": "z"}]
        out = self.retrieve.rerank("q", hits, 2)  # RERANK_URL points at a closed port
        self.assertEqual([h["path"] for h in out], ["a", "b"])

    def test_embedding_model_change_is_detected(self):
        with mock.patch.object(self.llm, "embed", return_value=[[0.0] * 5]):
            with self.assertRaises(self.store.EmbeddingMismatch):
                self.store.ensure_collection()


if __name__ == "__main__":
    unittest.main()
