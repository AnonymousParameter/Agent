"""动态调度与单轮协调。
职责：统一角色编排、模型路由、验证结果汇聚、有限重试/仲裁/回滚。
依赖：contracts.py、agents.py、tasks.py、memory.py、evaluation.py。
位置：main 的长周期循环内部，是唯一决定角色档位与是否提交的模块。"""

from __future__ import annotations

from contracts import (
    CallContext, Config, Mode, Plan, Proposal, PublicTask, Review, Role, RouteDecision,
    Session, Snapshot, StepOutcome, Tier, TraceLog, ValidationReport,
)
from agents import run_planner, run_executor, run_reviewer, run_arbitrator
from tasks import preview_transition
from memory import compress_memory, check_memory, commit_step, rollback
from evaluation import record_event


def select_model(mode: Mode, role: Role, arbitration: bool) -> Tier:
    """统一三种模式的角色模型选择。

    参数:
        mode (Mode): All-Small、All-Large、Hybrid 三者之一。
        role (Role): planner/executor/reviewer/arbitrator。
        arbitration (bool): 仅明确触发仲裁时为 True，且 role=arbitrator。
    返回值:
        Tier: small 或 large；模型规格由 models.resolve_model 解析。
    逻辑步骤:
        1. All-Small 普通角色固定 small；All-Large 普通角色固定 large。
        2. Hybrid 普通角色默认 small；仅明确仲裁使用 large。
        3. 禁止基准模式发起专门跨档位仲裁；失败通过同档位有限重试或终止处理。
    前置条件:
        mode、role 合法；arbitration 与 role 匹配；只允许 Hybrid 的仲裁调用。
    后置条件:
        固定基准档位不被其他模块绕过；返回单次调用档位。
    异常与处理:
        ValueError: 模式/角色/仲裁组合不合法；拒绝调用，禁止静默降级或升级。
    状态副作用:
        无状态修改。
    上游调用:
        scheduler.run_step
    下游依赖:
        contracts.Mode、Role、Tier
    """
    raise NotImplementedError("待实现：select_model")


def validate_step(task: PublicTask, snapshot: Snapshot, plan: Plan, proposal: Proposal, review: Review) -> ValidationReport:
    """汇聚环境预演、共享记忆检查和独立审核的统一校验结果。

    参数:
        task (PublicTask): 公开任务与前后约束。
        snapshot (Snapshot): 已提交快照。
        plan (Plan): 当前版本的规划输出。
        proposal (Proposal): 同版本执行或仲裁候选。
        review (Review): 对该候选的独立审核。
    返回值:
        ValidationReport: 包含 proposal_call_id、子检查、合并不确定性、冲突、可证实回滚目标。
    逻辑步骤:
        1. 先核对所有版本和候选对应关系；调用 preview_transition 做确定性硬校验。
        2. 调用 check_memory 检查证据、可信分级及防污染。
        3. 合并硬校验/记忆/审核的通过状态和冲突，不允许大模型意见盖过规则。
        4. 预留不确定性融合：考虑计划、候选、审核与缺证据等信号，未知应保留 None 而非 0；复核历史污染及安全目标。
    前置条件:
        所有输入同一公开任务、同一快照；review.proposal_call_id == proposal.call_id。
    后置条件:
        只输出验证报告；passed 代表子检查通过且无冲突，不直接代表获准提交（还需阈值与路由判断）。
    异常与处理:
        ValueError: 版本或报告结构错误，拒绝候选；RuntimeError: 环境异常，调用方记录并终止或按策略重试。
    状态副作用:
        不修改环境、记忆或历史。
    上游调用:
        scheduler.run_step（原候选及仲裁后候选）
    下游依赖:
        tasks.preview_transition、memory.check_memory、contracts.ValidationReport
    """
    raise NotImplementedError("待实现：validate_step")


def decide_route(mode: Mode, report: ValidationReport, session: Session, attempt: int, arbitration_used: bool, config: Config) -> RouteDecision:
    """根据共用校验结论、模型模式及尝试预算给出下一动作。

    参数:
        mode (Mode): 当前实验模式。
        report (ValidationReport): 当前快照的验证报告。
        session (Session): 只读当前及历史快照，用于核对回滚目标。
        attempt (int): 当前轮尝试编号，从 1 开始。
        arbitration_used (bool): 当前尝试是否已调用仲裁，避免重复仲裁。
        config (Config): 阈值和尝试上限。
    返回值:
        RouteDecision: commit/retry/arbitrate/rollback/stop、理由；仅 rollback 具有目标版本。
    逻辑步骤:
        1. 先检查已有历史污染证据与安全版本，必要时允许 rollback；无法证实安全恢复则 stop。
        2. 如子校验全部通过、无冲突且 uncertainty 非 None 且 <= threshold，则 commit。
        3. 否则 Hybrid 且本次尚未仲裁时可 arbitrate；未知不确定性不能被当成低不确定性。
        4. All-Small/All-Large 或仲裁后仍失败：仅当还有尝试预算才 retry，否则 stop。
    前置条件:
        report 与 session.current 同版本；attempt 在合法范围；同一验证、阈值及回滚政策用于三模式。
    后置条件:
        输出唯一明确路由及理由；不得直接调用模型或修改状态；不能把仲裁当成自动批准。
    异常与处理:
        ValueError: 非法报告、尝试编号或目标；调用方记录并安全终止；不允许无上限循环。
    状态副作用:
        无状态修改。
    上游调用:
        scheduler.run_step
    下游依赖:
        contracts.RouteDecision；未来不确定性与路由策略实现
    """
    raise NotImplementedError("待实现：decide_route")


def run_step(task: PublicTask, session: Session, mode: Mode, config: Config, step: int, trace: TraceLog) -> StepOutcome:
    """编排一个长周期调度轮次，直至提交、回滚或有限失败。

    参数:
        task (PublicTask): 仅公开数据。
        session (Session): 本用例当前会话，按只读传入。
        mode (Mode): 本次固定实验模式。
        config (Config): 共同配置。
        step (int): 外层调度轮号，>=1 且不超过 max_steps。
        trace (TraceLog): 本用例日志，mode/case 需一致。
    返回值:
        StepOutcome: 最新 Session、RunStatus 及原因；running 继续外层循环，completed 只表示环境终止条件满足。
    逻辑步骤:
        1. 为 attempt=1..max_attempts_per_step 建立 CallContext，按当前 revision 生成 compress_memory 视图；日志记录压缩预算和遗漏来源。
        2. 依次选择普通角色档位，运行 planner、executor、reviewer；记录计划、候选、独立审核和模型调用 ID。
        3. 运行 validate_step，记录硬校验、冲突与不确定性，再 decide_route。
        4. commit：调用 commit_step，记录前后版本与完整提交快照；依据 state.done 返回 running/completed。
        5. arbitrate：仅 Hybrid 用 large 调用 run_arbitrator，每次尝试至多一次；记录解释。reject 走有限重试/终止；accept/revise 必须对仲裁 Proposal 重新 run_reviewer（普通角色档位）、validate_step 和 decide_route，arbitration_used=True。
        6. retry：弃置未提交候选并继续下一 attempt；不能写入共享记忆。处理模型调用/解析失败也只走有界重试，不跨越固定模式档位。
        7. rollback：调用 rollback 共同恢复，记录原/目标/新版本与恢复快照，返回 running；下一外层轮重新规划，不能重置预算。
        8. stop 或尝试耗尽：返回原安全 Session 与明确失败状态；证据不足、环境失败、模型错误区分原因。
    前置条件:
        当前会话未完成，输入均为同一用例；max_steps、max_attempts_per_step 与模式已验证。
    后置条件:
        本轮至多一次提交或一次回滚；未获授权候选绝不污染原会话；所有实际调用/路由/验证/状态变更均可追溯。
    异常与处理:
        NotImplementedError 必须继续抛出（骨架尚未实现，不算实验失败）；预期 ValueError/RuntimeError 记录事件并有限重试或安全终止；不可恢复环境异常返回 environment_error；日志写入失败不得伪装成功。
    状态副作用:
        通过模型网关与 record_event 追加日志；仅通过 commit_step/rollback 输出新会话，不直接写共享记忆。
    上游调用:
        main.run_case
    下游依赖:
        memory.compress_memory/commit_step/rollback、agents.*、select_model/validate_step/decide_route、evaluation.record_event
    """
    # 获取当前已确认的状态与共享记忆快照
    snapshot = session["current"]
    max_attempts = config["max_attempts_per_step"]
    last_status = "attempt_limit"
    last_reason = "达到最大尝试次数"

    # ==================================================
    # 1. 动态调度器：选择普通 Agent 使用的模型
    # ==================================================

    planner_tier = select_model(mode, "planner", False)
    executor_tier = select_model(mode, "executor", False)
    reviewer_tier = select_model(mode, "reviewer", False)

    # 当前调度轮次允许有限次数重试
    for attempt in range(1, max_attempts + 1):

        arbitration_used = False

        # 构造本次调用的上下文，用于日志追踪
        context = {
            "run_id": trace["run_id"],
            "case_id": task["case_id"],
            "mode": mode,
            "step": step,
            "attempt": attempt,
            "base_revision": snapshot["revision"]
        }

        # ==================================================
        # 2. 共享记忆读取与压缩
        # ==================================================

        memory_view = compress_memory(task, snapshot, config)

        # 记录记忆压缩情况
        record_event("memory_view", memory_view)

        # ==================================================
        # 3. 规划 Agent
        # ==================================================

        plan = run_planner(task, snapshot, memory_view, planner_tier, context, config, trace)

        record_event("plan", plan)

        # ==================================================
        # 4. 执行 Agent
        # ==================================================

        proposal = run_executor( task, snapshot, memory_view, plan, executor_tier, context, config, trace)

        record_event("proposal", proposal)

        # 注意：此时 proposal 只是候选提案
        # 尚未修改任务状态，也未写入共享记忆

        while True:            # ==================================================
            # 5. 审核 Agent
            # ==================================================

            review = run_reviewer(task, snapshot, memory_view, proposal, reviewer_tier, context, config, trace)
            record_event("review", review)

            # ==================================================
            # 6. 环境与共享记忆统一校验
            # ==================================================

            report = validate_step(task, snapshot, plan, proposal, review)
            record_event("validation", report)

            # ==================================================
            # 7. 动态调度器：根据校验结果做出决策
            # ==================================================

            decision = decide_route(mode, report, session, attempt, arbitration_used, config)
            record_event("route", decision)
            action = decision["action"]

            # ==================================================
            # 8. 分支一：校验通过
            # ==================================================

            if action == "commit":
                # 原子更新任务状态与共享记忆
                session = commit_step(task, session, proposal, report, config)

                record_event("commit", session["current"])

                # 判断整个任务是否完成
                if session["current"]["state"]["done"]:
                    return {
                        "session": session,
                        "status": "completed",
                        "reason": "任务达到结束条件"
                    }

                # 当前轮执行成功，进入下一轮
                return {
                    "session": session,
                    "status": "running",
                    "reason": "当前步骤校验通过"
                }

            # ==================================================
            # 9. 分支二：调用大模型仲裁
            # ==================================================
            elif action == "arbitrate":
                # 防止基准模式越权调用大模型
                # 防止同一次尝试重复调用仲裁模型
                if mode != "Hybrid" or arbitration_used:
                    raise ValueError("非法仲裁调度")

                # 调度器选择大模型
                arbitrator_tier = select_model(mode, "arbitrator", True)
                arbitration_used = True

                # 大模型根据冲突证据进行仲裁
                arbitration = run_arbitrator(task, snapshot, memory_view, proposal, report, arbitrator_tier, context, config, trace)
                record_event("arbitration", arbitration)

                # 大模型拒绝当前提案
                if arbitration["decision"] == "reject":
                    last_reason = "大模型拒绝当前提案"
                    # 退出内部循环，进入下一次尝试
                    break

                # 大模型接受或修正当前提案
                elif arbitration["decision"] in ("accept", "revise"):
                    proposal = arbitration["proposal"]
                    if proposal is None:
                        raise ValueError("仲裁未返回有效提案")
                    record_event("arbitrated_proposal", proposal)
                    # 返回审核环节，重新执行：
                    # 审核 Agent -> 统一校验 -> 调度决策
                    continue

            # ==================================================
            # 10. 分支三：发现历史记忆污染，执行回滚
            # ==================================================
            elif action == "rollback":
                target_revision = decision["rollback_target"]
                session = rollback(session, target_revision, decision["reason"])
                record_event("rollback", session["current"])

                # 结束当前轮，下一轮基于恢复后的状态重新规划
                return {
                    "session": session,
                    "status": "running",
                    "reason": "已回滚至可信历史状态"
                }

            # ==================================================
            # 11. 分支四：当前提案失败，重新尝试
            # ==================================================

            elif action == "retry":
                last_reason = decision["reason"]
                record_event("retry", decision)
                # 丢弃当前未提交提案
                # 退出内部循环，重新规划和执行
                break

            # ==================================================
            # 12. 分支五：无法继续执行
            # ==================================================

            elif action == "stop":
                record_event("stop", decision)
                return {
                    "session": session,
                    "status": "validation_failed",
                    "reason": decision["reason"]
                }
            else:
                raise ValueError("未知调度决策")

    # ==================================================
    # 13. 尝试次数耗尽
    # ==================================================
    return {"session": session, "status": last_status, "reason": last_reason}
