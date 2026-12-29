"""A 的离线验收。测试替身只存在于本进程或临时目录，不会提交或调用任何模型。"""

from copy import deepcopy
import csv
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parent
FW = ROOT
BENCH = ROOT.parent / "CampusBench100"
sys.path.insert(0, str(FW))
sys.path.insert(1, str(BENCH))

from tasks import load_dataset, validate_dataset, initialize_state, preview_transition
from evaluation import evaluate_case, aggregate_metrics, save_mode_results, save_comparison
from campus_a import current_event
from campus_a.common import FIELDS, MODES
from campus_a.environment import parse_message
from evaluate import evaluate as original_score
from rescore import rescore

CONFIG = json.loads((FW / "config.example.json").read_text(encoding="utf-8"))
CONFIG["small_model"]["model_id"] = "TEST-S"
CONFIG["large_model"]["model_id"] = "TEST-L"
DATASET = load_dataset(FW / "data/dataset.json")
CASES = DATASET["cases"]
GOLD = json.loads((BENCH / "data/gold.json").read_text(encoding="utf-8"))
PUBLIC = json.loads((BENCH / "data/test.json").read_text(encoding="utf-8"))


def proposal(case, i):
    expected = case["oracle"]["success_checks"][i - 1]
    return {"base_revision": i - 1, "call_id": f"fixture-{i}", "source_role": "executor",
            "evidence_refs": [expected["checkpoint_id"]], "uncertainty": 0.1, "memory_updates": [],
            "action": {k: deepcopy(expected[k]) for k in ("decision", "result")}}


def fixture(case, mode="Hybrid", steps=18):
    """构造只读打分输入，模拟 0 至 18 个已提交版本。故意不调用 C 的日志或 B 的提交函数。"""
    task = case["task"]
    cid = task["case_id"]
    state = initialize_state(task)
    hist = [{"revision": 0, "state": state, "records": []}]
    for i in range(1, steps + 1):
        out = preview_transition(task, state, proposal(case, i))
        if not out["check"]["passed"]:
            raise AssertionError((cid, i, out))
        state = out["candidate_state"]
        records = [{"record_id": f"{cid}.{i}.{k}", "key": k,
                    "value": deepcopy(state["world"][k]), "trust": "verified", "revision": i,
                    "evidence_refs": [f"{cid}:{i:02}"], "source_role": "executor",
                    "source_call_id": None} for k in FIELDS]
        hist.append({"revision": i, "state": state, "records": records})
    return {"status": "completed" if steps == 18 else "step_limit", "reason": "离线测试替身",
            "trace": {"run_id": "fixture", "case_id": cid, "mode": mode, "model_calls": [],
                      "events": []},
            "session": {"current": hist[-1], "history": hist}}


def call(mode, tier, ident, cid="01"):
    return {"call_id": ident, "tier": tier, "model_id": CONFIG[tier + "_model"]["model_id"],
            "context": {"run_id": "fixture", "case_id": cid, "step": 1, "attempt": 1,
                        "base_revision": 0, "mode": mode},
            "role": "executor", "purpose": "execute", "status": "ok", "error": None,
            "usage": {"input_tokens": 100, "output_tokens": 30, "cost": 0.00025, "currency": "CNY"}}


def mark_bad_record(result, step):
    result["session"]["history"][step]["records"][0]["value"].clear()


class DataAndEnvironment(unittest.TestCase):
    def test_01_fixed_population_and_file_inputs(self):
        validate_dataset(DATASET, CONFIG)
        self.assertEqual(len(CASES), 100)
        for path in (BENCH, BENCH / "data", BENCH / "data/test.json"):
            self.assertEqual(load_dataset(path)["fingerprint"], DATASET["fingerprint"])
        self.assertEqual(sum(c["task"]["required_steps"] for c in CASES), 1800)
        self.assertRaises(ValueError, validate_dataset, DATASET, {**CONFIG, "max_steps": 17})
        self.assertRaises(ValueError, validate_dataset, {**DATASET, "cases": CASES[:12]}, CONFIG)

    def test_02_malformed_inputs(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for f in ("gold.json", "rules.txt"):
                (root / f).write_bytes((BENCH / "data" / f).read_bytes())
            path = root / "test.json"
            for mutation in ("order", "source", "extra", "version", "missing"):
                data = deepcopy(PUBLIC)
                case = data["cases"][0]
                if mutation == "order":
                    case["case_id"] = "02"
                elif mutation == "source":
                    case["events"][0]["source"] = "白队"
                elif mutation == "extra":
                    case["events"][0]["decision"] = "accept"
                elif mutation == "version":
                    data["benchmark"] = "other"
                else:
                    case["events"].pop()
                path.write_text(json.dumps(data), encoding="utf-8")
                self.assertRaises(ValueError, load_dataset, root)
            path.write_text('{"x":1,"x":2}', encoding="utf-8")
            self.assertRaises(ValueError, load_dataset, root)

    def test_03_bad_assertions(self):
        for part, key, value in [("memory_checks", "id", "duplicate"),
                                 ("memory_checks", "expected", {}),
                                 ("success_checks", "decision", "no"),
                                 ("success_checks", "result", {"R01": ["青队", "B", 1, 2]}),
                                 ("success_checks", "result", {"R01": ["青队", "A", True, 2]})]:
            c = deepcopy(CASES[0])
            c["oracle"][part][0][key] = value
            self.assertRaises(ValueError, validate_dataset,
                              {**DATASET, "cases": [c, *CASES[1:]]}, CONFIG)

    def test_04_public_only_and_isolated(self):
        task = deepcopy(CASES[0]["task"])
        a, b = initialize_state(task), initialize_state(task)
        sent = json.dumps([task, a], ensure_ascii=False)
        for label in ("oracle", "memory_checks", "success_checks", "book R01", "events",
                      PUBLIC["cases"][0]["events"][1]["text"]):
            self.assertNotIn(label, sent)
        e = current_event(task, a)
        e["text"] = "修改副本"
        self.assertEqual(current_event(task, a), PUBLIC["cases"][0]["events"][0])
        a["world"]["qualified"].clear()
        self.assertEqual(b["world"]["qualified"], ["青队"])
        self.assertEqual(task["initial_state"], b["world"])
        task["initial_state"]["offline"].append("C")
        self.assertRaises(ValueError, initialize_state, task)

    def test_05_full_replay_and_1800_wrong_decisions(self):
        total = 0
        for c, pub, gold in zip(CASES, PUBLIC["cases"], GOLD["cases"], strict=True):
            t = c["task"]
            state = initialize_state(t)
            for event, expected in zip(pub["events"], gold["steps"], strict=True):
                mid = (t["case_id"], event["step"])
                self.assertEqual(current_event(t, state), event, mid)
                self.assertEqual(parse_message(event["source"], event["text"]), expected["op"], mid)
                p = proposal(c, event["step"])
                original = deepcopy((p, state))
                preview = preview_transition(t, state, p)
                self.assertEqual((p, state), original, mid)
                self.assertTrue(preview["check"]["passed"], mid)
                p["action"]["decision"] = "reject" if expected["decision"] == "accept" else "accept"
                denied = preview_transition(t, state, p)
                self.assertFalse(denied["check"]["passed"], mid)
                self.assertIsNone(denied["candidate_state"], mid)
                state = preview["candidate_state"]
                self.assertEqual(state["completed_steps"], event["step"])
                for k, v in expected["memory"].items():
                    actual = state["world"][k]
                    self.assertEqual(actual if k == "active" else sorted(actual),
                                     v if k == "active" else sorted(v), (mid, k))
                total += 1
            self.assertIsNone(current_event(t, state))
            self.assertFalse(preview_transition(t, state, p)["check"]["passed"])
        self.assertEqual(total, 1800)

    def test_06_invalid_payload_and_evidence(self):
        c = CASES[0]
        t = c["task"]
        state = initialize_state(t)
        p = proposal(c, 1)
        for bad in ({"source": "白队"}, {"step": True}, {"op": "down A"}, {"oracle": {}},
                    {"memory": {}}, {"result": {"R01": ["青队", "A", 1.0, 2]}}):
            q = {**p, "action": {**p["action"], **bad}}
            self.assertFalse(preview_transition(t, state, q)["check"]["passed"])
        self.assertFalse(preview_transition(t, state, {**p, "evidence_refs": []})["check"]["passed"])
        self.assertRaises(ValueError, preview_transition, t, state, {**p, "base_revision": False})
        state["world"]["offline"] = ["A", "A"]
        self.assertRaises(RuntimeError, preview_transition, t, state, p)

    def test_07_rejection_ignore_and_retry(self):
        result = fixture(CASES[0])
        hist = result["session"]["history"]
        def world(i):
            return hist[i]["state"]["world"]
        self.assertEqual(world(7)["last_response"]["decision"], "ignore")
        self.assertEqual(world(8)["last_response"]["decision"], "reject")
        self.assertIn("R01", world(8)["active"])
        self.assertEqual(world(10)["active"], world(11)["active"])
        self.assertIn("R01", world(13)["closed"])
        self.assertIn("R05", world(14)["active"])
        self.assertEqual(world(17)["last_response"]["decision"], "reject")


class Scoring(unittest.TestCase):
    def setUp(self):
        self.r = fixture(CASES[0])

    def score(self):
        return evaluate_case(CASES[0], self.r)

    def totals(self):
        return aggregate_metrics("Hybrid", [self.r], [self.score()], CONFIG)

    def test_08_final_state_and_memory_independent(self):
        self.assertTrue(self.score()["success"])
        mark_bad_record(self.r, 7)
        self.assertTrue(self.score()["success"])
        self.assertEqual(self.score()["memory_passed"], 17)
        self.r["session"]["history"][8]["state"]["world"]["last_response"]["decision"] = "accept"
        self.assertFalse(self.score()["success"])
        self.assertEqual(self.score()["memory_passed"], 17)

    def test_09_missing_or_unverified_records(self):
        hist = self.r["session"]["history"]
        hist[1]["records"] = []
        hist[2]["records"][0]["trust"] = "candidate"
        hist[3]["records"].append(deepcopy(hist[3]["records"][1]))
        hist[4]["records"][0]["value"]["R01"][2] = True
        hist[5]["records"][2]["value"].append("青队")
        hist[6]["state"]["world"]["active"] = {}
        self.assertEqual(self.score()["memory_passed"], 12)

    def test_10_rollback_does_not_erase_pollution(self):
        hist = self.r["session"]["history"]
        replay = deepcopy(hist[6:])
        mark_bad_record(self.r, 7)
        del hist[8:]
        for rev, snap in enumerate(replay, 8):
            snap["revision"] = rev
            hist.append(snap)
        self.r["session"]["current"] = hist[-1]
        events = [{"event": "init" if i == 0 else ("rollback" if i == 8 else "commit"),
                   "snapshot": deepcopy(snap), "revision": i} for i, snap in enumerate(hist)]
        self.r["trace"]["events"] = events
        self.assertTrue(self.score()["success"])
        self.assertEqual(self.score()["memory_passed"], 17)
        events[8]["snapshot"] = hist[9]
        self.assertRaises(ValueError, self.score)

    def test_11_missing_steps_and_failed_session(self):
        self.r = fixture(CASES[0], steps=8)
        self.assertFalse(self.score()["success"])
        self.assertEqual(self.score()["memory_passed"], 8)
        self.r["session"] = None
        self.r["status"] = "environment_error"
        self.assertEqual((self.score()["memory_passed"], self.score()["memory_total"]), (0, 18))

    def test_12_all_calls_and_missing_usage(self):
        s, l = call("Hybrid", "small", "s"), call("Hybrid", "large", "l")
        l["status"] = "error"
        self.r["trace"]["model_calls"] = [s, l]
        totals = self.totals()
        self.assertEqual(totals["total_tokens"], 260)
        self.assertEqual(totals["large_call_ratio"], 0.5)
        self.assertAlmostEqual(totals["total_cost"], 0.0005)
        l["usage"].update(input_tokens=None, cost=None)
        totals = self.totals()
        for k in ("total_cost", "total_input_tokens", "total_tokens"):
            self.assertIsNone(totals[k])
        self.assertEqual(totals["total_output_tokens"], 60)
        self.assertEqual(totals["missing_input_usage_calls"], 1)
        self.assertEqual(totals["missing_cost_calls"], 1)

    def test_13_bad_call_logs(self):
        self.assertIsNone(self.totals()["large_call_ratio"])
        self.assertEqual(self.totals()["total_cost"], 0)
        c = call("Hybrid", "small", "id")
        self.r["trace"]["model_calls"] = [c, c]
        self.assertRaises(ValueError, self.totals)
        self.r["trace"]["model_calls"] = [c]
        for change in ({"cost": -1}, {"input_tokens": True}, {"cost": float("inf")},
                       {"currency": "USD"}, {"output_tokens": 1.0}):
            saved = c["usage"]
            c["usage"] = {**saved, **change}
            self.assertRaises(ValueError, self.totals)
            c["usage"] = saved
        c["context"]["case_id"] = "02"
        self.assertRaises(ValueError, self.totals)

    def test_14_identity_and_tier(self):
        self.assertRaises(ValueError, evaluate_case, CASES[1], self.r)
        self.assertRaises(ValueError, aggregate_metrics, "Hybrid", [self.r], [], CONFIG)
        self.assertRaises(ValueError, aggregate_metrics, "Hybrid", [self.r]*2, [self.score()]*2, CONFIG)
        self.r["trace"]["mode"] = "All-Small"
        self.r["trace"]["model_calls"] = [call("All-Small", "large", "wrong")]
        self.assertRaises(ValueError, aggregate_metrics, "All-Small", [self.r], [self.score()], CONFIG)

    def test_15_compare_original_scores_with_faults(self):
        # 在两种轨迹中插入相同的错误，核对独立评分器的整例及记忆分母。
        baseline = deepcopy(GOLD)
        baseline["mode"] = "hybrid"
        baseline["cases"][0]["steps"][6]["memory"]["active"] = {}
        baseline["cases"][1]["steps"][17]["decision"] = "reject"
        baseline["cases"][2]["steps"].pop()
        ref = original_score(baseline, GOLD)["summary"]
        results = [fixture(c, steps=(17 if i == 2 else 18)) for i, c in enumerate(CASES)]
        mark_bad_record(results[0], 7)
        results[1]["session"]["current"]["state"]["world"]["last_response"]["decision"] = "reject"
        scores = [evaluate_case(c, r) for c, r in zip(CASES, results)]
        totals = aggregate_metrics("Hybrid", results, scores, CONFIG)
        for key in ("task_success_rate", "memory_consistency"):
            self.assertEqual(totals[key], ref[key])
        self.assertEqual(totals["memory_passed"], 1798)


def init_failure(mode, cid, source="offline_test"):
    """构造无模型、无提交的合法初始化失败。成功路径由真实调度联调测试覆盖。"""
    reason = "离线模拟初始化失败"
    events = [{"event": k, "sequence": i, "step": 0, "attempt": 0, "revision": -1,
               "snapshot": None, "details": d} for i, (k, d) in enumerate((
                   ("error", {"stage": "initialize", "reason": reason,
                              "oracle": {"a": "not-for-disk"}, "api_key": "not-for-disk"}),
                   ("finish", {"status": "environment_error"})), 1)]
    return {"status": "environment_error", "session": None, "reason": reason,
            "trace": {"case_id": cid, "mode": mode, "run_id": f"{source}:{mode}:{cid}",
                      "model_calls": [], "events": events}}


class Exports(unittest.TestCase):
    def test_16_three_modes_export_and_rescore(self):
        config = deepcopy(CONFIG)
        config["small_model"]["api_key"] = "not-for-disk"
        with TemporaryDirectory() as temp:
            base = Path(temp)
            root = base / "offline_test"
            summaries = []
            for mode in MODES:
                results = [init_failure(mode, c["task"]["case_id"]) for c in CASES]
                scores = [evaluate_case(c, result) for c, result in zip(CASES, results)]
                summary = aggregate_metrics(mode, results, scores, config)
                summaries.append(summary)
                args = base, root.name, mode, DATASET, config, results, scores, summary
                save_mode_results(*args)
                self.assertRaises(FileExistsError, save_mode_results, *args)
                folder = root / mode
                for f in ("trace.json", "metadata.json", "metrics.json"):
                    text = (folder / f).read_text(encoding="utf-8")
                    self.assertNotIn("not-for-disk", text)
                    self.assertNotIn('"oracle"', text)
                    self.assertNotIn('"success_checks"', text)
                rows = list(csv.reader((folder / "cases.csv").read_text(encoding="utf-8-sig").splitlines()))
                self.assertEqual(len(rows), 101)
                self.assertEqual(summary["memory_total"], 1800)
                report = json.loads((folder / "metrics.json").read_text(encoding="utf-8"))
                self.assertEqual(report["extra"]["missing_steps"], 1800)
                self.assertEqual(report["extra"]["wrong_memory_steps_by_field"], {})
                self.assertTrue(report["extra"]["needs_review"])
                self.assertEqual(report["process"]["environment_errors"], 100)
                self.assertIsNone(report["process"]["first_memory_accuracy"])
            self.assertRaises(ValueError, save_comparison, base, root.name, summaries * 2)
            self.assertRaises(ValueError, save_comparison, base, root.name,
                              [{**summaries[0], "cases": 12}])
            self.assertRaises(ValueError, save_comparison, base, "../outside", summaries)
            save_comparison(base, root.name, summaries)
            self.assertRaises(FileExistsError, save_comparison, base, root.name, summaries)
            svg = ElementTree.parse(root / "comparison.svg")
            self.assertTrue(svg.getroot().tag.endswith("svg"))
            self.assertIn("混合调度", (root / "report.html").read_text(encoding="utf-8"))
            csv_rows = list(csv.reader((root / "comparison.csv").read_text(encoding="utf-8-sig").splitlines()))
            self.assertEqual(len(csv_rows), 4)
            self.assertEqual(csv_rows[2][9], "")  # 无调用时大模型占比未定义
            self.assertEqual(rescore(root, base / "rescored"), summaries)
            self.assertEqual((base / "rescored/comparison.csv").read_bytes(),
                             (root / "comparison.csv").read_bytes())

    def test_17_reject_unlogged_export(self):
        results = [init_failure("Hybrid", c["task"]["case_id"]) for c in CASES]
        results[0] = fixture(CASES[0])
        results[0]["trace"]["run_id"] = "offline_test:Hybrid:01"
        scores = [evaluate_case(c, r) for c, r in zip(CASES, results)]
        metrics = aggregate_metrics("Hybrid", results, scores, CONFIG)
        with TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                save_mode_results(Path(tmp), "offline_test", "Hybrid", DATASET,
                                  CONFIG, results, scores, metrics)
            self.assertFalse((Path(tmp) / "offline_test/Hybrid").exists())

    def test_18_legacy_run_and_wrong_identity(self):
        # 2788059 的主流程只有 comparison 和 metadata 携带实验编号。
        with TemporaryDirectory() as temp:
            base = Path(temp)
            root = base / "legacy"
            folder = root / "Hybrid"
            folder.mkdir(parents=True)
            cid = [c["task"]["case_id"] for c in CASES]
            manifest = {"experiment_id": "original", "benchmark": DATASET["dataset_id"],
                        "fingerprint": DATASET["fingerprint"], "metrics": [
                            {"mode": "Hybrid", "successful_cases": 99}]}
            meta = {"experiment_id": "original", "dataset_id": DATASET["dataset_id"],
                    "fingerprint": DATASET["fingerprint"], "mode": "Hybrid",
                    "case_ids": cid, "config": CONFIG}
            trace = {"benchmark": DATASET["dataset_id"], "fingerprint": DATASET["fingerprint"],
                     "mode": "Hybrid", "results": [init_failure("Hybrid", c, "original") for c in cid]}

            def write():
                for path, data in ((root / "comparison.json", manifest),
                                   (folder / "metadata.json", meta), (folder / "trace.json", trace)):
                    path.write_text(json.dumps(data), encoding="utf-8")

            write()
            metrics = rescore(root, base / "new", dataset_path=BENCH)
            self.assertEqual(metrics[0]["successful_cases"], 0)  # 不复用上次分数
            out = json.loads((base / "new/comparison.json").read_text(encoding="utf-8"))
            self.assertEqual(out["source_experiment_id"], "original")
            self.assertRaises(FileExistsError, rescore, root, base / "new")
            for obj, key, wrong in ((manifest, "benchmark", "other"),
                                    (meta, "experiment_id", "other"), (meta, "case_ids", cid[::-1]),
                                    (trace["results"][0]["trace"], "run_id", "other:Hybrid:01"),
                                    (trace, "fingerprint", "other")):
                with self.subTest(field=key):
                    old, obj[key] = obj[key], wrong
                    write()
                    with self.assertRaises(ValueError):
                        rescore(root, base / "invalid")
                    self.assertFalse((base / "invalid").exists())
                    obj[key] = old


if __name__ == "__main__":
    print("仅做离线回归，测试替身不代表实际模型性能。", flush=True)
    for script in ("verify_gold.py", "selftest.py"):
        subprocess.run([sys.executable, "-B", str(BENCH / script)], check=True, cwd=BENCH)
    unittest.main(verbosity=2)
