"""已核验轨迹的离线过程统计。只读取提案、快照与日志，不参与正式判分。"""

from .common import FIELDS, milestone, require, same_field, same_orders


PROCESS_COLUMNS = (
    ("process_steps", "应处理业务步数"),
    ("first_proposals", "有可解析执行提案的步数"),
    ("first_proposal_coverage", "执行提案覆盖率"),
    ("first_task_correct", "首提案业务正确步数"),
    ("first_task_accuracy", "首提案业务正确率"),
    ("first_memory_correct", "首提案四项记忆全对步数"),
    ("first_memory_accuracy", "首提案记忆正确率"),
    ("first_memory_errors", "首提案记忆错误步数"),
    ("memory_blocked", "经校验拦截的错误记忆步数"),
    ("memory_block_rate", "错误记忆拦截率"),
    ("memory_corrected", "拦截后纠正并提交步数"),
    ("memory_correction_rate", "拦截后纠正提交率"),
    ("retries", "重试次数"),
    ("arbitration_calls", "仲裁请求数"),
    ("arbitration_commits", "仲裁后通过复审并提交次数"),
    ("arbitration_commit_rate", "仲裁请求提交率"),
    ("rollbacks", "回滚次数"),
    ("memory_views", "记忆视图数"),
    ("summary_views", "含压缩摘要的视图数"),
    ("summary_rate", "记忆视图摘要率"),
    ("error_events", "错误事件数"),
    ("failed_calls", "网关失败调用数"),
    ("service_errors", "HTTP 或网络异常调用数"),
    ("environment_errors", "环境错误用例数"),
)
_RATIOS = {
    "first_proposal_coverage": ("first_proposals", "process_steps"),
    "first_task_accuracy": ("first_task_correct", "first_proposals"),
    "first_memory_accuracy": ("first_memory_correct", "first_proposals"),
    "memory_block_rate": ("memory_blocked", "first_memory_errors"),
    "memory_correction_rate": ("memory_corrected", "memory_blocked"),
    "arbitration_commit_rate": ("arbitration_commits", "arbitration_calls"),
    "summary_rate": ("summary_views", "memory_views"),
}
PROCESS_RATES = set(_RATIOS)
_COUNTS = tuple(key for key, _ in PROCESS_COLUMNS if key not in PROCESS_RATES)


def _rates(counts):
    for name, (num, den) in _RATIOS.items():
        counts[name] = counts[num] / counts[den] if counts[den] else None
    return counts


def combine_process(rows):
    """相加原始次数后重算比例，分母为零时留空。"""
    counts = dict.fromkeys(_COUNTS, 0)
    for row in rows:
        for key in _COUNTS:
            counts[key] += row[key]
    return _rates(counts)


def _first_scores(case, step, proposal):
    oracle = case["oracle"]
    expected = oracle["success_checks"][step - 1]
    action = proposal["action"]
    task_ok = (action["decision"] == expected["decision"]
               and same_orders(action["result"], expected["result"]))
    updates = proposal["memory_updates"]
    values = {u["key"]: u["value"] for u in updates}
    memory = oracle["memory_checks"][step - 1]["expected"]
    memory_ok = (len(updates) == len(FIELDS) and set(values) == set(FIELDS)
                 and all(same_field(k, values[k], memory[k]) for k in FIELDS))
    return task_ok, memory_ok


def process_case(case, result, details):
    """每个业务步只取首个可解析执行提案，重试和回滚重放不重复计入首提案。

    拦截须有记忆校验拒绝记录。仅有错误事件或缺步不能证明拦截。
    纠正要求同一业务步另有提交，且该步正式诊断的业务和记忆均通过。
    仲裁分母使用实际请求，包含请求失败、拒绝仲裁及未通过复审的调用。
    """
    trace = result["trace"]
    counts = dict.fromkeys(_COUNTS, 0)
    counts["process_steps"] = len(details)
    counts["environment_errors"] = int(result["status"] == "environment_error")
    arbitrators = set()
    for call in trace["model_calls"]:
        if call["role"] == "arbitrator":
            arbitrators.add(call["call_id"])
        if call["status"] == "error":
            counts["failed_calls"] += 1
            error = call.get("error") or ""
            if " HTTP " in error or "模型请求异常" in error or "ModelServiceError" in error:
                counts["service_errors"] += 1
    counts["arbitration_calls"] = len(arbitrators)

    history = result["session"]["history"] if result["session"] else []
    steps = {s["revision"]: s["state"]["completed_steps"] for s in history}
    cid = case["task"]["case_id"]
    seen, wrong = set(), {}
    refused, reviewed, submitted = set(), set(), set()
    corrected = set()
    for event in trace["events"]:
        kind, data = event["event"], event["details"]
        if kind == "proposal":
            # 外层调度轮号在回滚后不再等于业务步号。
            rev = data["base_revision"]
            step = steps[rev] + 1
            require(data["source_role"] == "executor" and event["revision"] == rev
                    and data["evidence_refs"] == [milestone(cid, step)],
                    f"{cid} 执行提案的版本或事件证据不符")
            if step in seen:
                continue
            seen.add(step)
            task_ok, memory_ok = _first_scores(case, step, data)
            counts["first_task_correct"] += task_ok
            counts["first_memory_correct"] += memory_ok
            if not memory_ok:
                wrong[step] = data["call_id"]
        elif kind == "validation":
            if not data["passed"] and not data["memory"]["check"]["passed"]:
                refused.add(data["proposal_call_id"])
        elif kind == "review" and data["passed"] and not data["issues"]:
            reviewed.add(data["proposal_call_id"])
        elif kind == "commit":
            call_id = data["proposal_call_id"]
            submitted.add(call_id)
            step = steps[event["revision"]]
            if call_id in arbitrators and call_id in reviewed:
                counts["arbitration_commits"] += 1
            if wrong.get(step) in refused and wrong[step] != call_id:
                row = details[step - 1]
                if row["task_ok"] and row["memory_ok"]:
                    corrected.add(step)
        elif kind == "memory_view":
            counts["memory_views"] += 1
            counts["summary_views"] += bool(data["summary_source_ids"])
        elif kind == "retry":
            counts["retries"] += 1
        elif kind == "rollback":
            counts["rollbacks"] += 1
        elif kind == "error":
            counts["error_events"] += 1
    blocked = {step for step, ident in wrong.items() if ident in refused and ident not in submitted}
    counts.update(first_proposals=len(seen), first_memory_errors=len(wrong),
                  memory_blocked=len(blocked), memory_corrected=len(blocked & corrected))
    return _rates(counts)
