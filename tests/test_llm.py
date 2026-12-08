"""common.llm against a fake OpenAI-compatible server (no GPU needed)."""
import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "services"))

REQUESTS: list[dict] = []


class FakeServer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, body: bytes, ctype: str = "application/json"):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        REQUESTS.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
        if self.path == "/v1/embeddings":
            # Returned out of order on purpose: the client must sort by index.
            data = [{"index": i, "embedding": [float(i), float(len(t))]} for i, t in enumerate(body["input"])]
            self._send(json.dumps({"data": data[::-1]}).encode())
        elif self.path == "/v1/chat/completions" and body.get("stream"):
            events = [{"choices": [{"delta": {"role": "assistant"}}]}]
            events += [{"choices": [{"delta": {"content": p}}]} for p in ("Hel", "lo")]
            sse = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
            self._send(sse.encode(), "text/event-stream")
        elif self.path == "/v1/chat/completions":
            self._send(json.dumps({"choices": [{"message": {"content": "answer"}}]}).encode())
        elif self.path == "/v1/rerank":
            results = [{"index": i, "relevance_score": 1.0 / (i + 1)} for i in range(len(body["documents"]))]
            self._send(json.dumps({"results": results[::-1]}).encode())
        else:
            self.send_error(404)


class LlmTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeServer)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{cls.server.server_port}/v1"
        os.environ.update(CHAT_URL=base, RERANK_URL=base, CHAT_API_KEY="k1", THINK="false")
        for m in [m for m in sys.modules if m.startswith("common")]:
            del sys.modules[m]
        from common import llm

        cls.llm = llm

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        REQUESTS.clear()

    def test_embed_batches_in_order_with_key(self):
        done = []
        vecs = self.llm.embed(["a", "bb", "ccc"], batch=2, on_batch=done.append)
        self.assertEqual(vecs, [[0.0, 1.0], [1.0, 2.0], [0.0, 3.0]])
        self.assertEqual(done, [2, 1])
        self.assertEqual(len(REQUESTS), 2)
        self.assertEqual(REQUESTS[0]["auth"], "Bearer k1")  # embed reuses the chat key
        self.assertEqual(REQUESTS[0]["body"]["model"], "Qwen/Qwen3-Embedding-4B")

    def test_query_gets_instruction_prefix(self):
        self.llm.embed_query("who calls Open")
        self.assertTrue(REQUESTS[0]["body"]["input"][0].startswith("Instruct: "))

    def test_chat_sends_thinking_switch(self):
        self.assertEqual(self.llm.chat([{"role": "user", "content": "hi"}]), "answer")
        body = REQUESTS[0]["body"]
        self.assertEqual(body["model"], "Qwen/Qwen3.8-27B")
        self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})
        self.assertFalse(body["stream"])

    def test_chat_stream(self):
        self.assertEqual("".join(self.llm.chat_stream([{"role": "user", "content": "hi"}])), "Hello")

    def test_describe_image_uses_chat_model_and_data_url(self):
        self.llm.describe_image(b"\x89PNG", "describe")
        body = REQUESTS[0]["body"]
        self.assertEqual(body["model"], "Qwen/Qwen3.8-27B")
        parts = body["messages"][0]["content"]
        self.assertTrue(parts[0]["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertEqual(parts[1], {"type": "text", "text": "describe"})

    def test_rerank_wraps_qwen3_template_and_maps_scores(self):
        scores = self.llm.rerank_remote("q?", ["d0", "d1", "d2"])
        self.assertEqual(scores, [1.0, 0.5, 1.0 / 3])
        body = REQUESTS[0]["body"]
        self.assertEqual(REQUESTS[0]["path"], "/v1/rerank")
        self.assertIn("<Query>: q?", body["query"])
        self.assertTrue(body["documents"][0].startswith("<Document>: d0"))
        self.assertTrue(body["documents"][0].endswith("</think>\n\n"))


if __name__ == "__main__":
    unittest.main()
