"""API 协议回归。所有请求都在 HTTP 发送前截获。"""

import io
import json
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from requests import Response, Timeout

from evaluation import new_trace
from guards import validate_spec
from main import smoke_test, trial
from models import ModelServiceError, invoke_model
from tasks import load_config

ROOT = Path(__file__).resolve().parents[1]


def response(payload, status=200):
    reply = Response()
    reply.status_code = status
    reply._content = json.dumps(payload).encode()
    return reply


def success():
    return {"choices": [{"message": {"content": '{"ok":true}'}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 4}}


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.config = load_config(ROOT / "config.api.example.json")
        self.spec = self.config["small_model"]
        self.trace = new_trace("test", "01", "Hybrid")
        self.request = {"role": "planner", "purpose": "plan", "tier": "small",
                        "payload": {"messages": [{"role": "user", "content": "输出 JSON"}]}}
        self.context = {"run_id": "test", "case_id": "01", "mode": "Hybrid", "step": 1,
                        "attempt": 1, "base_revision": 0}
        for tier in ("small", "large"):
            self.config[tier + "_model"]["endpoint"] = "https://mock.example.org/v1/"
        env = patch.dict(os.environ, {"DASHSCOPE_API_KEY": "fake-test-key-only"})
        env.start()
        self.addCleanup(env.stop)
        transport = patch("models.requests.Session.send", return_value=response(success()))
        self.send = transport.start()
        self.addCleanup(transport.stop)

    def invoke(self):
        return invoke_model(self.request, self.context, self.config, self.trace)

    def test_request_usage_and_no_secret_in_trace(self):
        self.spec.update(input_price_per_million=1, output_price_per_million=2)
        reply = self.invoke()
        request = self.send.call_args.args[0]
        body = json.loads(request.body)
        self.assertEqual(request.url, "https://mock.example.org/v1/chat/completions")
        self.assertEqual(request.headers["Authorization"], "Bearer fake-test-key-only")
        self.assertFalse(self.send.call_args.kwargs["allow_redirects"])
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertFalse(body["enable_thinking"])
        self.assertNotIn("options", body)
        self.assertNotIn("fake-test-key-only", str(body))
        self.assertNotIn("fake-test-key-only", json.dumps(self.trace))
        call, = self.trace["model_calls"]
        self.assertEqual(reply["call_id"], call["call_id"])
        self.assertNotIn("seed", call)
        self.assertEqual(call["usage"], {"input_tokens": 12, "output_tokens": 4,
                                         "currency": "CNY", "cost": 0.00002})

    def test_missing_key_blocks_both_tiers_before_request(self):
        self.config["large_model"]["api_key_env"] = "MISSING_TEST_CREDENTIAL"
        os.environ.pop("MISSING_TEST_CREDENTIAL", None)
        with self.assertRaises(ModelServiceError):
            smoke_test(self.config)
        self.send.assert_not_called()

    def test_smoke_test_is_bounded_and_does_not_read_data(self):
        with patch("main.load_dataset", side_effect=AssertionError), redirect_stdout(io.StringIO()):
            smoke_test(self.config)
        self.assertEqual(self.send.call_count, 2)
        for call in self.send.call_args_list:
            body = json.loads(call.args[0].body)
            self.assertEqual(len(body["messages"]), 1)
            self.assertNotIn("case_id", str(body))

    def test_trial_limits_each_mode_to_one_attempt(self):
        fake_dataset = {"cases": [{"task": {"case_id": "01"}, "oracle": {"private": "hidden"}}]}
        failed = {"reason": "拒绝", "trace": {"events": [], "model_calls": []}}
        with patch("main.load_dataset", return_value=fake_dataset), redirect_stdout(io.StringIO()), \
                patch("main.run_case", return_value=failed) as run:
            with self.assertRaisesRegex(RuntimeError, "首步未提交"):
                trial(self.config)
        self.assertEqual(run.call_count, 3)
        for call in run.call_args_list:
            self.assertEqual(call.args[0], {"case_id": "01"})
            self.assertEqual(call.args[2]["max_steps"], 1)
            self.assertEqual(call.args[2]["max_attempts_per_step"], 1)
        self.assertEqual(self.config["max_steps"], 30)
        self.send.assert_not_called()

    def test_rejects_unsafe_config(self):
        for change in ({"endpoint": "http://api.example.org/v1"}, {"api_key": "fake-test-key-only"},
                       {"api_key_env": "sk-invalid"}, {"enable_thinking": "false"},
                       {"endpoint": "https://host/v1/chat/completions"},
                       {"endpoint": "https://host/v1?token=oops"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                validate_spec({**self.spec, **change})
        self.send.assert_not_called()

    def test_http_failure_stops_without_echoing_body(self):
        for code in (302, 400, 401, 402, 403, 404, 429, 503):
            self.send.return_value = response({"error": "fake-test-key-only"}, code)
            with self.assertRaisesRegex(ModelServiceError, str(code)):
                self.invoke()
            self.assertEqual(self.trace["model_calls"][-1]["status"], "error")
        self.assertNotIn("fake-test-key-only", str(self.trace))
        self.assertEqual(len(self.trace["model_calls"]), 8)
        self.assertEqual(self.send.call_count, 8)

    def test_timeout_is_accounted_once_and_redacted(self):
        self.send.side_effect = Timeout("fake-test-key-only")
        with self.assertRaises(ModelServiceError) as raised:
            self.invoke()
        self.assertNotIn("fake-test-key-only", str(raised.exception))
        self.assertNotIn("fake-test-key-only", str(self.trace))
        call, = self.trace["model_calls"]
        self.assertEqual(call["status"], "error")
        self.assertIsNone(call["usage"]["cost"])

    def test_bad_completion_and_missing_usage(self):
        del self.spec["enable_thinking"]
        for choices in ([], [{"message": {"content": "{}"}, "finish_reason": "length"}],
                        [{"message": {"content": None}}]):
            self.send.return_value = response({"choices": choices})
            with self.assertRaises(RuntimeError):
                self.invoke()
            self.assertEqual(self.trace["model_calls"][-1]["status"], "error")
        self.send.return_value = response({**success(), "usage": None})
        self.invoke()
        self.assertNotIn("enable_thinking", json.loads(self.send.call_args.args[0].body))
        call = self.trace["model_calls"][-1]
        self.assertIsNone(call["usage"]["cost"])
        self.assertIsNone(call["usage"]["input_tokens"])
        self.assertIn("usage_warning", call)
