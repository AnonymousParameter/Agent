"""主流程入口（仅编排，不实现算法）。
职责：加载同一数据集、隔离每份初始状态、运行各模式、离线评测和导出。
依赖：contracts.py、tasks.py、memory.py、scheduler.py、evaluation.py、标准库。
位置：最上层；仅此层持有完整 TestCase 并将 oracle 传给离线评测。"""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from uuid import uuid4
from contracts import Config, CaseMetrics, ExperimentMetrics, Mode, PublicTask, RunResult, RunStatus
from tasks import load_config, load_dataset, validate_dataset, initialize_state
from memory import initialize_session
from scheduler import run_step
from evaluation import (
    new_trace, record_event, evaluate_case, aggregate_metrics,
    save_mode_results, save_comparison,
)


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
    config = load_config(config_path)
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
    main(parser.parse_args().config)
