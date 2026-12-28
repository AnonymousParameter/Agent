"""主流程入口（仅编排，不实现算法）。
职责：加载同一数据集、隔离每份初始状态、运行各模式、离线评测和导出。
依赖：contracts.py、tasks.py、memory.py、scheduler.py、evaluation.py、标准库。
位置：最上层；仅此层持有完整 TestCase 并将 oracle 传给离线评测。"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from contracts import (
    CaseMetrics,
    Config,
    ExperimentMetrics,
    Mode,
    PublicTask,
    RunResult,
    RunStatus,
)
from evaluation import (
    aggregate_metrics,
    evaluate_case,
    new_trace,
    record_event,
    save_comparison,
    save_mode_results,
)
from memory import initialize_session
from models import check_credentials, invoke_model
from scheduler import run_step
from tasks import initialize_state, load_config, load_dataset, validate_dataset


def run_case(task: PublicTask, mode: Mode, config: Config, run_id: str) -> RunResult:
    """在指定模式下执行单个长周期任务。

    参数:
        task (PublicTask): 公开任务；严禁包含标准答案。
        mode (Mode): 此用例固定模式。
        config (Config): 共享配置，不应被运行修改。
        run_id (str): 唯一运行标识。
    返回值:
        RunResult: 最终会话（初始化失败可为 None）、运行状态、原因与真实轨迹。
    逻辑步骤:
        1. 先创建用例日志，初始化独立环境和共享记忆。
        2. 按 max_steps 有界循环调用相同 run_step，显式接收新会话和状态。
        3. 遇 completed/失败状态立即退出；仍 running 但达到上限则标记 step_limit。
        4. 记录最终状态并返回；真正成功率由离线评测确定。
    前置条件:
        配置及数据已验证，run_id 唯一，task 由 main 隔离复制。
    后置条件:
        不读 oracle；不直接选择模型、实现业务或提交记忆；预期初始化失败仍返回轨迹。
    异常与处理:
        NotImplementedError 直接传播（这不是实验失败）；初始化 ValueError/RuntimeError 记录为 environment_error。run_step 负责处理预期运行失败，未预期异常向上传播，禁止构造评测结果。
    状态副作用:
        通过各模块创建新会话、推进或恢复状态并追加 trace；不修改传入 task 或 config。
    上游调用:
        main.main
    下游依赖:
        evaluation.new_trace/record_event、tasks.initialize_state、memory.initialize_session、scheduler.run_step
    """
    trace = new_trace(run_id, task["case_id"], mode)
    try:
        state = initialize_state(task)
        session = initialize_session(task, state)
    except NotImplementedError:
        raise
    except (ValueError, RuntimeError) as exc:
        record_event(trace, "error", 0, 0, -1, {"stage": "initialize", "reason": str(exc)})
        record_event(trace, "finish", 0, 0, -1, {"status": "environment_error"})
        return {"session": None, "status": "environment_error", "reason": str(exc), "trace": trace}

    record_event(trace, "init", 0, 0, session["current"]["revision"], {}, session["current"])
    status: RunStatus = "running"
    reason = ""
    step = 0
    # 仅展示主循环：具体 Agent 协同、尝试、校验、仲裁、提交均在接口内。
    for step in range(1, config["max_steps"] + 1):
        outcome = run_step(task, session, mode, config, step, trace)
        session = outcome["session"]
        status, reason = outcome["status"], outcome["reason"]
        if status != "running":
            break
    else:
        status, reason = "step_limit", "达到外层调度轮数上限"

    record_event(trace, "finish", step, 0, session["current"]["revision"],
                 {"status": status, "reason": reason})
    return {"session": session, "status": status, "reason": reason, "trace": trace}


def smoke_test(config: Config) -> None:
    """每个用到的模型仅发一个固定 JSON 探针，不加载测试集，不调用调度重试。"""
    check_credentials(config)
    for tier, mode in (("small", "All-Small"), ("large", "All-Large")):
        if mode not in config["modes"] and "Hybrid" not in config["modes"]:
            continue
        trace = new_trace(uuid4().hex, "probe", mode)
        context = {"run_id": trace["run_id"], "case_id": "probe", "mode": mode,
                   "step": 1, "attempt": 1, "base_revision": 0}
        payload = {"messages": [{"role": "user", "content": '只返回这个 JSON 对象 {"ok": true}'}],
                   "format": "json"}
        request = {"role": "planner", "purpose": "plan", "tier": tier, "payload": payload}
        response = invoke_model(request, context, config, trace)
        result = json.loads(response["content"])
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise ValueError(f"{tier} 模型未按要求返回 JSON")
        call = trace["model_calls"][0]
        print(tier, call["model_id"], "JSON 检查通过", json.dumps(call["usage"]))


def trial(config: Config) -> None:
    """只处理首例首条公开事件，每模式一次尝试，禁止把试跑计入正式评测。"""
    check_credentials(config)
    dataset = load_dataset(Path(config["dataset_path"]))
    task = dataset["cases"][0]["task"]
    limited = {**config, "max_steps": 1, "max_attempts_per_step": 1}
    failed = []
    for mode in config["modes"]:
        run = run_case(deepcopy(task), mode, limited, uuid4().hex)
        calls = run["trace"]["model_calls"]
        committed = any(e["event"] == "commit" for e in run["trace"]["events"])
        if not committed:
            failed.append(mode)
        print(mode, "第 1 步已提交" if committed else run["reason"], "请求数", len(calls))
    if failed:
        raise RuntimeError("首步未提交的模式 " + ", ".join(failed))


def main(config_path: Path) -> None:
    """统一运行不同模式、评测并导出结果。

    参数:
        config_path (Path): 用户提供的已配置 JSON 文件。
    返回值:
        None: 完成所选模式实际运行、评测与输出后返回。
    逻辑步骤:
        1. 读取配置与统一真实数据集，在运行前完整校验。
        2. 生成本次实验 ID；按配置模式依次遍历完全相同的测试集。
        3. 对每个用例只传 deepcopy 后的 PublicTask 给 run_case；返回后才把完整用例交给 evaluate_case。
        4. 模式结束聚合并保存实际指标和轨迹；所有模式结束输出比较汇总。
    前置条件:
        真实数据集、定价、模型标识已配置且各占位接口已实现后方可实际运行。
    后置条件:
        三模式复用相同环境、规则与测试顺序；每个用例状态彼此隔离；输出不包含隐藏答案或虚构结果。
    异常与处理:
        配置/数据无效、NotImplementedError、评测/保存异常向上传播并停止本次实验；不将未实现或基础设施错误伪装为失败样本或零值结果。
    状态副作用:
        通过下游接口创建独立运行状态和写输出文件；主函数不直接修改共享记忆。
    上游调用:
        命令行入口或未来测试驱动
    下游依赖:
        tasks.load_config/load_dataset/validate_dataset、run_case、evaluation.evaluate_case/aggregate_metrics/save_mode_results/save_comparison
    """
    _run_experiment(load_config(config_path))


def _run_experiment(config: Config) -> None:
    check_credentials(config)
    dataset = load_dataset(Path(config["dataset_path"]))
    validate_dataset(dataset, config)

    experiment_id = uuid4().hex
    output_dir = Path(config["output_dir"])
    comparison: list[ExperimentMetrics] = []

    for mode in config["modes"]:
        results: list[RunResult] = []
        case_metrics: list[CaseMetrics] = []
        for case in dataset["cases"]:
            task = deepcopy(case["task"])  # 运行只接收公开数据，不接触 oracle
            run_id = f"{experiment_id}:{mode}:{task['case_id']}"
            result = run_case(task, mode, config, run_id)
            results.append(result)
            case_metrics.append(evaluate_case(case, result))
            partial = output_dir / experiment_id / (mode + ".partial.jsonl")
            partial.parent.mkdir(parents=True, exist_ok=True)
            with partial.open("a", encoding="utf-8") as file:
                file.write(json.dumps(result, ensure_ascii=False, allow_nan=False) + "\n")

        metrics = aggregate_metrics(mode, results, case_metrics, config)
        save_mode_results(output_dir, experiment_id, mode, dataset, config,
                          results, case_metrics, metrics)
        (output_dir / experiment_id / (mode + ".partial.jsonl")).unlink(missing_ok=True)
        comparison.append(metrics)

    save_comparison(output_dir, experiment_id, comparison)

if __name__ == "__main__":
    from argparse import ArgumentParser

    parser = ArgumentParser(description="校园预约多智能体对比实验")
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("config.example.json"))
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--smoke-test", action="store_true", help="每个模型发一次固定 JSON 请求，不读取数据集")
    actions.add_argument("--trial", action="store_true", help="试跑首例第一步，每种模式一次尝试，最多 11 次请求")
    actions.add_argument("--full", action="store_true", help="执行整个数据集，远程 API 可能产生费用")
    args = parser.parse_args()
    try:
        config = load_config(args.config)
        if args.smoke_test:
            smoke_test(config)
        elif args.trial:
            trial(config)
        elif not args.full and any(config[t + "_model"]["provider"] == "openai_compatible"
                                   for t in ("small", "large")):
            parser.error("请选择 --smoke-test 检查 API、--trial 试跑首步或 --full 启动完整实验")
        else:
            _run_experiment(config)
    except (RuntimeError, ValueError, OSError) as exc:
        parser.exit(1, f"运行中止，{exc}\n")
