"""动态调度与单轮协调。
职责：统一角色编排、模型路由、验证结果汇聚、有限重试/仲裁/回滚。
依赖：contracts.py、agents.py、tasks.py、memory.py、evaluation.py。
位置：main 的长周期循环内部，是唯一决定角色档位与是否提交的模块。"""

from __future__ import annotations

from agents import run_arbitrator, run_executor, run_planner, run_reviewer
from contracts import (
    CallContext,
    Config,
    Mode,
    Plan,
    Proposal,
    PublicTask,
    Review,
    Role,
    RouteDecision,
    RunStatus,
    Session,
    Snapshot,
    StepOutcome,
    Tier,
    TraceLog,
    ValidationReport,
)
from evaluation import record_event
from guards import json_object
from memory import (
    check_memory,
    commit_step,
    compress_memory,
    pollution,
    recovery_ok,
    rollback,
)
from models import ModelAccountingError, ModelServiceError
from tasks import preview_transition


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
    """
    if mode not in ("All-Small", "All-Large", "Hybrid"):
        raise ValueError(f"非法实验模式: {mode}")
    if role not in ("planner", "executor", "reviewer", "arbitrator"):
        raise ValueError(f"非法智能体角色: {role}")

    # 仲裁标志必须与角色一致
    if arbitration != (role == "arbitrator"):
        raise ValueError("arbitration 与 role 不匹配")

    # 仅 Hybrid 模式允许专门的仲裁调用
    if arbitration:
        if mode != "Hybrid":
            raise ValueError(f"{mode} 模式不允许专门仲裁")
        return "large"

    # 普通角色的模型档位选择
    return "large" if mode == "All-Large" else "small"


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
    revision = snapshot["revision"]

    if not (plan["base_revision"] == proposal["base_revision"] == review["base_revision"] == revision):
        raise ValueError("规划、提案、审核与当前快照版本不一致")
    if review["proposal_call_id"] != proposal["call_id"]:
        raise ValueError("审核结果与当前提案不匹配")

    # 2. 环境确定性硬校验
    transition = preview_transition(task, snapshot["state"], proposal)

    if transition["base_revision"] != revision:
        raise ValueError("环境预演版本与当前快照不一致")

    # 3. 共享记忆防污染检查
    memory = check_memory(task, snapshot, proposal, transition, review)

    if memory["base_revision"] != revision:
        raise ValueError("记忆检查版本与当前快照不一致")

    env_check = transition["check"]
    mem_check = memory["check"]

    # 4. 汇总冲突，去除重复项
    conflicts = list(dict.fromkeys(env_check["conflicts"] + mem_check["conflicts"]))
    if review["issues"]:
        conflicts.append("review_disagreement")

    # 5. 合并子检查结果
    passed = (env_check["passed"] and mem_check["passed"] and review["passed"] and not env_check["violations"]
        and not mem_check["violations"] and not conflicts and transition["candidate_state"] is not None)

    # 6. 不确定性融合
    uncertainties = [proposal["uncertainty"], review["uncertainty"]]

    evidence_groups = [proposal["evidence_refs"], review["evidence_refs"]]

    # 普通提案需要考虑规划阶段的不确定性。
    # 仲裁提案已经经过独立重新判断，
    # 不再让原规划的不确定性阻碍仲裁后的决策。
    if proposal["source_role"] == "executor":
        uncertainties.append(plan["uncertainty"])
        evidence_groups.append(plan["evidence_refs"])

    evidence = env_check["evidence_refs"]
    if (any(value is None for value in uncertainties)
            or any(not refs or refs != evidence for refs in evidence_groups)):
        uncertainty = None
    else:
        uncertainty = max(value for value in uncertainties if value is not None)

    # 7. 汇总可证实的历史污染回滚目标
    targets = {
        target for target in (env_check["rollback_target"], mem_check["rollback_target"]) 
        if target is not None}

    if any(target < 0 or target >= revision for target in targets):
        raise ValueError("回滚目标不是合法的历史版本")

    if len(targets) > 1:
        raise ValueError("环境与记忆检查给出的回滚目标不一致")

    rollback_target = next(iter(targets), None)

    # 存在历史污染时，禁止正常通过
    if rollback_target is not None:
        passed = False

    # 8. 构造统一验证报告
    return {
        "base_revision": revision,
        "proposal_call_id": proposal["call_id"],
        "passed": passed,
        "uncertainty": uncertainty,
        "transition": transition,
        "memory": memory,
        "review": review,
        "conflicts": conflicts,
        "rollback_target": rollback_target,
    }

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
    revision = session["current"]["revision"]
    max_attempts = config["max_attempts_per_step"]
    threshold = config["uncertainty_threshold"]
    uncertainty = report["uncertainty"]
    target = report["rollback_target"]

    # 1. 检查报告版本、尝试编号及不确定性
    if report["base_revision"] != revision:
        raise ValueError("验证报告与当前快照版本不一致")
    if not 1 <= attempt <= max_attempts:
        raise ValueError("尝试编号超出合法范围")
    if uncertainty is not None and not 0 <= uncertainty <= 1:
        raise ValueError("不确定性超出合法范围")

    if target is not None:
        mem = report["memory"]["check"]
        refs = mem["evidence_refs"]
        if ("historical_pollution" not in mem["conflicts"]
                or mem["passed"] or mem["rollback_target"] != target
                or not recovery_ok(session, target, refs)):
            return {"action": "stop", "reason": "无法核实历史污染或恢复目标", "rollback_target": None}
        return {"action": "rollback", "reason": f"恢复版本 {target}，依据 {refs}",
                "rollback_target": target}

    if "historical_pollution" in report["conflicts"]:
        return {"action": "stop", "reason": "历史污染缺少可信恢复版本", "rollback_target": None}

    # 3. 校验通过且不确定性满足阈值
    if report["passed"] and not report["conflicts"] and uncertainty is not None and uncertainty <= threshold:
        return {"action": "commit", "reason": "统一校验通过且不确定性满足阈值", "rollback_target": None}

    # 4. 确定未通过的原因
    if not report["passed"] or report["conflicts"]:
        reason = "统一校验未通过或存在冲突"
    elif uncertainty is None:
        reason = "不确定性未知或证据不足"
    else:
        reason = f"不确定性 {uncertainty:.3f} 超过阈值 {threshold:.3f}"

    # 5. Hybrid 模式允许每次尝试进行一次大模型仲裁
    if mode == "Hybrid" and not arbitration_used:
        return {"action": "arbitrate", "reason": reason, "rollback_target": None}

    # 6. 有限重试或终止
    if attempt < max_attempts:
        return {"action": "retry", "reason": reason, "rollback_target": None}

    return {"action": "stop", "reason": f"{reason}，尝试预算耗尽", "rollback_target": None}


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
    snapshot = session["current"]
    revision = snapshot["revision"]
    max_attempts = config["max_attempts_per_step"]
    last_status: RunStatus = "attempt_limit"
    last_reason = "达到最大尝试次数"
    stage = ""
    if (trace["case_id"] != task["case_id"] or trace["mode"] != mode
            or not 1 <= step <= config["max_steps"] or snapshot["state"]["done"]):
        raise ValueError("调度输入与当前任务不符")

    planner_tier = select_model(mode, "planner", False)
    executor_tier = select_model(mode, "executor", False)
    reviewer_tier = select_model(mode, "reviewer", False)

    def log(event: str, details: object, new_snapshot: Snapshot | None = None) -> None:
        nonlocal stage
        previous_stage = stage
        stage = "logging"
        obj = json_object(details)
        if event == "retry":
            hints = {"planner": "逐项核对规划格式和当前事件引用",
                     "executor": "核对业务决定、订单字段和四项完整记忆",
                     "reviewer": "复核本步的业务决定、四项记忆和事件证据",
                     "arbitrator": "重新依据原始事件独立判断，不沿用被拒候选"}
            obj["hint"] = hints.get(previous_stage, "重新核对来源、时段冲突、记忆及证据")
        record_event(trace, event, step, attempt,
                     revision if new_snapshot is None else new_snapshot["revision"],
                     obj, new_snapshot)
        stage = previous_stage

    def recover(target, reason):
        nonlocal stage
        stage = "rollback"
        prior = next((e["snapshot"] for e in reversed(trace["events"])
                      if e["event"] in ("init", "commit", "rollback")
                      and e["revision"] == target), None)
        if prior is None or len(session["history"]) < 2 or prior != session["history"][-2]:
            raise ValueError("恢复目标与独立日志快照不符")
        compress_memory(task, prior, config)
        restored = rollback(session, target, reason)
        new = restored["current"]
        log("rollback", {"previous_revision": revision, "target_revision": target,
                         "new_revision": new["revision"], "reason": reason,
                         "reverted_steps": snapshot["state"]["completed_steps"]
                                           - new["state"]["completed_steps"]}, new)
        return {"session": restored, "status": "running", "reason": reason}

    for attempt in range(1, max_attempts + 1):
        arbitration_used = False
        context: CallContext = {
            "run_id": trace["run_id"],
            "case_id": task["case_id"],
            "mode": mode,
            "step": step,
            "attempt": attempt,
            "base_revision": revision
        }

        try:
            # 1. 读取共享记忆、规划与执行
            stage = "compress_memory"
            try:
                memory_view = compress_memory(task, snapshot, config)
            except ValueError:
                issue = pollution(snapshot)
                if issue is None:
                    raise
                stage = "routing"
                log("memory_check", issue)
                target = issue["rollback_target"]
                if target is None or not recovery_ok(session, target, issue["evidence_refs"]):
                    log("stop", {"reason": "没有可信的历史恢复点"})
                    return {"session": session, "status": "validation_failed", "reason": "没有可信的历史恢复点"}
                reason = f"恢复版本 {target}，依据 {issue['evidence_refs']}"
                log("route", {"action": "rollback", "rollback_target": target, "reason": reason})
                return recover(target, reason)
            if not session["history"] or snapshot != session["history"][-1]:
                raise ValueError("当前版本与历史末尾不符")
            size = memory_view["estimated_tokens"]
            if (memory_view["base_revision"] != revision or type(size) is not int
                    or not 0 <= size <= config["memory_context_budget"]):
                raise ValueError("记忆视图错版或超预算")
            log("memory_view", {**memory_view, "budget": config["memory_context_budget"]})

            stage = "planner"
            plan = run_planner(task, snapshot, memory_view, planner_tier, context, config, trace)
            log("plan", plan)

            stage = "executor"
            proposal = run_executor(task, snapshot, memory_view, plan, executor_tier, context, config, trace)
            log("proposal", proposal)

            # 2. 原提案审核一次，仲裁后最多再审核一次
            for _ in range(2):
                stage = "reviewer"
                review = run_reviewer(task, snapshot, memory_view, proposal, reviewer_tier, context, config, trace)
                log("review", review)

                stage = "validation"
                report = validate_step(task, snapshot, plan, proposal, review)
                log("validation", report)

                stage = "routing"
                decision = decide_route(mode, report, session, attempt, arbitration_used, config)
                log("route", {**decision, "arbitration_used": arbitration_used, "proposal_call_id": proposal["call_id"]})
                action = decision["action"]

                # 3. 原子提交
                if action == "commit":
                    stage = "commit"
                    new_session = commit_step(task, session, proposal, report, config)
                    new_snapshot = new_session["current"]
                    log("commit", {
                        "previous_revision": revision,
                        "new_revision": new_snapshot["revision"],
                        "proposal_call_id": proposal["call_id"],
                        "reason": decision["reason"]
                    }, new_snapshot)
                    done = new_snapshot["state"]["done"]
                    return {
                        "session": new_session,
                        "status": "completed" if done else "running",
                        "reason": "任务达到结束条件" if done else "当前步骤校验通过"
                    }

                # 4. 大模型仲裁
                if action == "arbitrate":
                    if arbitration_used:
                        raise ValueError("同一次尝试不得重复仲裁")

                    arbitrator_tier = select_model(mode, "arbitrator", True)
                    arbitration_used = True
                    stage = "arbitrator"
                    arbitration = run_arbitrator(task, snapshot, memory_view, proposal, report, arbitrator_tier, context, config, trace)
                    log("arbitration", arbitration)

                    if arbitration["decision"] == "reject":
                        last_status = "attempt_limit"
                        last_reason = "大模型拒绝当前提案: " + arbitration["explanation"]
                        log("retry" if attempt < max_attempts else "stop", {"reason": last_reason})
                        break

                    new_proposal = arbitration["proposal"]
                    if new_proposal is None:
                        raise ValueError("仲裁未返回有效提案")

                    proposal = new_proposal
                    log("arbitrated_proposal", proposal)
                    continue

                # 5. 恢复可信历史状态
                if action == "rollback":
                    stage = "rollback"
                    target_revision = decision["rollback_target"]
                    if target_revision is None:
                        raise ValueError("回滚缺少目标版本")

                    return recover(target_revision, decision["reason"])
                # 6. 重试或终止
                if action == "retry":
                    last_status = "attempt_limit"
                    last_reason = decision["reason"]
                    log("retry" if attempt < max_attempts else "stop", decision)
                    break

                if action == "stop":
                    log("stop", decision)
                    return {"session": session, "status": "validation_failed", "reason": decision["reason"]}

                raise ValueError(f"未知调度决策: {action}")

        except (NotImplementedError, ModelAccountingError, ModelServiceError):
            raise

        except (ValueError, RuntimeError) as exc:
            if stage == "logging":
                raise

            last_reason = f"{stage}: {exc}"
            error = {"stage": stage, "error_type": type(exc).__name__, "reason": last_reason}
            if trace["model_calls"]:
                last = trace["model_calls"][-1]
                if last["context"] == context and last["role"] == stage:
                    error["call_id"] = last["call_id"]
            log("error", error)

            if stage in ("planner", "executor", "reviewer", "arbitrator"):
                last_status = "model_error"
            elif stage == "validation" and isinstance(exc, ValueError):
                last_status = "validation_failed"
            elif stage == "routing" or (stage == "commit" and isinstance(exc, ValueError)):
                return {"session": session, "status": "validation_failed", "reason": last_reason}
            else:
                return {"session": session, "status": "environment_error", "reason": last_reason}

            log("retry" if attempt < max_attempts else "stop", {
                "reason": last_reason, "status": last_status
            })

    return {"session": session, "status": last_status, "reason": last_reason}