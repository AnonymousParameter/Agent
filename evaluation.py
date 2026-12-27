"""运行轨迹与离线评测。
职责：追加结构化事件和实际模型调用，按规则计分，聚合并导出实验结果。
依赖：contracts.py、pathlib；不依赖模型、Agent、调度器或任务执行。
位置：贯穿所有调用的只追加日志，以及运行结束后唯一访问 oracle 的评分阶段。"""

from __future__ import annotations

import json
import re
from copy import deepcopy
from contracts import TraceEvent
from pathlib import Path
from contracts import (
    CaseMetrics, Config, Dataset, ExperimentMetrics, JSONObject, Mode, ModelCall,
    RunResult, Snapshot, TestCase, TraceLog,
)
from math import isfinite
from guards import validate_call

_FORBIDDEN_KEYS = {
    "oracle", "gold", "gold_json", "success_checks", "memory_checks",
    "api_key", "apikey", "authorization", "password", "secret",
    "access_token", "api_secret", "refresh_token", "token", "headers", "endpoint"
}

_SECRET_PATTERN = re.compile(r"(?i)\b(?:Bearer\s+[\w.~+/-]+=*|sk-[\w-]{8,})")


def _check_sensitive(data) -> None:
    """递归检查日志中的敏感字段和常见密钥格式。"""
    if isinstance(data, dict):
        for key, value in data.items():
            if not isinstance(key, str):
                raise ValueError("JSON 对象的键必须为字符串")
            if key.lower().replace("-", "_") in _FORBIDDEN_KEYS:
                raise ValueError(f"日志包含禁止记录的字段: {key}")
            _check_sensitive(value)
    elif isinstance(data, list):
        for item in data:
            _check_sensitive(item)
    elif isinstance(data, str):
        if _SECRET_PATTERN.search(data):
            raise ValueError("日志包含疑似密钥或认证信息")
    elif data is not None and not isinstance(data, (bool, int, float)):
        raise ValueError("日志包含非 JSON 类型")
    
def new_trace(run_id: str, case_id: str, mode: Mode) -> TraceLog:
    """初始化单个用例在单种模式下的追踪对象。

    参数:
        run_id (str): 唯一运行 ID。
        case_id (str): 统一测试用例 ID。
        mode (Mode): 固定实验模式。
    返回值:
        TraceLog: run_id、case_id、mode、空 events 与空 model_calls。
    逻辑步骤:
        1. 核验标识非空及模式合法。
        2. 创建相互独立的空日志列表。
    前置条件:
        已确定运行标识和模式。
    后置条件:
        日志归属唯一用例，不含 oracle 或其他模式轨迹。
    异常与处理:
        ValueError: 标识、模式非法；主流程停止，不生成假日志。
    状态副作用:
        只创建新日志，不写环境、记忆或磁盘。
    上游调用:
        main.run_case
    下游依赖:
        contracts.TraceLog
    """
    if any(not isinstance(x, str) or not x.strip() for x in (run_id, case_id)):
        raise ValueError("run_id 和 case_id 不能为空")
    if mode not in ("All-Small", "All-Large", "Hybrid"):
        raise ValueError(f"非法实验模式: {mode}")
    return {
        "run_id": run_id,
        "case_id": case_id,
        "mode": mode,
        "events": [],
        "model_calls": []
    }


def record_event(trace: TraceLog, event: str, step: int, attempt: int, revision: int, details: JSONObject, snapshot: Snapshot | None = None) -> None:
    """追加一次可复盘的状态、验证、压缩、路由或错误事件。

    参数:
        trace (TraceLog): 当前用例追加式轨迹。
        event (str): 稳定事件类型，如 init、plan、proposal、review、memory_view、validation、route、arbitration、commit、rollback、error、finish。
        step (int): 外层轮号；元事件可为 0。
        attempt (int): 轮内尝试号；元事件可为 0。
        revision (int): 快照版本；初始化前为 -1。
        details (JSONObject): JSON 兼容细节，记录候选、证据、调用 ID、路由理由、错误；不得包含 oracle/密钥。
        snapshot (Snapshot | None): init/commit/rollback 需提供完整公开快照，其余可省略。
    返回值:
        None: 事件成功追加。
    逻辑步骤:
        1. 校验关联键与版本；生成严格递增 sequence。
        2. 深拷贝细节和公开快照，防止后续被修改；按脱敏约束拒绝秘密。
        3. 追加到 events；不改已存在事件，失败不覆盖旧日志。
    前置条件:
        trace 归属正确；事件与当前阶段、版本匹配。
    后置条件:
        事件有序、可序列化；原始历史保存，回滚不删除日志。
    异常与处理:
        ValueError: 非法事件、敏感内容或不可序列化；上游停止该步骤，不能继续提交未记录的结果。
    状态副作用:
        追加 trace.events；不修改任务/记忆；本函数不落盘。
    上游调用:
        main.run_case、scheduler.run_step
    下游依赖:
        contracts.TraceEvent、Snapshot
    """
    if (not isinstance(event, str) or not event.strip() or not isinstance(details, dict)
            or any(type(v) is not int for v in (step, attempt, revision))
            or step < 0 or attempt < 0 or revision < -1):
        raise ValueError("非法事件参数")
    if event == "init" and (step, attempt) != (0, 0):
        raise ValueError("初始化必须为第 0 步")
    if (step == 0 or attempt == 0 or revision == -1) and event not in ("init", "error", "finish"):
        raise ValueError("普通事件必须有有效步号、尝试号及版本")

    events = trace["events"]
    state_event = event in ("init", "commit", "rollback")

    # 核对事件归属
    for key in ("run_id", "case_id", "mode"):
        if key in details and details[key] != trace[key]:
            raise ValueError(f"事件归属不一致: {key}")

    # 核对快照及版本
    if state_event and snapshot is None:
        raise ValueError(f"{event} 事件必须提供完整快照")
    if snapshot is not None:
        if not {"revision", "state", "records"} <= snapshot.keys():
            raise ValueError("快照结构不完整")
        if snapshot["revision"] != revision or revision < 0:
            raise ValueError("事件与快照版本不一致")

    if event == "init" and revision != 0:
        raise ValueError("初始快照版本必须为 0")

    if not state_event and details.get("base_revision", revision) != revision:
        raise ValueError("事件内部版本错误")
    if events:
        last = events[-1]
        if (last["event"] == "finish" or step < last["step"]
                or (step == last["step"] and event != "finish" and attempt < last["attempt"])):
            raise ValueError("事件顺序错误")
        previous_revision = last["revision"]
        if event in ("commit", "rollback") and (
                details.get("previous_revision") != previous_revision
                or details.get("new_revision") != revision):
            raise ValueError("状态变更的前后版本不一致")
        if revision < previous_revision:
            raise ValueError("事件版本不得倒退")
        if state_event and revision <= previous_revision:
            raise ValueError("状态变更事件必须使用新版本")
        if not state_event and revision != previous_revision:
            raise ValueError("普通事件不得改变快照版本")

    # 创建独立的事件记录
    entry: TraceEvent = {
        "sequence": events[-1]["sequence"] + 1 if events else 1,
        "event": event,
        "step": step,
        "attempt": attempt,
        "revision": revision,
        "details": deepcopy(details),
        "snapshot": deepcopy(snapshot)
    }

    # 序列化与敏感信息检查全部通过后才追加
    try:
        json.dumps(entry, ensure_ascii=False, allow_nan=False)
        _check_sensitive(entry)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError(f"非法日志事件: {exc}") from exc

    events.append(entry)


def record_model_call(trace: TraceLog, call: ModelCall) -> None:
    """追加一次真实模型调用账单，不复用事件统计次数。

    参数:
        trace (TraceLog): 当前用例日志。
        call (ModelCall): 单次已实际发出的模型请求记录，唯一 call_id；失败也计数。
    返回值:
        None: 调用记录成功追加。
    逻辑步骤:
        1. 检查 call.context 的 run_id、case_id、mode 与 trace 一致。
        2. 校验实际 tier、status、非负 Token、费用币种及唯一 call_id；拒绝重号。
        3. 深拷贝追加 ModelCall；未知使用 None，不覆盖原记录。
    前置条件:
        物理请求确已发出；call 不含密钥或 oracle。
    后置条件:
        每次请求仅有一条调用记录；仲裁、格式解析失败后的已发请求、重试、异常均可统计。
    异常与处理:
        ValueError: 重复 ID 或记录非法；网关停止并保留已有日志，不允许捏造计费记录。
    状态副作用:
        追加 trace.model_calls；不改业务状态或记忆。
    上游调用:
        models.invoke_model
    下游依赖:
        contracts.ModelCall、TraceLog
    """
    context = call["context"]
    usage = call["usage"]
    calls = trace["model_calls"]

    validate_call(trace, context, call["role"], call["purpose"], call["tier"])
    if not isinstance(call["model_id"], str) or not call["model_id"].strip():
        raise ValueError("模型标识无效")

    # 2. 检查调用标识、模型档位及调用状态
    if not isinstance(call["call_id"], str) or not call["call_id"].strip():
        raise ValueError("call_id 不能为空")
    if any(item["call_id"] == call["call_id"] for item in calls):
        raise ValueError(f"重复的模型调用 ID: {call['call_id']}")
    if call["tier"] not in ("small", "large"):
        raise ValueError("非法模型档位")
    if call["status"] not in ("ok", "error"):
        raise ValueError("非法模型调用状态")

    # 3. 检查 Token 和费用，允许未知值为 None
    for key in ("input_tokens", "output_tokens"):
        value = usage[key]
        if value is not None and (type(value) is not int or value < 0):
            raise ValueError(f"非法 Token 用量: {key}")

    cost = usage["cost"]
    if cost is not None and (type(cost) not in (int, float) or not isfinite(cost) or cost < 0):
        raise ValueError("非法模型调用费用")

    # 4. 检查币种及一致性
    if not isinstance(usage["currency"], str) or not usage["currency"].strip():
        raise ValueError("费用币种不能为空")
    if calls and usage["currency"] != calls[0]["usage"]["currency"]:
        raise ValueError("模型调用费用币种不一致")

    # 5. 检查敏感信息并追加独立记录
    _check_sensitive(call)
    json.dumps(call, ensure_ascii=False, allow_nan=False)
    calls.append(deepcopy(call))


def evaluate_case(case: TestCase, result: RunResult) -> CaseMetrics:
    """在执行结束后用隐藏规则评估任务成功与记忆一致性。

    参数:
        case (TestCase): 本用例完整数据（含 oracle）；不得传入运行模块。
        result (RunResult): 运行终态、只读历史与完整轨迹；case_id 应匹配。
    返回值:
        CaseMetrics: success、memory_passed、memory_total、failure_reasons；分母为预定义记忆断言数。
    逻辑步骤:
        1. 确认结果归属；用 oracle.success_checks 核查终态、必要里程碑与最少有效步骤，非 completed 或缺任何必要条件视为失败。
        2. 对 oracle.memory_checks 在独立语义里程碑处核对权威记忆与真实状态/约束，一条断言一次计数；缺少里程碑或同一里程碑某次已提交版本违反该规则则该条失败。
        3. 只检查已提交/回滚后的版本，不把未提交错误候选当记忆污染；回滚不抹去历史失败；无 session 时按未满足必要检查处理。
        4. 汇总固定分母及失败理由，不让模型充当裁判、不调用 API。
    前置条件:
        真实任务的断言语法及判分函数已提供；规则为非空且所有模式固定。
    后置条件:
        同一 case 和 result 得到相同结果；不改 trace；不访问模型或运行记忆。
    异常与处理:
        ValueError: 规则无效、ID 不匹配或日志损坏；视为评测基础设施错误，停止报告并说明，不能补造得分。
    状态副作用:
        不修改任何系统状态、共享记忆或轨迹。
    上游调用:
        main.main（运行用例后）
    下游依赖:
        contracts.CaseMetrics；campus_a.scoring
    """
    from campus_a.scoring import evaluate_case as implementation
    return implementation(case, result)


def aggregate_metrics(mode: Mode, results: list[RunResult], cases: list[CaseMetrics], config: Config) -> ExperimentMetrics:
    """聚合同一模式全部用例的可比指标。

    参数:
        mode (Mode): 此模式。
        results (list[RunResult]): 该模式全部运行结果，含失败。
        cases (list[CaseMetrics]): 对应各用例固定规则得分，与 results 一一匹配。
        config (Config): 币种及统一统计口径。
    返回值:
        ExperimentMetrics: 总输入/输出及合计 Token、费用、大模型比例、任务成功率、记忆一致性及分母、未知用量计数。
    逻辑步骤:
        1. 核验用例 ID 一一对应、无遗漏、无重复；汇总所有真实 ModelCall，包括失败、重试与仲裁，不重复计算事件。
        2. 输入及输出 Token 分别求和；任一对应字段未知则总量 None，并报告缺失调用数；两种 Token 总量均已知时才计算 total_tokens。总费用同理。零调用时总用量和费用为 0。
        3. 计算大模型调用比例=large_calls/model_calls；分母为 0 则 None。
        4. 任务成功率=成功用例数/总用例数；记忆一致性=所有用例通过的固定记忆断言数/所有固定记忆断言数（微平均）；无分母为 None。
        5. 保持模式和币种一致；保留原始计数，展示层再换算百分比。
    前置条件:
        用例全部完成评测并使用统一数据集与计费口径；真实调用记录完整，无伪造。
    后置条件:
        比率在 [0,1] 或 None；失败样本不得被排除；不输出虚构实验数据。
    异常与处理:
        ValueError: 数量、ID、模式或币种不一致；main 停止输出无效汇总并报告原因。
    状态副作用:
        无状态修改；只读取结果和日志。
    上游调用:
        main.main
    下游依赖:
        contracts.ExperimentMetrics、CaseMetrics；campus_a.scoring
    """
    from campus_a.scoring import aggregate_metrics as implementation
    return implementation(mode, results, cases, config)


def save_mode_results(output_dir: Path, experiment_id: str, mode: Mode, dataset: Dataset, config: Config, results: list[RunResult], cases: list[CaseMetrics], metrics: ExperimentMetrics) -> None:
    """持久化模式级实际实验轨迹、评测结果与脱敏元数据。

    参数:
        output_dir (Path): 输出根目录。
        experiment_id (str): 一次三模式对比的唯一标识。
        mode (Mode): 当前模式。
        dataset (Dataset): 仅提取 ID、指纹、公开用例 ID 序列，不导出 oracle。
        config (Config): 只持久化脱敏配置、模型 ID、阈值、计费口径。
        results (list[RunResult]): 实际运行结果列表。
        cases (list[CaseMetrics]): 实际评测结果。
        metrics (ExperimentMetrics): 已校验的实际汇总指标。
    返回值:
        None: 输出文件成功保存。
    逻辑步骤:
        1. 确定 output_dir/experiment_id/mode 下的目标；避免覆盖旧实验。
        2. 导出 trace.json（每个用例的状态、说明、TraceLog，含真实事件与调用），metrics.json（逐用例及汇总），metadata.json（指纹、顺序、非秘密配置）。
        3. 使用 UTF-8 JSON、临时文件与原子替换；遇失败报告路径，不把不完整保存标记为成功。
    前置条件:
        运行和评测已实际完成；指纹及模式一致；不允许保存伪造默认指标。
    后置条件:
        三种模式各自独立的 trace.json，可复盘模型选择和记忆版本；不含隐藏答案或真实密钥。
    异常与处理:
        OSError/ValueError: 路径不可写、冲突或结构不可序列化；通知 main 停止并保留已成功输出。
    状态副作用:
        只写实验输出文件，不写数据库、不改变运行状态或共享记忆。
    上游调用:
        main.main
    下游依赖:
        contracts.*；campus_a.reports
    """
    from campus_a.reports import save_mode_results as implementation
    return implementation(output_dir, experiment_id, mode, dataset, config, results, cases, metrics)


def save_comparison(output_dir: Path, experiment_id: str, metrics: list[ExperimentMetrics]) -> None:
    """保存各模式实际汇总以供后续开销—效果图绘制。

    参数:
        output_dir (Path): 输出根目录。
        experiment_id (str): 本次实验标识。
        metrics (list[ExperimentMetrics]): 按配置顺序的真实模式指标。
    返回值:
        None: comparison.json 成功保存。
    逻辑步骤:
        1. 校验模式无重复、币种一致、用例及固定记忆分母相同。
        2. 导出 output_dir/experiment_id/comparison.json，保留 None 与原始计数。
        3. 生成汇总 CSV、独立 SVG 和离线 HTML，缺失值不作零值绘图。
    前置条件:
        各选定模式已成功评测并保存。
    后置条件:
        得到真实实验的统一汇总；若仅选部分模式，明确只保存已有模式。
    异常与处理:
        OSError/ValueError: 保存失败或数据不一致；向上报告，禁止填补缺失数值。
    状态副作用:
        仅写实验比较文件，不修改日志、任务或记忆。
    上游调用:
        main.main
    下游依赖:
        contracts.ExperimentMetrics；未来 JSON/Path
    """
    from campus_a.reports import save_comparison as implementation
    return implementation(output_dir, experiment_id, metrics)
