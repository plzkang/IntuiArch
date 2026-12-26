"""Model API contract tests using only an in-process loopback service."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from threading import Thread
import time
import unittest
from unittest.mock import patch

from intuiarch.model import model_api as api


def response(content="KEEP", finish="stop", **extra):
    message = dict(role="assistant", content=content, reasoning_content="private-reasoning", **extra)
    return dict(choices=[dict(finish_reason=finish, message=message)],
                usage=dict(prompt_tokens=20, completion_tokens=8, total_tokens=28,
                           prompt_tokens_details={"cached_tokens": 4},
                           completion_tokens_details={"reasoning_tokens": 5}))


class Endpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        service = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        service.calls.append((self.path, self.headers.get("Authorization"), body))
        status, data = service.reply
        self.send_response(status)
        if status == 307:
            self.send_header("Location", "/redirected")
        self.end_headers()
        try:
            if data == "slow":
                # Each piece arrives quickly, but the complete body takes seconds.
                for _ in range(80):
                    self.wfile.write(b" ")
                    time.sleep(.05)
            else:
                self.wfile.write(data if isinstance(data, bytes) else json.dumps(data).encode())
        except (BrokenPipeError, ConnectionResetError):
            pass


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Endpoint)
        cls.addClassCleanup(cls.server.server_close)
        thread = Thread(target=cls.server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(cls.server.shutdown)

    def setUp(self):
        self.server.calls = []
        self.server.reply = 200, response()
        self.config = dict(model="local/example:1", key_env="INTUIARCH_TEST_API_KEY",
                           base_url=f"http://127.0.0.1:{self.server.server_port}/v1/")
        self.enterContext(patch.dict(os.environ, INTUIARCH_TEST_API_KEY="test-only-api-token"))

    def test_validate(self):
        for url in ("http://localhost:8001", "http://[::1]:11434/v1", "https://example.org/proxy/v1"):
            api.validate(dict(self.config, base_url=url))
        for update in (dict(model=""), dict(max_tokens=True), dict(max_tokens=0),
                       dict(reasoning_effort="fake"), dict(key_env="BAD=NAME"),
                       dict(base_url="https://example.org", key_env=None),
                       *(dict(base_url=url) for url in (
                           "http://example.org", "https://name:pw@example.org/v1", "file:///tmp/api",
                           "http://[::1]foo/v1", "https://example.org:0", "https://example.org:65540",
                           "https://example.org/v1#fragment", "https://example.org/v1?key=x",
                           "https://example.org/v1/chat/completions", "http://127.0.0.1/../v1"))):
            with self.subTest(update=update), self.assertRaises(ValueError):
                api.validate(dict(self.config, **update))

    def test_request_and_receipt(self):
        result = api.invoke(self.config, "模型任务", 5)
        self.assertEqual(result["status"], "OK")
        self.assertEqual(result["answer"], "KEEP")
        self.assertEqual(result["tools"], [])
        self.assertEqual(result["usage"], dict(input_tokens=20, output_tokens=8,
                                               cached_input_tokens=4, reasoning_output_tokens=5,
                                               cache_write_input_tokens=0))
        self.assertGreaterEqual(result["wall_ms"], 0)
        self.assertNotIn("private-reasoning", str(result))
        self.assertNotIn("test-only-api-token", str(result))
        self.assertEqual(self.server.calls, [
            ("/v1/chat/completions", "Bearer test-only-api-token",
             dict(model="local/example:1", messages=[dict(role="user", content="模型任务")], stream=False))])
        result = api.invoke(dict(self.config, key_env=None, max_tokens=321, reasoning_effort="high"),
                            "new request", 5)
        self.assertEqual(result["status"], "OK")
        path, auth, body = self.server.calls[-1]
        self.assertIsNone(auth)
        self.assertEqual(body["max_tokens"], 321)
        self.assertEqual(body["reasoning_effort"], "high")
        self.assertEqual(body["messages"], [{"role": "user", "content": "new request"}])

    def test_reject_missing_key_without_contacting_service(self):
        del os.environ["INTUIARCH_TEST_API_KEY"]
        self.assertEqual(api.invoke(self.config, "x", 5)["status"], "INFRA_ERROR")
        self.assertEqual(api.invoke(self.config, "x", 0)["status"], "BUDGET_EXCEEDED")
        self.assertEqual(self.server.calls, [])

    def test_no_retry_redirect_or_error_leak(self):
        for status, payload in [(429, {"error": "secret-error"}), (307, b"x"), (200, b"malformed"),
                                (200, response("test-only-api-token")), (200, response(["not text"])),
                                (200, b"x" * (api._RESPONSE_BYTES + 1))]:
            with self.subTest(status=status):
                self.server.reply = status, payload
                self.server.calls.clear()
                reply = api.invoke(self.config, "task", 5)
                self.assertEqual(len(self.server.calls), 1)
                self.assertEqual(reply, dict(status="INFRA_ERROR", answer="", usage={}, tools=[],
                                             wall_ms=reply["wall_ms"]))

    def test_timeout_is_for_the_whole_response(self):
        self.server.reply = 200, "slow"
        reply = api.invoke(self.config, "task", .65)
        self.assertEqual(reply["status"], "BUDGET_EXCEEDED")
        self.assertLess(reply["wall_ms"], 2500)
        self.assertEqual(len(self.server.calls), 1)

    def test_usage_tools_and_truncation(self):
        usage = api._usage(dict(prompt_tokens=10, completion_tokens=4,
                                prompt_tokens_details=None, completion_tokens_details=None,
                                prompt_cache_hit_tokens=3))
        self.assertEqual((usage["cached_input_tokens"], usage["reasoning_output_tokens"]), (3, 0))
        for update in (dict(prompt_tokens=False), dict(completion_tokens=3.5),
                       dict(completion_tokens=-1), dict(total_tokens=100),
                       dict(prompt_tokens_details={"cached_tokens": 21}),
                       dict(completion_tokens_details={"reasoning_tokens": -1})):
            with self.subTest(update=update), self.assertRaises(ValueError):
                row = response()
                row["usage"].update(update)
                api._parse(row, None)
        for payload in (response(tool_calls=[{"name": "hidden-tool"}]),
                        response(finish="function_call"), response(finish="tool_calls")):
            result = api._parse(payload, None)
            self.assertEqual(result["status"], "TOOL_VIOLATION")
            self.assertNotIn("hidden-tool", str(result))
            self.assertEqual(result["answer"], "")
        result = api._parse(response(finish="length"), None)
        self.assertEqual(result["status"], "BUDGET_EXCEEDED")
        self.assertEqual(result["answer"], "")
        self.assertEqual(result["usage"]["output_tokens"], 8)
