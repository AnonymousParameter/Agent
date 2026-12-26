"""三类协作 Agent 与可选大模型仲裁。
职责：规划、执行提案、独立审核、仲裁建议；仅生成候选，不持有可写记忆。
依赖：contracts.py、models.py。
位置：调度器选择角色/模型后，经统一网关生成结构化结果。"""

from __future__ import annotations

from contracts import (
    Arbitration, CallContext, Config, MemoryView, Plan, Proposal, PublicTask,
    Review, Snapshot, Tier, TraceLog, ValidationReport,
)
from models import invoke_model


def run_planner(task: PublicTask, snapshot: Snapshot, memory: MemoryView, tier: Tier, context: CallContext, config: Config, trace: TraceLog) -> Plan:
    """调用规划 Agent 生成下一轮计划。

    参数:
        task (PublicTask): 公开任务。
        snapshot (Snapshot): 当前已确认快照，只读。
        memory (MemoryView): 同版本、预算内的记忆视图；只读。
        tier (Tier): 调度器指定档位。
        context (CallContext): 运行关联键及当前版本。
        config (Config): 统一模型配置。
        trace (TraceLog): 当前实例调用日志。
    返回值:
        Plan: next_goal、substeps、uncertainty、证据引用、模型 call_id 与版本。
    逻辑步骤:
        1. 构建只含任务、合法状态、压缩记忆和规划要求的请求。
        2. 通过 invoke_model 执行同档位调用。
        3. 解析结构化输出并校验字段与证据引用；不直接接受模型声称的可信等级。
    前置条件:
        snapshot.revision == memory.base_revision == context.base_revision，tier 符合 mode。模型请求只传状态和受限 memory view，不把 snapshot.records 整体发送。
    后置条件:
        只产生下一轮计划，不提交行动；call_id 对应真实调用，版本与 context 一致。
    异常与处理:
        格式/字段不合法抛 ValueError；网关 RuntimeError 原因保持并由调度器处理；已发调用仍保留日志。
    状态副作用:
        经网关追加调用记录；不修改快照、任务或记忆。
    上游调用:
        scheduler.run_step
    下游依赖:
        models.invoke_model、contracts.Plan；未来提示模板与输出解析
    """
    raise NotImplementedError("待实现：run_planner")


def run_executor(task: PublicTask, snapshot: Snapshot, memory: MemoryView, plan: Plan, tier: Tier, context: CallContext, config: Config, trace: TraceLog) -> Proposal:
    """调用执行 Agent，将计划转换为候选动作及候选记忆。

    参数:
        task (PublicTask): 公开任务及约束。
        snapshot (Snapshot): 当前快照，只读。
        memory (MemoryView): 同版本记忆视图。
        plan (Plan): 当前版本下的规划结果。
        tier (Tier): 调度器选择的模型档位。
        context (CallContext): 当前关联键。
        config (Config): 统一配置。
        trace (TraceLog): 追加式调用日志。
    返回值:
        Proposal: action、memory_updates、uncertainty、证据及 call_id；source_role=executor。
    逻辑步骤:
        1. 按计划组织候选动作；请求只传公开状态与预算内记忆。
        2. 通过 invoke_model 生成结构化动作及候选记忆。
        3. 验证输出格式和 base_revision；候选记忆不带自授权信任等级，不执行真实环境写操作。
    前置条件:
        plan、snapshot、memory 和 context 基于同一版本；档位合法。
    后置条件:
        返回候选提案供环境预演和审核；并非已执行状态。
    异常与处理:
        ValueError 表示格式非法；RuntimeError 表示网关失败；调度器有限重试，保留已发生调用。
    状态副作用:
        只追加模型调用记录；不修改任务状态或记忆。
    上游调用:
        scheduler.run_step
    下游依赖:
        models.invoke_model、contracts.Proposal；未来动作输出解析
    """
    raise NotImplementedError("待实现：run_executor")


def run_reviewer(task: PublicTask, snapshot: Snapshot, memory: MemoryView, proposal: Proposal, tier: Tier, context: CallContext, config: Config, trace: TraceLog) -> Review:
    """调用审核 Agent 进行独立事实核查与防从众审核。

    参数:
        task (PublicTask): 公开规则。
        snapshot (Snapshot): 当前确认状态，只读。
        memory (MemoryView): 同版本记忆视图。
        proposal (Proposal): 待审候选动作与记忆。
        tier (Tier): 已选模型档位。
        context (CallContext): 当前调用关联键。
        config (Config): 统一配置。
        trace (TraceLog): 当前调用日志。
    返回值:
        Review: passed、issues、evidence_refs、uncertainty、call_id、proposal_call_id 及版本。
    逻辑步骤:
        1. 基于公开规则、原始证据和已确认状态先独立判断；隐藏执行者自信度、推荐结论、来源档位等可能诱导附和的字段。
        2. 将候选动作/记忆与独立检查结果对照；提示模型允许明确反驳。
        3. 调用 invoke_model 并解析可追溯的审核意见；审核结论仅为信号，不替代硬校验。
    前置条件:
        proposal 属于当前版本；审核不接触 oracle，且不读取模型对候选的自我评分来代替证据。
    后置条件:
        审核结果可用于调度和验证；不能直接批准写入。
    异常与处理:
        ValueError/RuntimeError 分别表示输出不合法或调用失败，由调度器记录并处理。
    状态副作用:
        只追加调用日志；不修改环境或共享记忆。
    上游调用:
        scheduler.run_step（首次以及仲裁后的复核）
    下游依赖:
        models.invoke_model、contracts.Review；未来独立审核提示协议
    """
    raise NotImplementedError("待实现：run_reviewer")


def run_arbitrator(task: PublicTask, snapshot: Snapshot, memory: MemoryView, proposal: Proposal, report: ValidationReport, tier: Tier, context: CallContext, config: Config, trace: TraceLog) -> Arbitration:
    """调用仲裁模型，针对具体现存冲突提供独立裁决建议。

    参数:
        task (PublicTask): 公开任务、约束和原始证据。
        snapshot (Snapshot): 当前已确认快照。
        memory (MemoryView): 同版本预算内记忆。
        proposal (Proposal): 初次校验的原提案。
        report (ValidationReport): 硬校验、审核与冲突证据。
        tier (Tier): 调度器明确选择 large；基准模式不得通过此函数跨档位。
        context (CallContext): 当前尝试及版本。
        config (Config): 统一配置。
        trace (TraceLog): 追加式调用日志。
    返回值:
        Arbitration: accept/revise/reject、可选候选提案、解释及实际仲裁 call_id。接受/修正时 proposal 非空，并标记 arbitrator 来源和当前 call_id。
    逻辑步骤:
        1. 基于原证据与硬约束复核冲突，不把小模型意见当事实；按要求提出接受、修正或拒绝。
        2. 调用 invoke_model，解析结构化仲裁建议。
        3. 若生成提案，明确该建议仍需环境预演、独立审核和记忆校验。
    前置条件:
        仅 Hybrid 且 scheduler 决定仲裁；tier=large；报告和提案均对应当前版本。
    后置条件:
        仲裁无直接写权限，reject 不产生可提交提案；任何 accept/revise 都不能覆盖硬性规则。
    异常与处理:
        ValueError/RuntimeError 由调度器按有限重试或终止处理；已调用费用照常登记。
    状态副作用:
        只追加模型网关日志；不修改记忆、任务与路由状态。
    上游调用:
        scheduler.run_step
    下游依赖:
        models.invoke_model、contracts.Arbitration；未来证据提示与结果解析
    """
    raise NotImplementedError("待实现：run_arbitrator")
