"""独立验证过程指标的分母和归属，使用最小字段集，不依赖真实数据或模型。"""

import unittest

from campus_a.process import PROCESS_COLUMNS, PROCESS_RATES, combine_process, process_case


MEMORY = {"active": {}, "offline": [], "qualified": ["青队", "白队"], "closed": []}
CASE = {"task": {"case_id": "01"}, "oracle": {
    "success_checks": [{"decision": "ignore", "result": {}}] * 2,
    "memory_checks": [{"expected": MEMORY}] * 2,
}}


def event(kind, revision=0, **data):
    return {"event": kind, "revision": revision, "details": data}


def proposal(ident, revision=0, step=1, good=True):
    values = {**MEMORY, "qualified": ["白队", "青队"] if good else []}
    refs = [f"01:{step:02d}"]
    return event("proposal", revision, call_id=ident, source_role="executor",
                 base_revision=revision, evidence_refs=refs,
                 action={"decision": "ignore", "result": {}},
                 memory_updates=[{"key": k, "value": v, "evidence_refs": refs}
                                 for k, v in values.items()])


def blocked(ident):
    return event("validation", proposal_call_id=ident, passed=False,
                 memory={"check": {"passed": False}})


def measure(events, steps=(0,), calls=(), status="completed"):
    history = [{"revision": i, "state": {"completed_steps": step}}
               for i, step in enumerate(steps)]
    result = {"status": status, "session": {"history": history} if history else None,
              "trace": {"events": events, "model_calls": calls}}
    details = [{"task_ok": i in steps, "memory_ok": i in steps} for i in (1, 2)]
    return process_case(CASE, result, details)


class ProcessTests(unittest.TestCase):
    def test_first_parseable_proposal_and_retry(self):
        row = measure([event("error"), event("retry"), proposal("wrong", good=False),
                       blocked("wrong"), event("retry"), proposal("ok"),
                       event("commit", 1, proposal_call_id="ok")], (0, 1))
        self.assertEqual(row["first_proposal_coverage"], 0.5)
        self.assertEqual(row["first_task_accuracy"], 1)
        self.assertEqual(row["first_memory_accuracy"], 0)
        self.assertEqual(row["memory_block_rate"], 1)
        self.assertEqual(row["memory_correction_rate"], 1)
        self.assertEqual(row["retries"], 2)
        self.assertEqual(row["error_events"], 1)

    def test_arbitration_and_failed_request(self):
        calls = [{"role": "arbitrator", "call_id": "timeout", "status": "error",
                  "error": "模型请求异常：Timeout"},
                 {"role": "arbitrator", "call_id": "arb", "status": "ok"}]
        row = measure([proposal("bad", good=False), blocked("bad"), event("retry"),
                       event("arbitration", call_id="arb"),
                       event("review", proposal_call_id="arb", passed=True, issues=[]),
                       event("commit", 1, proposal_call_id="arb")], (0, 1), calls)
        self.assertEqual(row["arbitration_calls"], 2)
        self.assertEqual(row["arbitration_commits"], 1)
        self.assertEqual(row["arbitration_commit_rate"], 0.5)
        self.assertEqual(row["memory_corrected"], 1)
        self.assertEqual(row["service_errors"], 1)
        self.assertEqual(row["failed_calls"], 1)

    def test_rollback_replay_and_aggregate(self):
        full = measure([event("memory_view", summary_source_ids=[]), proposal("a"),
                        event("commit", 1, proposal_call_id="a"), event("rollback", 2),
                        event("memory_view", 2, summary_source_ids=["01:0:closed"]),
                        proposal("replay", 2, 1), event("commit", 3, proposal_call_id="replay"),
                        proposal("b", 3, 2), event("commit", 4, proposal_call_id="b")],
                       (0, 1, 0, 1, 2))
        self.assertEqual(full["first_proposals"], 2)
        self.assertEqual(full["rollbacks"], 1)
        self.assertEqual(full["summary_rate"], 0.5)
        partial = measure([proposal("bad", good=False), event("error")], status="model_error")
        self.assertEqual(partial["memory_blocked"], 0)
        self.assertIsNone(partial["memory_correction_rate"])
        total = combine_process([full, partial])
        self.assertEqual(total["first_memory_accuracy"], 2 / 3)
        self.assertEqual(total["first_proposal_coverage"], 3 / 4)
        self.assertEqual(total["summary_rate"], 0.5)
        self.assertEqual(set(total), {key for key, _ in PROCESS_COLUMNS})

    def test_unsubmitted_candidate_and_missing_coverage(self):
        bad = proposal("bad", good=False)
        bad["details"]["action"]["decision"] = "accept"
        row = measure([bad, blocked("bad")], status="validation_failed")
        self.assertEqual(row["first_task_correct"], 0)
        self.assertEqual(row["memory_blocked"], 1)
        self.assertEqual(row["memory_correction_rate"], 0)
        failure = measure([event("error")], (), status="environment_error")
        self.assertEqual(failure["first_proposal_coverage"], 0)
        self.assertIsNone(failure["first_task_accuracy"])
        self.assertEqual(failure["environment_errors"], 1)
        self.assertTrue(all(combine_process([])[k] is None for k in PROCESS_RATES))

    def test_rejects_foreign_evidence(self):
        wrong = proposal("bad-ref")
        wrong["details"]["evidence_refs"] = ["02:01"]
        with self.assertRaises(ValueError):
            measure([wrong])
