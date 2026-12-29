"""选装 CampusBench100 后的全量离线回归。只验证记忆和调度契约，不评估模型。"""

import json
import unittest
from copy import deepcopy
from pathlib import Path

from campus_a import current_event
from campus_a.common import FIELDS, milestone
from campus_a.environment import _apply, parse_message
from evaluation import evaluate_case, new_trace
from memory import commit_step, compress_memory, initialize_session, pollution, rollback
from scheduler import validate_step
from tasks import initialize_state, load_config, load_dataset

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "data" / "dataset.json"


def make_inputs(task, snapshot):
    """用当前公开事件构造确定性的输入替身，不读取后续事件或答案。"""
    state = snapshot["state"]
    event = current_event(task, state)
    ref = milestone(task["case_id"], event["step"])
    ledger = {key: deepcopy(state["world"][key]) for key in FIELDS}
    op = parse_message(event["source"], event["text"])
    decision, result = _apply(ledger, event["source"], op)
    common = {"base_revision": snapshot["revision"], "uncertainty": 0.1, "evidence_refs": [ref]}
    proposal = {
        **common, "call_id": "fixture-" + ref, "source_role": "executor",
        "action": {"decision": decision, "result": result},
        "memory_updates": [{"key": k, "value": ledger[k], "evidence_refs": [ref]} for k in FIELDS],
    }
    review = {**common, "call_id": "review-" + ref, "proposal_call_id": proposal["call_id"],
              "passed": True, "issues": []}
    return common, proposal, review


class CampusBenchMemory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        data_dir = MANIFEST.parent / json.loads(MANIFEST.read_text())["data_dir"]
        if not data_dir.exists():
            raise unittest.SkipTest("未安装外部 CampusBench100 数据包")
        cls.cases = load_dataset(MANIFEST)["cases"]
        cls.config = load_config(ROOT / "config.example.json")

    def test_full_replay_compression_and_faults(self):
        steps = 0
        for case in self.cases:
            task = case["task"]
            session = initialize_session(task, initialize_state(task))
            for step in range(1, task["required_steps"] + 1):
                with self.subTest(case=task["case_id"], step=step):
                    snap = session["current"]
                    view = compress_memory(task, snap, self.config)
                    limit = view["estimated_tokens"] - 1
                    compact = compress_memory(task, snap, {**self.config, "memory_context_budget": limit})
                    self.assertLessEqual(compact["estimated_tokens"], limit)
                    self.assertTrue(compact["summary_source_ids"])
                    recovered = {r["key"]: r["value"] for r in compact["relevant_records"]}
                    recovered.update(json.loads(compact["summary"]))
                    self.assertEqual(recovered, {k: snap["state"]["world"][k] for k in FIELDS})

                    plan, proposal, review = make_inputs(task, snap)
                    # 即使审核错误放行，篡改 C 机资格的提案也不能写入或回滚。
                    wrong = deepcopy(proposal)
                    update = next(u for u in wrong["memory_updates"] if u["key"] == "qualified")
                    update["value"] = sorted(set(update["value"]) ^ {"青队"})
                    bad = validate_step(task, snap, plan, wrong, review)
                    self.assertFalse(bad["passed"])
                    self.assertFalse(bad["memory"]["prepared_records"])
                    self.assertIsNone(bad["rollback_target"])
                    with self.assertRaises(ValueError):
                        commit_step(task, session, wrong, bad, self.config)

                    report = validate_step(task, snap, plan, proposal, review)
                    session = commit_step(task, session, proposal, report, self.config)
                    self.assertIsNone(pollution(session["current"]))
                    # 在独立副本中破坏已提交记录，验证恢复后原事件可重放。
                    damaged = deepcopy(session["current"])
                    fact = next(r for r in damaged["records"] if r["key"] == "qualified")
                    fact["value"] = update["value"]
                    issue = pollution(damaged)
                    restored = rollback({**session, "current": damaged}, issue["rollback_target"],
                                        str(issue["evidence_refs"]))
                    self.assertEqual(restored["current"], {**snap, "revision": snap["revision"] + 2})
                    self.assertEqual(current_event(task, restored["current"]["state"]),
                                     current_event(task, snap["state"]))
                    steps += 1

            result = {"session": session, "status": "completed", "reason": "离线回归",
                      "trace": new_trace("replay", task["case_id"], "Hybrid")}
            score = evaluate_case(case, result)
            self.assertTrue(score["success"], score["failure_reasons"])
            self.assertEqual(score["memory_passed"], task["required_steps"])
        self.assertEqual(steps, 1800)
