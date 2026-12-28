"""CampusBench100 共享记忆。只使用公开任务、已确认快照和 A 的预演结果。"""

from __future__ import annotations

import json
from copy import deepcopy

from campus_a.common import (
    FIELDS,
    IDS,
    STEPS,
    TEAMS,
    check_ledger,
    initial,
    milestone,
    natural,
    require,
    same_field,
    same_orders,
)
from contracts import (
    CheckResult,
    Config,
    MemoryCheck,
    MemoryRecord,
    MemoryView,
    Proposal,
    PublicTask,
    Review,
    Session,
    Snapshot,
    TaskState,
    TransitionPreview,
    ValidationReport,
)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _record(cid, revision, key, value, ref, role="task", call_id=None) -> MemoryRecord:
    return {
        "record_id": f"{cid}:{revision}:{key}", "key": key, "value": deepcopy(value),
        "trust": "pinned" if key == "rules" else "verified", "revision": revision,
        "source_role": role, "source_call_id": call_id, "evidence_refs": [ref],
    }


def _rules(task):
    cid = task["case_id"]
    value = {k: task[k] for k in ("case_id", "instruction", "constraints", "required_steps")}
    return _record(cid, 0, "rules", value, milestone(cid, 0))


def _validate_snapshot(snap, task=None):
    """按用例和业务步号重建证据链。回滚后的快照版本可以晚于记录版本。"""
    rev, state, records = snap["revision"], snap["state"], snap["records"]
    step, world = state["completed_steps"], state["world"]
    require(set(state) == {"world", "completed_steps", "done", "checkpoint_ids"}
            and set(world) == (set(FIELDS) | ({"last_response"} if step else set())),
            "状态缺字段或包含未授权字段")
    require(natural(rev) and natural(step) and step <= min(rev, STEPS)
            and state["done"] is (step == STEPS), "快照版本或步号错误")
    require(isinstance(records, list) and len(records) == len(FIELDS) + 1, "记录数量错误")
    rows = {r["key"]: r for r in records}
    require(set(rows) == {"rules", *FIELDS}, "重复或缺失的记忆键")
    rules = rows["rules"]
    public = rules["value"]
    cid = public["case_id"]
    require(cid in IDS and _text(public["instruction"]) and isinstance(public["constraints"], list)
            and natural(public["required_steps"]) and public["required_steps"] == STEPS
            and natural(rules["revision"])
            and rules == _rules(task if task is not None else public), "固定规则或用例不一致")
    require(state["checkpoint_ids"] == [milestone(cid, i) for i in range(1, step + 1)],
            "里程碑与用例、步号不符")
    check_ledger(world)
    if step == 0:
        require(world == initial(), "初始台账错误")
    else:
        answer = world["last_response"]
        require(set(answer) == {"decision", "result"}
                and answer["decision"] in ("accept", "reject", "ignore", "report")
                and (answer["decision"] not in ("reject", "ignore") or answer["result"] == {}),
                "业务响应格式不合法")
        # 退订、设备停机等操作可以返回刚被关闭的订单，按操作前允许的资格检查格式。
        check_ledger({**initial(), "qualified": sorted(TEAMS), "active": answer["result"]})
    origin = rows["active"]
    written, role, call_id = origin["revision"], origin["source_role"], origin["source_call_id"]
    if step:
        require(natural(written) and step <= written <= rev and _text(call_id)
                and role in ("executor", "arbitrator"), "缺少可信的写入来源")
    else:
        require(written == 0 and role == "task" and call_id is None, "初始记录来源错误")
    for key in FIELDS:
        row = rows[key]
        expected = _record(cid, written, key, row["value"], milestone(cid, step), role, call_id)
        require(natural(row["revision"]) and row == expected
                and same_field(key, row["value"], world[key]), f"{key} 的来源或内容不一致")
    return rows


def _validated_rows(snap, task=None):
    try:
        return _validate_snapshot(snap, task)
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError("快照结构损坏") from exc


def _consistent(snap):
    try:
        _validated_rows(snap)
        return True
    except ValueError:
        return False


def pollution(snap: Snapshot) -> CheckResult | None:
    if _consistent(snap):
        return None
    rev = snap["revision"]
    require(natural(rev), "版本损坏，无法定位污染")
    return {"passed": False, "violations": ["已提交记忆与业务快照不一致"],
            "conflicts": ["historical_pollution"],
            "evidence_refs": [f"snapshot:{rev}:ledger_mismatch"],
            "rollback_target": rev - 1 if rev else None}


def recovery_ok(session, target, refs):
    """仅允许回到经核验的直接前一版。调度器另以独立事件日志核对该快照。"""
    current, history = session["current"], session["history"]
    issue = pollution(current)
    if (issue is None or not natural(target) or target != issue["rollback_target"]
            or refs != issue["evidence_refs"] or len(history) < 2
            or history[-1]["revision"] != current["revision"]):
        return False
    old = history[-2]
    try:
        pinned = [r for r in current["records"] if r["key"] == "rules"]
        return (old["revision"] == target and _consistent(old)
                and pinned == [r for r in old["records"] if r["key"] == "rules"]
                and old["state"]["completed_steps"] <= current["state"]["completed_steps"])
    except (KeyError, TypeError):
        return False


def _append(history, revision, state, records):
    # current、历史、调用方的候选值均相互隔离。失败时不触碰旧会话。
    snap = {"revision": revision, "state": deepcopy(state), "records": deepcopy(records)}
    _validated_rows(snap)
    return {"current": snap, "history": deepcopy([*history, snap])}


def initialize_session(task: PublicTask, state: TaskState) -> Session:
    """为每个用例创建独立共享记忆及初始原子快照。

    参数:
        task (PublicTask): 公开初始约束与可信初始证据。
        state (TaskState): 本用例初始环境状态。
    返回值:
        Session: revision=0 的 current 和仅含初始快照的 history；初始规则固定为 pinned，四项台账为 verified。
    逻辑步骤:
        1. 从公开任务提取不可覆盖的约束及已确认初始事实。
        2. 建立带来源与证据引用的 pinned/verified 记录。
        3. 深拷贝 state、创建 revision=0 的快照及独立历史。
    前置条件:
        state 来自 initialize_state；无 oracle；所有初始可信记录来源可追溯。
    后置条件:
        初始状态与记忆同版本；不同用例/模式之间不共享可变对象。
    异常与处理:
        ValueError: 初始记录冲突、证据不足或约束无效；由 main.run_case 留痕并标记失败。
    状态副作用:
        仅创建新 Session，不修改输入、不访问其他任务。
    上游调用:
        main.run_case
    下游依赖:
        contracts.Session、Snapshot、MemoryRecord
    """
    cid = task["case_id"]
    require(state["world"] == task["initial_state"] == initial(), "初始台账与任务不符")
    facts = [_record(cid, 0, key, state["world"][key], milestone(cid, 0)) for key in FIELDS]
    return _append([], 0, state, [_rules(task), *facts])


def _estimate(view):
    """估算 Agent 实际可见的 JSON。按非 ASCII 字符各一、ASCII 每三字符一个估算。"""
    visible = {k: v for k, v in view.items() if k not in ("summary_source_ids", "omitted_record_ids")}
    data = json.dumps(visible, ensure_ascii=False, allow_nan=False)
    ascii_count = sum(ch.isascii() for ch in data)
    return len(data) - ascii_count + (ascii_count + 2) // 3


def compress_memory(task: PublicTask, snapshot: Snapshot, config: Config) -> MemoryView:
    """构造保留关键约束与相关事实的预算内上下文。

    参数:
        task (PublicTask): 当前任务及公开约束。
        snapshot (Snapshot): 已确认状态/记忆，按只读传入。
        config (Config): memory_context_budget 为正整数。
    返回值:
        MemoryView: 同版本 pinned_records、relevant_records、summary、摘要来源 ID、遗漏 ID、估计 token 数。
    逻辑步骤:
        1. 保护全部 pinned 约束、有效关键事实和来源索引；只读取已提交记录。
        2. 预算紧张时依次合并已关闭订单、资格、设备、预约的元数据，摘要完整保留各字段值。
        3. 检查估计预算及摘要可追溯性；如果不可删关键内容超预算则明确失败。
    前置条件:
        快照完整，预算有效。只估算模型可见的记忆 JSON，实际用量由网关记录。
    后置条件:
        不删除原记录，不让摘要成为新的权威事实；遗漏原文可追溯；视图 base_revision 与快照一致。
    异常与处理:
        ValueError: 关键约束无法放入预算、版本或记录损坏；调度器记录并安全终止，禁止截断硬规则。
    状态副作用:
        不修改快照、history 或其他系统状态。
    上游调用:
        scheduler.run_step
    下游依赖:
        contracts.MemoryView、_estimate
    """
    budget = config["memory_context_budget"]
    require(natural(budget) and budget > 0, "记忆预算须为正整数")
    rows = _validated_rows(snapshot, task)
    priority = FIELDS
    for keep in range(len(priority), -1, -1):
        compact = priority[keep:]
        summary = {k: rows[k]["value"] for k in compact}
        ids = [rows[k]["record_id"] for k in compact]
        view: MemoryView = {
            "base_revision": snapshot["revision"], "pinned_records": [rows["rules"]],
            "relevant_records": [rows[k] for k in priority[:keep]],
            "summary": json.dumps(summary, ensure_ascii=False, separators=(",", ":")) if ids else "",
            "summary_source_ids": ids, "omitted_record_ids": ids.copy(), "estimated_tokens": 0,
        }
        # 估算字段自身也会占用上下文，更新至位数稳定。
        while (size := _estimate(view)) != view["estimated_tokens"]:
            view["estimated_tokens"] = size
        if size <= budget:
            return deepcopy(view)
    raise ValueError("记忆预算不足以保留固定规则和四项业务事实")


def _passed(check):
    return (check["passed"] is True and check["violations"] == [] and check["conflicts"] == []
            and check["rollback_target"] is None)


def _candidate_issues(snapshot, proposal, preview, review, ref):
    """审核、动作与记忆必须指向同一次预演。仅返回冲突类别，不向仲裁泄漏预演答案。"""
    rev = snapshot["revision"]
    if any(not natural(x["base_revision"]) or x["base_revision"] != rev
           for x in (proposal, preview, review)):
        return ["提案、预演或审核版本过期"]
    if (proposal["source_role"] not in ("executor", "arbitrator") or not _text(proposal["call_id"])
            or not _text(review["call_id"]) or review["call_id"] == proposal["call_id"]
            or review["proposal_call_id"] != proposal["call_id"]):
        return ["提案与独立审核的调用标识不匹配"]
    if any(x["evidence_refs"] != [ref] for x in (proposal, preview["check"], review)):
        return ["提案、环境与审核必须引用当前事件"]
    candidate = preview["candidate_state"]
    if not _passed(preview["check"]) or candidate is None:
        return ["环境预演未通过"]
    if review["passed"] is not True or review["issues"] != []:
        return ["独立审核未通过"]
    state, world = snapshot["state"], candidate["world"]
    step = state["completed_steps"] + 1
    if (state["done"] or not natural(candidate["completed_steps"]) or candidate["completed_steps"] != step
            or candidate["done"] is not (step == STEPS)
            or candidate["checkpoint_ids"] != [*state["checkpoint_ids"], ref]):
        return ["预演未按当前里程碑推进一步"]
    check_ledger(world)
    action, answer = proposal["action"], world["last_response"]
    if (action["decision"] != answer["decision"]
            or not same_orders(action["result"], answer["result"])):
        return ["业务动作与预演响应不符"]
    previous = state["world"]
    if (action["decision"] in ("reject", "ignore", "report")
            and any(not same_field(k, world[k], previous[k]) for k in FIELDS)):
        return ["拒绝、忽略或查询不能改写台账"]
    if not set(previous["closed"]).issubset(world["closed"]):
        return ["已关闭的单号不能重新启用"]
    updates = proposal["memory_updates"]
    if (not isinstance(updates, list) or len(updates) != len(FIELDS)
            or any(not isinstance(u, dict) or set(u) != {"key", "value", "evidence_refs"}
                   for u in updates)
            or {u["key"] for u in updates} != set(FIELDS)):
        return ["候选须且仅须包含四个不同的业务键，禁止改写固定规则或指定信任等级"]
    issues = []
    for update in updates:
        key = update["key"]
        if update["evidence_refs"] != [ref]:
            issues.append(f"{key} 证据与当前事件不符")
        if not same_field(key, update["value"], world[key]):
            issues.append(f"{key} 与预演状态不符")
    return issues


def check_memory(task: PublicTask, snapshot: Snapshot, proposal: Proposal,
                 preview: TransitionPreview, review: Review) -> MemoryCheck:
    """检查候选记忆可信度、证据及与已确认事实的冲突。

    参数:
        task (PublicTask): 不可覆盖的公开约束。
        snapshot (Snapshot): 已提交记忆与状态。
        proposal (Proposal): 当前候选记忆与动作。
        preview (TransitionPreview): 同版本环境预演与可验证证据。
        review (Review): 同版本的独立审核结果。
    返回值:
        MemoryCheck: base_revision、CheckResult 及 prepared_records；失败时 prepared_records 为空。
    逻辑步骤:
        1. 核对版本、记忆键/语义、证据来源及与环境预演的一致性。
        2. 按任务初始权威约束与真实证据确定 pinned/verified 信任等级；未证实候选只保留在事件日志中，不升级、不写权威记忆。
        3. 检查候选间及候选与现有记忆的矛盾；区分合法状态更新与错误覆盖。
        4. 对可证实的历史污染提出证据化 rollback_target；普通候选冲突只拒绝当前提案。
        5. 生成可提交的 verified 记录（新 revision、唯一 ID、来源角色与 call_id）；不可修改 pinned 约束。
    前置条件:
        proposal、preview、review、snapshot 同版本；候选源可追踪。
    后置条件:
        未发生任何实际记忆写入；不以大模型、模型自信度或多数票作为可信证据。
    异常与处理:
        候选证据不足或冲突返回 check.passed=False；数据结构损坏抛 ValueError，由调度器记录并禁止提交。
    状态副作用:
        无状态修改；仅准备或拒绝候选记录。
    上游调用:
        scheduler.validate_step
    下游依赖:
        contracts.MemoryCheck、MemoryRecord、CheckResult、campus_a.common
    """
    rev = snapshot["revision"]
    issue = pollution(snapshot)
    if issue is not None:
        return {"base_revision": rev, "check": issue, "prepared_records": []}
    if _rules(task) not in snapshot["records"]:
        return {"base_revision": rev, "prepared_records": [],
                "check": {"passed": False, "violations": ["已提交规则与公开任务不一致"],
                          "conflicts": ["historical_pollution"], "rollback_target": None,
                          "evidence_refs": [f"snapshot:{rev}:rules_mismatch"]}}
    cid = task["case_id"]
    ref = milestone(cid, snapshot["state"]["completed_steps"] + 1)
    try:
        issues = _candidate_issues(snapshot, proposal, preview, review, ref)
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError("候选或校验材料结构损坏") from exc
    prepared = []
    if not issues:
        # 以预演的标准顺序存储已经逐项比对通过的值，拒绝、忽略、查询也更新证据。
        world = preview["candidate_state"]["world"]
        prepared = [_record(cid, rev + 1, k, world[k], ref, proposal["source_role"],
                            proposal["call_id"]) for k in FIELDS]
    return {"base_revision": rev, "prepared_records": prepared,
            "check": {"passed": not issues, "violations": issues,
                      "conflicts": ["candidate_conflict"] if issues else [],
                      "evidence_refs": [ref], "rollback_target": None}}


def commit_step(task: PublicTask, session: Session, proposal: Proposal,
                report: ValidationReport, config: Config) -> Session:
    """将已授权动作状态与记忆增量以原子方式共同提交。

    参数:
        task (PublicTask): 约束及语义检查规则。
        session (Session): 当前及历史快照，只读。
        proposal (Proposal): 获准提交的候选，必须对应报告 call_id。
        report (ValidationReport): 同一提案的完整通过报告。
        config (Config): 阈值等统一策略。
    返回值:
        Session: 新 current 及追加历史；旧会话保持不变。
    逻辑步骤:
        1. 复核 proposal_call_id、base_revision、子检查、独立审核、无未解冲突、确定性及阈值，无回滚请求。
        2. 复核 preview.candidate_state 与 prepared_records 的一致性，不覆盖 pinned 约束。
        3. 基于新 revision 创建状态和记忆深拷贝快照，原子返回新 Session，追加历史。
    前置条件:
        scheduler 已选择 commit；所有检查实际通过；0<=uncertainty<=threshold 且非 None；preview.candidate_state 存在。
    后置条件:
        revision 严格递增，业务状态与共享记忆同步更新；失败前不能暴露部分写入。原 Session 保持完整。
    异常与处理:
        ValueError: 版本冲突、报告不合法或硬规则失败；调度器记录且不提交。RuntimeError: 内部提交失败，保留旧 session。
    状态副作用:
        函数式状态变更：创建新的 Session 且由调用方显式替换；不改输入，不删除历史。
    上游调用:
        scheduler.run_step
    下游依赖:
        contracts.Session、ValidationReport；未来事务/版本核对
    """
    snap, history = session["current"], session["history"]
    rev = snap["revision"]
    require(history and snap == history[-1], "当前快照与历史末尾不一致")
    try:
        transition, memory, review = report["transition"], report["memory"], report["review"]
        require(natural(report["base_revision"]) and report["base_revision"] == rev
                and report["proposal_call_id"] == proposal["call_id"]
                and report["passed"] is True and report["conflicts"] == []
                and report["rollback_target"] is None, "调度报告未授权当前提案")
        risk, limit = report["uncertainty"], config["uncertainty_threshold"]
        require(type(limit) in (int, float) and type(risk) in (int, float) and 0 <= risk <= limit <= 1
                and all(type(x) in (int, float) and 0 <= x <= risk
                        for x in (proposal["uncertainty"], review["uncertainty"])),
                "不确定性缺失、超限或被低估")
        fresh = check_memory(task, snap, proposal, transition, review)
        require(_passed(fresh["check"]) and memory == fresh and natural(memory["base_revision"]),
                "记忆未通过复核或待写入记录被修改")
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError("提交材料结构损坏") from exc
    return _append(history, rev + 1, transition["candidate_state"],
                   [_rules(task), *fresh["prepared_records"]])


def rollback(session: Session, target_revision: int, reason: str) -> Session:
    """在证据证明已有历史污染时恢复状态与记忆的共同快照。

    参数:
        session (Session): 当前状态与不可变历史快照。
        target_revision (int): 历史中存在且早于当前的、已核实可信版本。
        reason (str): 非空、包含证据关联的恢复原因。
    返回值:
        Session: 从目标恢复内容但使用新单调递增 revision 的 current；保留所有原历史及本次恢复。
    逻辑步骤:
        1. 核对污染证据、原因、固定规则，只允许恢复经调度器和日志核实的直接前一版。
        2. 深拷贝目标的状态与记忆，重新建立原子快照，不能只回滚一方。
        3. 追加新 revision；由 scheduler 添记录原版本、目标、新版本、原因与被撤销的步骤。
    前置条件:
        必须有可核验历史污染证据与安全目标版本；不能用回滚跳过当前候选校验。
    后置条件:
        任务有效步骤与语义里程碑按目标恢复，外层轮号、尝试预算、模型调用和原始轨迹不回退。
    异常与处理:
        ValueError: 目标不存在、非旧版本、证据或原因不足；调度器保留原状态并终止或进入有限恢复策略。
    状态副作用:
        函数式状态变更；仅输出新 Session；不清空日志或修改历史元素。
    上游调用:
        scheduler.run_step
    下游依赖:
        contracts.Session、Snapshot、recovery_ok
    """
    issue = pollution(session["current"])
    require(issue is not None and _text(reason)
            and all(ref in reason for ref in issue["evidence_refs"])
            and recovery_ok(session, target_revision, issue["evidence_refs"]),
            "缺少可信的污染证据或安全恢复点")
    target = session["history"][-2]
    return _append(session["history"], session["current"]["revision"] + 1,
                   target["state"], target["records"])
