"""离线校验主流程的轨迹。只读历史与事件，绝不修补或重排原始证据。"""

from hashlib import sha256

from .common import FIELDS, IDS, MODES, STATUSES, STEPS, initial, milestone, natural, require, same_field


def trace_digest(path):
    """检测保存后文件损坏或误改，不替代来源认证。"""
    digest = sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def same_json(left, right):
    """与 JSON 类型一起比较，避免 True、1、1.0 被视为同一个值。"""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(same_json(v, right[k]) for k, v in left.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(same_json(x, y) for x, y in zip(left, right))
    return left == right


def snapshots(result):
    """支持单例纯历史评分。正式导出另需 validate_trace 核实完整事件及调用。"""
    events = result["trace"]["events"]
    require(isinstance(events, list), "事件必须为列表")
    states = [e for e in events if e["event"] in ("init", "commit", "rollback")]
    session = result["session"]
    if session is None:
        require(not states and result["status"] == "environment_error", "缺失会话或错误地记录了快照")
        return []
    history = session["history"]
    require(isinstance(history, list) and history and same_json(session["current"], history[-1]),
            "历史为空或当前快照与历史末尾不一致")
    if events:
        require(len(states) == len(history), "状态事件与历史快照未一一对应")
    previous = 0
    for rev, snap in enumerate(history):
        state, records = snap["state"], snap["records"]
        step = state["completed_steps"]
        require(natural(snap["revision"]) and snap["revision"] == rev
                and natural(step) and step <= STEPS and isinstance(state["world"], dict)
                and isinstance(records, list) and all(isinstance(r, dict) for r in records),
                f"版本 {rev}、业务步或快照结构有误")
        if rev == 0:
            require(step == 0, "初始快照须为第 0 步")
            kind = "init"
        elif step == previous + 1:
            kind = "commit"
        else:
            # B 恢复到当前版本的直接前一版，并用新 revision 追加恢复结果。
            require(rev >= 2 and step <= previous and
                    same_json(snap, dict(history[rev - 2], revision=rev)),
                    f"版本 {rev} 跳步、逆序或恢复内容不符")
            kind = "rollback"
        if events:
            e = states[rev]
            require(e["event"] == kind and same_json(e["revision"], rev)
                    and same_json(e["snapshot"], snap), f"版本 {rev} 日志与历史不一致")
        previous = step
    return history


# 每个实际请求只有一个输出事件。仲裁后重复展示的提案不产生第二次请求。
_ROLES = {"plan": "planner", "proposal": "executor", "review": "reviewer",
          "arbitration": "arbitrator"}
_PURPOSE = {"planner": "plan", "executor": "execute", "reviewer": "review",
            "arbitrator": "arbitrate"}


def _check_call(call, trace, event):
    kind, d = event["event"], event["details"]
    role = d["stage"] if kind == "error" else _ROLES[kind]
    ctx = call["context"]
    require(role in _PURPOSE and (call["role"], call["purpose"]) == (role, _PURPOSE[role])
            and isinstance(d["call_id"], str) and d["call_id"] and call["call_id"] == d["call_id"]
            and call["status"] in ("ok", "error") and (kind == "error" or call["status"] == "ok"),
            "调用 ID、角色或状态与事件不符")
    require(all(ctx[k] == trace[k] for k in ("run_id", "case_id", "mode"))
            and same_json(ctx["base_revision"], event["revision"])
            and all(same_json(ctx[k], event[k]) for k in ("step", "attempt")), "调用上下文错位")
    mode = trace["mode"]
    expected = "large" if role == "arbitrator" or mode == "All-Large" else "small"
    require(call["tier"] == expected and (role != "arbitrator" or mode == "Hybrid"),
            "模型档位与模式或角色不符")


def _check_write(snap, decision, proposal, ref):
    """核对写入来源。业务值对错仍由独立评分器按标注决定。"""
    require(decision["passed"] is True and decision["review"]["passed"] is True
            and decision["transition"]["check"]["passed"] is True
            and decision["memory"]["check"]["passed"] is True
            and same_json(snap["state"], decision["transition"]["candidate_state"]),
            "提交缺少通过的校验或预演与写入不符")
    facts = [r for r in snap["records"] if r["key"] in FIELDS]
    updates = proposal["memory_updates"]
    world = snap["state"]["world"]
    require(same_json(proposal["action"], world["last_response"])
            and len(updates) == len(FIELDS) and {u["key"] for u in updates} == set(FIELDS)
            and all(u["evidence_refs"] == [ref] and same_field(u["key"], u["value"], world[u["key"]])
                    for u in updates), "已提交提案内容与快照不一致")
    require(same_json(facts, decision["memory"]["prepared_records"])
            and len(facts) == len(FIELDS) and {r["key"] for r in facts} == set(FIELDS)
            and all(r["source_call_id"] == proposal["call_id"]
                    and r["source_role"] == proposal["source_role"]
                    and r["evidence_refs"] == [ref]
                    and same_json(r["revision"], snap["revision"]) for r in facts),
            "提交记忆与待写记录、调用 ID 或事件证据不符")


def _validate(result, source_id, task):
    trace, status = result["trace"], result["status"]
    cid, mode = trace["case_id"], trace["mode"]
    require(cid in IDS and mode in MODES and status in STATUSES and status != "running"
            and isinstance(source_id, str) and source_id.strip()
            and trace["run_id"] == f"{source_id}:{mode}:{cid}", "原始实验、模式、用例或终态不符")
    history = snapshots(result)
    events, calls = trace["events"], trace["model_calls"]
    require(isinstance(calls, list) and len(events) >= 2 and events[-1]["event"] == "finish"
            and events[-1]["details"]["status"] == status, "缺少调用列表或结束事件与终态不符")
    require(all(same_json(e["sequence"], i) and natural(e["step"]) and natural(e["attempt"])
                and type(e["revision"]) is int and isinstance(e["details"], dict)
                for i, e in enumerate(events, 1)), "事件序号、步号、版本或详情无效")
    if not history:
        require(not calls and len(events) == 2 and events[0]["event"] == "error"
                and events[0]["details"]["stage"] == "initialize"
                and all((e["step"], e["attempt"], e["revision"], e["snapshot"]) ==
                        (0, 0, -1, None) for e in events), "初始化失败轨迹有误")
        return
    require(events[0]["event"] == "init" and events[0]["step"] == events[0]["attempt"] == 0,
            "缺少起始事件")
    require((status == "completed") == (history[-1]["state"]["completed_steps"] == STEPS),
            "完成状态与业务步数不符")
    require(same_json(history[0]["state"]["world"], initial()), "初始台账不符")
    for snap in history:
        state = snap["state"]
        step = state["completed_steps"]
        require(state["done"] is (step == STEPS) and state["checkpoint_ids"] ==
                [milestone(cid, i) for i in range(1, step + 1)], "业务步号、终态或里程碑不符")
        rules = [r for r in snap["records"] if r["key"] == "rules"]
        require(len(rules) == 1 and rules[0]["trust"] == "pinned"
                and same_json(rules[0]["revision"], 0)
                and rules[0]["evidence_refs"] == [milestone(cid, 0)]
                and rules[0]["value"]["case_id"] == cid, "缺少本例固定规则")
        require(len(snap["records"]) == len(FIELDS) + 1
                and {r["key"] for r in snap["records"]} == {"rules", *FIELDS}, "记忆记录缺失或重复")
        if step == 0:
            require(all(r["trust"] == "verified" and r["source_role"] == "task"
                        and r["source_call_id"] is None and same_json(r["revision"], 0)
                        and r["evidence_refs"] == [milestone(cid, 0)]
                        and same_json(r["value"], initial()[r["key"]])
                        for r in snap["records"] if r["key"] in FIELDS), "初始记忆来源或内容有误")
        if task is not None:
            require(same_json(rules[0]["value"], {k: task[k] for k in
                    ("case_id", "instruction", "constraints", "required_steps")}), "固定规则与数据集不符")
    # 外层轮号每提交或回滚后前进一轮，业务步号则由对应快照决定。
    rev, attempt, cursor = 0, 1, 0
    seen = set()
    start = ("memory_view", "memory_check")
    expected = start
    proposal = review = report = arbitration = None
    for e in events[1:-1]:
        kind, d = e["event"], e["details"]
        require((e["step"], e["attempt"]) == (rev + 1, attempt), "外层轮次或尝试号错位")
        change = kind in ("commit", "rollback")
        require(e["revision"] == rev + int(change) and (change or e["snapshot"] is None)
                and same_json(d.get("base_revision", rev), rev), "事件版本或快照位置不符")
        require(kind in expected or (kind == "error" and expected), f"事件 {e['sequence']} 顺序异常：{kind}")
        if kind in _ROLES or (kind == "error" and "call_id" in d):
            require(cursor < len(calls) and d["call_id"] not in seen, "调用缺失或重复")
            _check_call(calls[cursor], trace, e)
            seen.add(d["call_id"])
            cursor += 1
        ref = milestone(cid, history[rev]["state"]["completed_steps"] + 1)
        if kind in ("plan", "proposal", "arbitrated_proposal", "review"):
            require(d["evidence_refs"] == [ref] and same_json(d["base_revision"], rev),
                    "提案、计划或审核串用其他业务步的证据")
        if kind == "memory_view":
            require(same_json(d["base_revision"], rev)
                    and isinstance(d["summary_source_ids"], list)
                    and d["summary_source_ids"] == d["omitted_record_ids"]
                    and bool(d["summary"]) == bool(d["summary_source_ids"])
                    and natural(d["estimated_tokens"]) and natural(d["budget"])
                    and d["estimated_tokens"] <= d["budget"], "记忆视图、来源或预算不符")
            expected = ("plan",)
        elif kind == "plan":
            expected = ("proposal",)
        elif kind in ("proposal", "arbitrated_proposal"):
            if kind == "arbitrated_proposal":
                require(d["source_role"] == "arbitrator" and d["call_id"] == arbitration["call_id"]
                        and same_json(d, arbitration["proposal"]), "仲裁提案不符")
            else:
                require(d["source_role"] == "executor", "首提案来源有误")
            proposal, expected = d, ("review",)
        elif kind == "review":
            require(d["proposal_call_id"] == proposal["call_id"], "审核指向错误提案")
            review, expected = d, ("validation",)
        elif kind == "validation":
            require(d["proposal_call_id"] == proposal["call_id"] and same_json(d["review"], review),
                    "校验报告与提案或盲审不一致")
            report, expected = d, ("route",)
        elif kind == "memory_check":
            expected = ("route", "stop")
        elif kind == "route":
            action = d["action"]
            require(action in ("commit", "arbitrate", "rollback", "retry", "stop"), "无效路由")
            if action == "rollback":
                require(same_json(d["rollback_target"], rev - 1), "恢复路由目标不符")
            else:
                require(proposal and d["proposal_call_id"] == proposal["call_id"]
                        and d["arbitration_used"] is (arbitration is not None)
                        and not (action == "arbitrate" and arbitration is not None), "路由未关联正确提案")
            expected = ("arbitration" if action == "arbitrate" else action,)
        elif kind == "arbitration":
            require(d["decision"] in ("accept", "revise", "reject")
                    and (d["decision"] == "reject") == (d["proposal"] is None), "仲裁决定或提案有误")
            arbitration = d
            expected = ("retry", "stop") if d["decision"] == "reject" else ("arbitrated_proposal",)
        elif kind == "error":
            expected = ("retry", "stop")
        elif kind == "stop":
            expected = ()
        elif kind == "retry" or change:
            if change:
                require(same_json(d["previous_revision"], rev) and same_json(d["new_revision"], rev + 1),
                        "状态事件版本不符")
                if kind == "commit":
                    require(d["proposal_call_id"] == proposal["call_id"], "提交指向错误提案")
                    _check_write(history[rev + 1], report, proposal, ref)
                else:
                    require(rev > 0 and same_json(d["target_revision"], rev - 1)
                            and same_json(history[rev + 1], dict(history[rev - 1], revision=rev + 1)),
                            "回滚目标或恢复内容不符")
                rev, attempt = rev + 1, 1
            else:
                attempt += 1
            proposal = review = report = arbitration = None
            expected = start
    end = events[-1]
    require(end["snapshot"] is None and end["attempt"] == 0 and end["step"] == events[-2]["step"]
            and end["revision"] == rev == len(history) - 1 and cursor == len(calls),
            "终态、历史或实际请求未对齐")
    endings = {"completed": ("commit",), "step_limit": ("commit", "rollback")}
    require(events[-2]["event"] in endings.get(status, ("stop", "error")), "流程在不完整的步骤中结束")


def validate_trace(result, source_id, *, task=None):
    """正式导出及复评入口。异常只报告位置，不回显模型原文。"""
    trace = result.get("trace") if isinstance(result, dict) else None
    label = f"{trace.get('mode')} {trace.get('case_id')}" if isinstance(trace, dict) else "未知用例"
    try:
        _validate(result, source_id, task)
    except (KeyError, TypeError, AttributeError, IndexError, ValueError) as exc:
        message = str(exc) if isinstance(exc, ValueError) else "轨迹字段缺失或类型不符"
        raise ValueError(f"{label}：{message}") from exc
