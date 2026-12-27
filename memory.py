"""共享记忆与事务接口。
职责：可信度分级、冲突检测、上下文压缩、原子提交和历史回滚。
依赖：contracts.py；不依赖模型、Agent 或调度器。
位置：Agent 读取上下文之前，以及候选动作校验、提交、恢复阶段。"""

from __future__ import annotations

from copy import deepcopy
import json
from campus_a.common import FIELDS, check_ledger, initial, milestone, natural, same_field
from contracts import (
    Config, MemoryCheck, MemoryView, Proposal, PublicTask, Review, MemoryRecord,
    Session, Snapshot, TaskState, TransitionPreview, ValidationReport, CheckResult,
)

def _consistent(snap):
    try:
        state = snap["state"]
        world = state["world"]
        check_ledger(world)
        rows = snap["records"]
        by_key = {r["key"]: r for r in rows}
        if (not natural(snap["revision"]) or len(rows) != len(by_key)
                or set(by_key) != {"rules", *FIELDS}
                or by_key["rules"]["trust"] != "pinned"
                or by_key["rules"]["revision"] != 0):
            return False
        if not natural(state["completed_steps"]) or len(state["checkpoint_ids"]) != state["completed_steps"]:
            return False
        if state["completed_steps"] == 0 and world != initial():
            return False
        if len({r["record_id"] for r in rows}) != len(rows):
            return False
        for key in FIELDS:
            r = by_key[key]
            if (r["trust"] != "verified" or not natural(r["revision"])
                    or r["revision"] > snap["revision"] or not r["evidence_refs"]
                    or not same_field(key, r["value"], world[key])):
                return False
            if state["completed_steps"] and (r["source_role"] not in ("executor", "arbitrator")
                    or not r["source_call_id"] or r["evidence_refs"] != state["checkpoint_ids"][-1:]):
                return False
        return True
    except (KeyError, TypeError, ValueError, IndexError):
        return False


def pollution(snap: Snapshot) -> CheckResult | None:
    if _consistent(snap):
        return None
    rev = snap["revision"]
    # 仅提出前一版本。调度器还需查历史并比对独立事件快照。
    return {"passed": False, "violations": ["已提交记忆与业务快照不一致"],
            "conflicts": ["historical_pollution"],
            "evidence_refs": [f"snapshot:{rev}:ledger_mismatch"],
            "rollback_target": rev - 1 if rev > 0 else None}


def recovery_ok(session, target, refs):
    current = session["current"]
    issue = pollution(current)
    history = session["history"]
    if (issue is None or not natural(target) or target != issue["rollback_target"]
            or refs != issue["evidence_refs"] or len(history) < 2
            or history[-1]["revision"] != current["revision"]):
        return False
    old = history[-2]
    return (old["revision"] == target and _consistent(old)
            and old["state"]["completed_steps"] <= current["state"]["completed_steps"])


def initialize_session(task: PublicTask, state: TaskState) -> Session:
    """为每个用例创建独立共享记忆及初始原子快照。

    参数:
        task (PublicTask): 公开初始约束与可信初始证据。
        state (TaskState): 本用例初始环境状态。
    返回值:
        Session: revision=0 的 current 和仅含初始快照的 history；原始约束可生成 pinned 记录。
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
    raise NotImplementedError("待实现：initialize_session")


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
        2. 预留确定性的筛选/压缩、摘要与 token 估算接口；不得暗中调用模型。
        3. 检查估计预算及摘要可追溯性；如果不可删关键内容超预算则明确失败。
    前置条件:
        快照完整，预算有效；压缩算法及 token 估算器待实现。
    后置条件:
        不删除原记录，不让摘要成为新的权威事实；遗漏原文可追溯；视图 base_revision 与快照一致。
    异常与处理:
        ValueError: 关键约束无法放入预算、版本或记录损坏；调度器记录并安全终止，禁止截断硬规则。
    状态副作用:
        不修改快照、history 或其他系统状态。
    上游调用:
        scheduler.run_step
    下游依赖:
        contracts.MemoryView；未来确定性检索、压缩与 token 估算器
    """
    raise NotImplementedError("待实现：compress_memory")


def check_memory(task: PublicTask, snapshot: Snapshot, proposal: Proposal, preview: TransitionPreview, review: Review) -> MemoryCheck:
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
        contracts.MemoryCheck、MemoryRecord、CheckResult；未来可信度/冲突检查算法
    """
    """
    为了配合 `scheduler.py` 中的 `validate_step()` 和 `decide_route()`，
    需要在 `check_memory()` 中统一历史记忆污染的返回格式，区分以下三种情况：
    1. **本轮候选记忆污染**：如果只是 `proposal.memory_updates` 存在错误，
    而当前已提交的 `snapshot` 没有受到污染，则设置 `check["passed"] = False`，
    在 `violations` 和 `conflicts` 中记录具体错误原因，`rollback_target` 保持为 `None`。
    调度器会进行仲裁、重试或终止，不需要回滚。

    2. **历史记忆污染且可以安全恢复**：如果发现当前已提交的 `snapshot` 存在可证实的污染，
    则必须在 `check["conflicts"]` 中添加一个独立的固定字符串 `"historical_pollution"`，设置 `passed = False`，在 `violations` 中记录具体污染原因，在 `evidence_refs` 中提供可核验的证据 ID，并将 `rollback_target` 设置为有充分依据证明安全的历史版本号。

    3. **历史记忆污染但无法安全恢复**：同样添加 `"historical_pollution"` 标识并设置 
    `passed = False`，但将 `rollback_target` 设置为 `None`，调度器会直接终止任务，避免污染进一步传播。

    注意，`"historical_pollution"` 必须是 `conflicts` 列表中的独立元素，不能与其他错误
    描述拼接，因为调度器使用精确成员匹配。

    以上约定不需要修改 `contracts.py` 或现有函数签名。
    """
    raise NotImplementedError("待实现：check_memory")


def commit_step(task: PublicTask, session: Session, proposal: Proposal, report: ValidationReport, config: Config) -> Session:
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
    raise NotImplementedError("待实现：commit_step")


def rollback(session: Session, target_revision: int, reason: str) -> Session:
    """在证据证明已有历史污染时恢复状态与记忆的共同快照。

    参数:
        session (Session): 当前状态与不可变历史快照。
        target_revision (int): 历史中存在且早于当前的、已核实可信版本。
        reason (str): 非空、包含证据关联的恢复原因。
    返回值:
        Session: 从目标恢复内容但使用新单调递增 revision 的 current；保留所有原历史及本次恢复。
    逻辑步骤:
        1. 核对目标版本和原因，定位最近已证实安全的历史快照。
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
        contracts.Session、Snapshot；未来版本定位
    """
    raise NotImplementedError("待实现：rollback")
