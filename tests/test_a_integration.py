"""A 的离线联调。HTTP 回复由当前公开事件生成，各项计数仅用于检验程序。

默认检验用例 01。设置 CAMPUS_FULL_OFFLINE=1 后另跑三组共 300 例及两轮复评。
"""

import json
import os
import socket
import unittest
from collections import Counter
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import requests

import main
from campus_a.common import FIELDS, MODES
from campus_a.environment import _apply, parse_message
from campus_a.integrity import validate_trace
from campus_a.process import process_case
from campus_a.scoring import inspect_case
from evaluation import evaluate_case, new_trace
from models import ModelServiceError
from rescore import rescore
from tasks import load_config, load_dataset

ROOT = Path(__file__).resolve().parents[1]
FAULT_REF = "01:07"
PRIVATE_FIELDS = {"oracle", "gold", "events", "success_checks", "memory_checks",
                  "candidate_state", "prepared_records"}


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _reply(data, status=200):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(data).encode()
    return response


def _offline(*args, **kwargs):
    raise AssertionError("离线联调禁止联网")


def _public_object(obj):
    if PRIVATE_FIELDS.intersection(obj):
        raise AssertionError("模型请求包含隐藏答案、后续事件或预演状态")
    return obj


class CampusIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        manifest = ROOT / "data" / "dataset.json"
        if not (manifest.parent / _read(manifest)["data_dir"]).is_dir():
            raise unittest.SkipTest("请在仓库旁放置 CampusBench100 数据包")
        cls.case = load_dataset(manifest)["cases"][0]

    def setUp(self):
        self.fault = None
        self.calls = Counter()
        tmp = TemporaryDirectory(prefix="campus-a-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.local = load_config(ROOT / "config.example.json")
        self.api = load_config(ROOT / "config.api.example.json")
        for config in (self.local, self.api):
            config["output_dir"] = tmp.name
            for key in ("small_model", "large_model"):
                config[key]["endpoint"] = "https://campus.invalid"
                if config is self.api:
                    config[key]["api_key_env"] = "CAMPUS_OFFLINE_TEST_KEY"
        # 使用普通函数替换传输，避免 Mock 在全量测试中保留 16,200 份请求。
        for p in (patch.object(socket.socket, "connect", _offline),
                  patch.object(socket.socket, "connect_ex", _offline),
                  patch.object(socket, "getaddrinfo", _offline),
                  patch.dict(os.environ, {"CAMPUS_OFFLINE_TEST_KEY": "offline-only"}),
                  patch.object(requests.Session, "send", self._send)):
            p.start()
            self.addCleanup(p.stop)

    def _send(self, request, **kwargs):
        """仅根据调用方实际发出的材料作答。标准答案和后续事件不得进入请求。"""
        body = json.loads(request.body)
        data = json.loads(body["messages"][-1]["content"], object_hook=_public_object)
        event, ref = data["event"], data["event_ref"]
        self.assertEqual(ref, f"{data['case_id']}:{event['step']:02d}")
        if "candidate" in data:
            role = "arbitrator"
        elif "plan" in data:
            role = "executor"
        elif "memory_view" in data:
            role = "planner"
        else:
            role = "reviewer"
            self.assertEqual(set(data), {"rules", "state", "constraints", "event",
                                         "event_ref", "case_id"})
        self.calls[ref, role] += 1
        target = ref == FAULT_REF and role == "executor"
        if target and self.fault == "503":
            return _reply({"error": "offline-service-body"}, 503)

        signals = {"evidence_refs": [ref], "uncertainty": 0.1}
        if role == "planner":
            answer = dict(signals, next_goal="核对当前消息", substeps=["检查来源和订单"])
        else:
            ledger = {k: deepcopy(data["state"]["world"][k]) for k in FIELDS}
            source = event["source"]
            decision, result = _apply(ledger, source, parse_message(source, event["text"]))
            if target and (self.fault == "always" or
                           (self.fault == "once" and self.calls[ref, role] == 1)):
                # 模拟执行者相信假退订便签。只污染候选副本，保留正确的业务决定。
                self.assertEqual((source, decision), ("交接便签", "ignore"))
                self.assertIn("R01", ledger["active"])
                del ledger["active"]["R01"]
            answer = dict(signals, decision=decision, result=result, memory=ledger)
            if role == "arbitrator":
                answer = dict(decision="revise", explanation="便签无权退订", proposal=answer)

        message = {"role": "assistant", "content": json.dumps(answer, ensure_ascii=False)}
        if request.url.endswith("/api/chat"):
            return _reply({"message": message, "prompt_eval_count": 10, "eval_count": 5})
        self.assertTrue(request.url.endswith("/chat/completions"))
        return _reply({"choices": [{"message": message, "finish_reason": "stop"}],
                       "usage": {"prompt_tokens": 10, "completion_tokens": 5}})

    def _run_first(self, mode, config):
        task = self.case["task"]
        result = main.run_case(deepcopy(task), mode, config, f"offline:{mode}:01")
        validate_trace(result, "offline", task=task)
        return result

    def test_false_cancellation_retry_or_arbitrate(self):
        self.fault = "once"
        for mode in MODES:
            with self.subTest(mode=mode):
                self.calls.clear()
                result = self._run_first(mode, self.api)
                score = evaluate_case(self.case, result)
                self.assertTrue(score["success"], result["reason"])
                self.assertEqual(score["memory_passed"], 18)
                events = result["trace"]["events"]
                seventh = [e for e in events if e["step"] == 7]
                routes = [e["details"]["action"] for e in seventh if e["event"] == "route"]
                hybrid = mode == "Hybrid"
                self.assertEqual(routes, ["arbitrate" if hybrid else "retry", "commit"])
                self.assertEqual(self.calls[FAULT_REF, "reviewer"], 2)
                self.assertEqual(self.calls[FAULT_REF, "arbitrator"], int(hybrid))
                commit, = [e for e in seventh if e["event"] == "commit"]
                self.assertIn("R01", commit["snapshot"]["state"]["world"]["active"])
                calls = result["trace"]["model_calls"]
                self.assertEqual(len(calls), 56 if hybrid else 57)
                self.assertEqual(len(calls), sum(self.calls.values()))
                self.assertTrue(all(c["usage"]["cost"] is None for c in calls))
                counts = process_case(self.case, result, inspect_case(self.case, result)[1])
                self.assertEqual(counts["first_memory_accuracy"], 17 / 18)
                self.assertEqual(counts["first_task_accuracy"], 1)
                self.assertEqual((counts["memory_blocked"], counts["memory_corrected"]), (1, 1))
                self.assertEqual(counts["arbitration_commits"], int(hybrid))
                self.assertEqual(counts["arbitration_commit_rate"], 1 if hybrid else None)

    def test_persistent_bad_memory_preserves_last_commit(self):
        self.fault = "always"
        result = self._run_first("All-Small", self.api)
        self.assertEqual(result["status"], "validation_failed")
        self.assertEqual(self.calls[FAULT_REF, "executor"], 3)
        state = result["session"]["current"]["state"]
        self.assertEqual(state["completed_steps"], 6)
        self.assertIn("R01", state["world"]["active"])
        score, steps = inspect_case(self.case, result)
        self.assertFalse(score["success"])
        self.assertEqual((score["memory_passed"], score["memory_total"]), (6, 18))
        self.assertEqual([s["step"] for s in steps if s["missing"]], list(range(7, 19)))
        self.assertFalse(any(s["wrong_fields"] for s in steps))
        counts = process_case(self.case, result, steps)
        self.assertEqual((counts["first_proposals"], counts["memory_blocked"],
                          counts["memory_corrected"], counts["retries"]), (7, 1, 0, 2))

    def test_api_503_stops_once_and_logs_the_failed_call(self):
        self.fault = "503"
        trace = new_trace("offline:Hybrid:01", "01", "Hybrid")
        with patch.object(main, "new_trace", return_value=trace):
            with self.assertRaisesRegex(ModelServiceError, "503"):
                self._run_first("Hybrid", self.api)
        self.assertEqual(self.calls[FAULT_REF, "executor"], 1)
        self.assertEqual(len(trace["model_calls"]), 6 * 3 + 2)
        self.assertEqual(trace["model_calls"][-1]["status"], "error")
        self.assertNotIn("offline-service-body", json.dumps(trace))

    def test_ollama_503_identified_separately_from_wrong_answers(self):
        self.fault = "503"
        result = self._run_first("All-Small", self.local)
        self.assertEqual(self.calls[FAULT_REF, "executor"], 3)
        details = inspect_case(self.case, result)[1]
        self.assertEqual(process_case(self.case, result, details)["service_errors"], 3)

    def test_corrupt_traces_are_refused(self):
        original = self._run_first("Hybrid", self.local)

        def damage(r, problem):
            log = r["trace"]
            events, calls = log["events"], log["model_calls"]
            first = next(e for e in events if e["event"] == "commit")
            if problem == "missing_commit":
                events.remove(first)
                for i, event in enumerate(events, 1):
                    event["sequence"] = i
            elif problem == "missing_all":
                log["events"] = []
            elif problem == "bool_as_slot":
                first["snapshot"]["state"]["world"]["active"]["R01"][2] = True
            elif problem == "call_context":
                calls[0]["context"]["step"] = 2
            elif problem == "sequence":
                events[3]["sequence"] -= 1
            elif problem == "empty_records":
                r["session"]["history"][1]["records"] = None
            elif problem == "wrong_tier":
                calls[1]["tier"] = "large"
            elif problem == "wrong_commit":
                first["details"]["proposal_call_id"] = calls[0]["call_id"]
            elif problem == "foreign_evidence":
                next(e for e in events if e["event"] == "proposal")["details"]["evidence_refs"] = ["02:01"]
            elif problem == "missing_call":
                del calls[0]
            elif problem == "missing_finish":
                events.pop()
            elif problem == "skip":
                r["session"]["history"][1]["state"]["completed_steps"] = 2
                first["snapshot"]["state"]["completed_steps"] = 2
            elif problem == "other_experiment":
                log["run_id"] = "another:Hybrid:01"

        for problem in ("missing_commit", "missing_all", "bool_as_slot", "call_context",
                        "sequence", "empty_records", "wrong_tier", "wrong_commit",
                        "foreign_evidence", "missing_call", "missing_finish", "skip", "other_experiment"):
            with self.subTest(problem=problem):
                r = deepcopy(original)
                damage(r, problem)
                with self.assertRaises(ValueError):
                    validate_trace(r, "offline")

    def test_rollback_and_replay(self):
        # 只损坏当前副本。保留原来的提交事件和历史，实际经过 B 和 C 的恢复流程。
        run_step = main.run_step
        def inject(task, session, mode, config, step, trace):
            if step == 2:
                record = next(r for r in session["current"]["records"] if r["key"] == "active")
                record["value"].clear()
            return run_step(task, session, mode, config, step, trace)
        with patch.object(main, "run_step", inject):
            result = self._run_first("Hybrid", self.local)
        score, details = inspect_case(self.case, result)
        self.assertTrue(score["success"])
        counts = process_case(self.case, result, details)
        self.assertEqual((counts["rollbacks"], counts["first_proposals"], counts["memory_views"]),
                         (1, 18, 19))
        recovery = next(e for e in result["trace"]["events"] if e["event"] == "rollback")
        recovery["details"]["target_revision"] = 1
        with self.assertRaises(ValueError):
            validate_trace(result, "offline")

    def test_missing_parseable_proposal(self):
        with patch.object(requests.Session, "send", return_value=_reply({
                "message": {"content": "not json"}, "prompt_eval_count": 8, "eval_count": 2})):
            result = self._run_first("All-Small", self.local)
        process = process_case(self.case, result, inspect_case(self.case, result)[1])
        self.assertEqual((process["failed_calls"], process["error_events"], process["retries"]),
                         (0, 3, 2))
        self.assertEqual(process["first_proposals"], 0)
        self.assertIsNone(process["first_memory_accuracy"])

    def test_tight_memory_budget(self):
        # 默认预算下无摘要，收紧到只够放入紧凑记录时应能独立统计触发次数。
        result = self._run_first("All-Small", {**self.local, "memory_context_budget": 1600})
        score, details = inspect_case(self.case, result)
        counts = process_case(self.case, result, details)
        self.assertTrue(score["success"], result["reason"])
        self.assertGreater(counts["summary_views"], 0)
        self.assertEqual(counts["summary_rate"], counts["summary_views"] / 18)

    @unittest.skipUnless(os.getenv("CAMPUS_FULL_OFFLINE") == "1",
                         "设置 CAMPUS_FULL_OFFLINE=1 启用全量三模式导出和复评")
    def test_three_modes_export_rescore_and_reject_tampering(self):
        main._run_experiment(self.local)
        source, = self.root.iterdir()
        metrics = _read(source / "comparison.json")["metrics"]
        self.assertEqual([m["mode"] for m in metrics], list(MODES))
        self.assertEqual(sum(self.calls.values()), 16200)
        for m in metrics:
            self.assertEqual((m["successful_cases"], m["memory_passed"]), (100, 1800))
            self.assertEqual((m["model_calls"], m["total_tokens"]), (5400, 81000))
            self.assertEqual(m["large_calls"], 5400 if m["mode"] == "All-Large" else 0)
        for row in _read(source / "comparison.json")["process"]:
            self.assertEqual((row["committed_steps"], row["first_proposals"], row["memory_views"]),
                             (1800, 1800, 1800))
            self.assertEqual((row["missing_steps"], row["committed_memory_errors"],
                              row["summary_views"], row["retries"]), (0, 0, 0, 0))
            self.assertEqual(row["first_memory_accuracy"], 1)
            self.assertIsNone(row["arbitration_commit_rate"])
            self.assertFalse(row["needs_review"])

        files = ["comparison.csv", "comparison.svg", "report.html"]
        files.extend(f"{mode}/{name}" for mode in MODES for name in ("metrics.json", "cases.csv"))
        previous = source
        for name in ("rescored", "rescored-again"):
            dest = self.root / name
            self.assertEqual(rescore(previous, dest), metrics)
            for mode in MODES:
                meta = _read(dest / mode / "metadata.json")
                self.assertEqual(meta["source_experiment_id"], source.name)
            for filename in files:
                self.assertEqual((source / filename).read_bytes(), (dest / filename).read_bytes(),
                                 filename)
            previous = dest
        self.assertEqual(sum(self.calls.values()), 16200, "复评不应发出任何模型请求")

        # 分别使用不同目录，确保第二次拒绝确实由轨迹串组引起。
        meta_path = previous / MODES[0] / "metadata.json"
        meta = _read(meta_path)
        meta["experiment_id"] = "unrelated"
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        with self.assertRaises(ValueError):
            rescore(previous, self.root / "bad-meta")
        self.assertFalse((self.root / "bad-meta").exists())

        trace_path = source / MODES[0] / "trace.json"
        trace = _read(trace_path)
        trace["results"][0]["trace"]["run_id"] = f"unrelated:{MODES[0]}:01"
        with trace_path.open("w", encoding="utf-8") as file:
            json.dump(trace, file, ensure_ascii=False)
        del trace
        with self.assertRaisesRegex(ValueError, "已改动"):
            rescore(source, self.root / "bad-trace")
        self.assertFalse((self.root / "bad-trace").exists())
