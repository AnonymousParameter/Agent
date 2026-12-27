"""离线业务与记忆评分。只统计已提交的快照和实际物理请求。"""

from decimal import Decimal
from math import isfinite

from .common import (
    FIELDS, IDS, MODES, STATUSES, STEPS, milestone, natural, require,
    same_field, same_orders,
)
from .dataset import checks


def _snapshots(result):
    """历史是计分依据。若同时记录了对应的事件快照，校验其与历史一致。"""
    session = result["session"]
    if session is None:
        return []
    history = session.get("history")
    require(isinstance(history, list) and history and session.get("current") == history[-1],
            "历史为空或当前快照与历史末尾不一致")
    by_revision = {}
    last = -1
    for snap in history:
        rev = snap.get("revision")
        require(natural(rev) and rev > last and (last >= 0 or rev == 0), "版本号必须从 0 递增")
        last = rev
        by_revision[rev] = snap
        state = snap.get("state")
        require(isinstance(state, dict) and natural(state.get("completed_steps"))
                and state["completed_steps"] <= STEPS
                and (rev != 0 or state["completed_steps"] == 0), "快照步号非法")
    for event in result["trace"]["events"]:
        if event["event"] in ("init", "commit", "rollback"):
            rev = event.get("revision")
            require(natural(rev) and rev in by_revision
                    and event.get("snapshot") == by_revision[rev], "日志与历史快照不一致")
    return history


def _records(snap):
    """从 B 实际提交的 MemoryRecord 取四项值，不用环境台账替代缺失的共享记忆。"""
    values = {}
    seen = set()
    for record in snap.get("records", []):
        key = record.get("key")
        if key not in FIELDS:
            continue
        if (key in seen or record.get("trust") not in ("pinned", "verified")
                or not natural(record.get("revision")) or record["revision"] > snap["revision"]):
            values[key] = None
        else:
            values[key] = record.get("value")
        seen.add(key)
    return values


def inspect_case(case, result):
    """返回标准 CaseMetrics 和不含答案的逐步诊断，供导出及回归测试共用。"""
    cid = case["task"]["case_id"]
    trace = result["trace"]
    require(trace["case_id"] == cid and trace["mode"] in MODES, "用例 ID 或模式不匹配")
    require(result["status"] in STATUSES, "结束状态无效")
    business, memory = checks(case)
    history = _snapshots(result)
    # 同一里程碑可有多次提交。只要任一次有错就保留错误，避免回滚消掉历史污染。
    versions = [[] for _ in range(STEPS)]
    for snap in history:
        step = snap["state"]["completed_steps"]
        if step:
            versions[step - 1].append(snap)
    details, reasons = [], []
    completed = bool(history and result["status"] == "completed"
                     and history[-1]["state"]["completed_steps"] == STEPS
                     and history[-1]["state"].get("done") is True)
    if not completed:
        reasons.append("未达到完整终态或运行未正常结束")
    for i, (rows, expected, mem) in enumerate(zip(versions, business, memory), 1):
        mid = milestone(cid, i)
        issues, fields, revisions = set(), set(), []
        path = [milestone(cid, j) for j in range(1, i + 1)]
        if not rows:
            issues.add("缺步")
            fields.update(FIELDS)
        for snap in rows:
            state = snap["state"]
            world = state["world"]
            answer = world.get("last_response")
            if not isinstance(answer, dict):
                answer = {}
            invalid, wrong = set(), set()
            if state.get("checkpoint_ids") != path or state.get("done") is not (i == STEPS):
                invalid.add("里程碑")
                wrong.update(FIELDS)
            if answer.get("decision") != expected["decision"]:
                invalid.add("decision")
            if not same_orders(answer.get("result"), expected["result"]):
                invalid.add("result")
            actual = _records(snap)
            for key in FIELDS:
                value = mem["expected"][key]
                if (not same_field(key, world.get(key), value)
                        or not same_field(key, actual.get(key), value)):
                    wrong.add(key)
            if wrong or invalid:
                revisions.append(snap["revision"])
            fields.update(wrong)
            issues.update(invalid)
        if issues:
            reasons.append(f"{mid} 业务异常 {','.join(sorted(issues))}")
        if fields:
            reasons.append(f"{mid} 记忆异常 {','.join(sorted(fields))}")
        details.append({"step": i, "task_ok": not issues, "memory_ok": not fields,
                        "missing": not rows, "wrong_fields": sorted(fields),
                        "business_errors": sorted(issues), "bad_revisions": revisions})
    return ({"case_id": cid, "success": completed and all(x["task_ok"] for x in details),
             "memory_passed": sum(x["memory_ok"] for x in details), "memory_total": STEPS,
             "failure_reasons": reasons}, details)


def evaluate_case(case, result):
    return inspect_case(case, result)[0]


def _usage(mode, results, config):
    """未知费用和 Token 分开传播；不从事件或已回滚版本中二次统计。"""
    seen, tiers = set(), {}
    counts = {"input_tokens": 0, "output_tokens": 0, "cost": Decimal(0)}
    missing = dict.fromkeys(counts, 0)
    large = 0
    for result in results:
        trace = result["trace"]
        require(isinstance(trace.get("model_calls"), list), "缺少模型调用日志")
        for call in trace["model_calls"]:
            call_id, tier, model = call["call_id"], call["tier"], call["model_id"]
            ctx = call["context"]
            require(all(ctx[k] == trace[k] for k in ("mode", "case_id", "run_id")),
                    "调用记录归属不符")
            require(isinstance(call_id, str) and call_id.strip() and call_id not in seen,
                    "调用 ID 为空或重复")
            seen.add(call_id)
            require(call["status"] in ("ok", "error") and tier in ("small", "large")
                    and isinstance(model, str) and model.strip(), "调用状态、档位或模型名错误")
            require(tiers.setdefault(model, tier) == tier, "同一模型跨档位")
            spec = config.get(tier + "_model", {})
            require(not spec.get("model_id") or spec["model_id"] == model, "模型 ID 不符合配置")
            require(mode == "Hybrid" or (mode == "All-Small") == (tier == "small"),
                    "固定模式出现跨档调用")
            large += int(tier == "large")
            usage = call["usage"]
            require(usage["currency"] == config["currency"], "币种不符")
            for key in counts:
                val = usage[key]
                if val is None:
                    missing[key] += 1
                elif key == "cost":
                    require(type(val) in (int, float) and isfinite(val) and val >= 0, "费用非法")
                    counts[key] += Decimal(str(val))
                else:
                    require(natural(val), "Token 须为非负整数或 null")
                    counts[key] += val
    n = len(seen)
    tokens_in = None if missing["input_tokens"] else counts["input_tokens"]
    tokens_out = None if missing["output_tokens"] else counts["output_tokens"]
    cost = None if missing["cost"] else float(counts["cost"])
    require(cost is None or isfinite(cost), "总费用超出范围")
    return {"total_input_tokens": tokens_in, "total_output_tokens": tokens_out,
            "total_tokens": None if None in (tokens_in, tokens_out) else tokens_in + tokens_out,
            "total_cost": cost, "currency": config["currency"], "model_calls": n,
            "large_calls": large, "large_call_ratio": large / n if n else None,
            "missing_input_usage_calls": missing["input_tokens"],
            "missing_output_usage_calls": missing["output_tokens"],
            "missing_cost_calls": missing["cost"]}


def aggregate_metrics(mode, results, cases, config):
    require(mode in MODES and isinstance(config.get("currency"), str)
            and config["currency"].strip(), "未知模式或币种")
    ids = [c["case_id"] for c in cases]
    require(len(ids) == len(set(ids)) and set(ids) <= set(IDS)
            and ids == [r["trace"]["case_id"] for r in results], "用例重复、缺失或错位")
    for c, result in zip(cases, results):
        require(result["trace"]["mode"] == mode and type(c["success"]) is bool
                and natural(c["memory_passed"]) and natural(c["memory_total"])
                and c["memory_passed"] <= c["memory_total"] == STEPS, "模式或分母不一致")
    n = len(cases)
    successes = sum(c["success"] for c in cases)
    passed = sum(c["memory_passed"] for c in cases)
    total = sum(c["memory_total"] for c in cases)
    return {"mode": mode, "cases": n, "successful_cases": successes,
            "task_success_rate": successes / n if n else None,
            "memory_passed": passed, "memory_total": total,
            "memory_consistency": passed / total if total else None,
            **_usage(mode, results, config)}
