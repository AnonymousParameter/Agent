"""仅从框架的完整轨迹复评。原生 CampusBench 格式仍用原包 evaluate.py。"""

import argparse
from math import inf
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from campus_a.common import IDS, MODES, STEPS, require
from campus_a.dataset import _json
from campus_a.integrity import same_json, trace_digest
from campus_a.reports import save_mode_results
from evaluation import aggregate_metrics, evaluate_case, save_comparison
from tasks import load_dataset

DEFAULT_DATA = Path(__file__).resolve().parent / "data" / "dataset.json"


def _read(path):
    try:
        return _json(path.read_bytes())
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{path} 的 JSON 无效，{exc}") from exc


def _check_id(value):
    require(isinstance(value, str) and re.fullmatch(r"[\w-][\w.-]*", value)
            and not value.endswith("."), "实验编号无效")


def _check_config(config):
    """只校验导出的公共配置，复评无需 endpoint、密钥或模型服务。"""
    require(isinstance(config, dict), "缺少公共配置")
    for key, minimum in (("seed", 0), ("max_steps", STEPS),
                         ("max_attempts_per_step", 1), ("memory_context_budget", 1)):
        require(type(config.get(key)) is int and config[key] >= minimum, f"配置 {key} 无效")
    threshold = config.get("uncertainty_threshold")
    require(type(threshold) in (int, float) and 0 <= threshold <= 1, "不确定性阈值无效")
    require(isinstance(config.get("currency"), str) and config["currency"].strip(), "币种无效")
    for key in ("small_model", "large_model"):
        spec = config.get(key)
        require(isinstance(spec, dict) and all(isinstance(spec.get(k), str) and spec[k].strip()
                for k in ("provider", "model_id")), f"{key} 信息不完整")
        for price in ("input_price_per_million", "output_price_per_million"):
            require(price in spec and (spec[price] is None or
                    (type(spec[price]) in (int, float) and 0 <= spec[price] < inf)), f"{key} 单价无效")
        require("enable_thinking" not in spec or type(spec["enable_thinking"]) is bool,
                f"{key} 的 enable_thinking 无效")
    require(config["small_model"]["model_id"] != config["large_model"]["model_id"],
            "大小模型 ID 不能相同")


def _inputs(experiment, dataset):
    manifest = _read(experiment / "comparison.json")
    experiment_id = manifest.get("experiment_id")
    source_id = manifest.get("source_experiment_id", experiment_id)
    _check_id(experiment_id)
    _check_id(source_id)
    require(manifest.get("benchmark") == dataset["dataset_id"]
            and manifest.get("fingerprint") == dataset["fingerprint"], "清单基准或指纹不符")
    # 清单仅确定实验身份与模式顺序。旧分数不参与复算。
    rows = manifest.get("metrics")
    require(isinstance(rows, list) and rows and all(isinstance(m, dict)
            and m.get("mode") in MODES for m in rows), "实验模式列表无效")
    modes = [m["mode"] for m in rows]
    require(len(modes) == len(set(modes))
            and set(modes) == {m for m in MODES if (experiment / m).is_dir()},
            "清单中模式重复、目录缺失或遗漏了已保存的模式")
    baseline = None
    inputs = {}
    for mode in modes:
        meta = _read(experiment / mode / "metadata.json")
        require(meta.get("experiment_id") == experiment_id and meta.get("mode") == mode
                and meta.get("source_experiment_id") == manifest.get("source_experiment_id")
                and ("source_experiment_id" in meta) == ("source_experiment_id" in manifest)
                and meta.get("dataset_id") == dataset["dataset_id"]
                and meta.get("fingerprint") == dataset["fingerprint"]
                and meta.get("case_ids") == list(IDS), f"{mode} 元数据与实验清单或用例序列不符")
        config = meta.get("config")
        _check_config(config)
        if "source_experiment_id" in manifest:
            require(meta.get("trace_sha256") == trace_digest(experiment / mode / "trace.json"),
                    f"{mode} 的 trace.json 已改动或文件校验值缺失")
        require(baseline is None or same_json(config, baseline), f"{mode} 的公共配置与其他模式不一致")
        baseline = inputs[mode] = config
    return manifest, source_id, inputs


def _rescore_mode(path, manifest, source_id, mode, config, dataset, stage, name):
    """每次只在内存中保留一种模式的完整轨迹。"""
    trace = _read(path)
    require(trace.get("mode") == mode and trace.get("benchmark") == manifest["benchmark"]
            and trace.get("fingerprint") == manifest["fingerprint"], "轨迹模式、基准或指纹不符")
    if "source_experiment_id" in manifest:
        require(trace.get("experiment_id") == manifest["experiment_id"]
                and trace.get("source_experiment_id") == source_id, "轨迹实验编号不符")
    else:
        # 旧版主流程的轨迹头不带实验编号，逐条 run_id 仍必须属于原实验。
        require("experiment_id" not in trace and "source_experiment_id" not in trace,
                "新版轨迹缺少对应的新版实验清单")
    results = trace.get("results")
    require(isinstance(results, list) and len(results) == len(IDS), "轨迹用例数量不符")
    scores = []
    for case, result in zip(dataset["cases"], results, strict=True):
        cid = case["task"]["case_id"]
        log = result.get("trace") if isinstance(result, dict) else None
        require(isinstance(log, dict) and log.get("mode") == mode and log.get("case_id") == cid
                and log.get("run_id") == f"{source_id}:{mode}:{cid}", f"用例 {cid} 轨迹归属或顺序不符")
        scores.append(evaluate_case(case, result))
    summary = aggregate_metrics(mode, results, scores, config)
    save_mode_results(stage, name, mode, dataset, config, results, scores, summary,
                      source_experiment_id=source_id)
    return summary


def rescore(experiment, output, *, dataset_path=None):
    """全部模式验证、计分和导出成功后再发布新目录，保留首次实验的运行编号。"""
    experiment = Path(experiment).expanduser().resolve()
    output = Path(output).expanduser().absolute()
    if output.exists() or output.is_symlink():
        raise FileExistsError(f"请选用未存在的新目录 {output}")
    _check_id(output.name)
    dataset = load_dataset(DEFAULT_DATA if dataset_path is None else Path(dataset_path).expanduser())
    manifest, source_id, inputs = _inputs(experiment, dataset)
    output.parent.mkdir(parents=True, exist_ok=True)
    summaries = []
    with TemporaryDirectory(prefix=".rescore-", dir=output.parent) as tmp:
        stage = Path(tmp)
        for mode, config in inputs.items():
            path = experiment / mode / "trace.json"
            try:
                summaries.append(_rescore_mode(path, manifest, source_id, mode, config, dataset,
                                               stage, output.name))
            except ValueError as exc:
                raise ValueError(f"{mode} 复评失败，{exc}") from exc
            except (KeyError, IndexError, AttributeError, TypeError, OverflowError) as exc:
                raise ValueError(f"{path} 的轨迹字段缺失或类型无效") from exc
        save_comparison(stage, output.name, summaries)
        if output.exists() or output.is_symlink():
            raise FileExistsError(output)
        (stage / output.name).rename(output)
    return summaries


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="从已完成实验的框架轨迹独立复算并导出新报告")
    parser.add_argument("experiment", type=Path, help="含 comparison.json 的实验目录")
    parser.add_argument("--out", type=Path, required=True, help="新报告目录，不覆盖旧结果")
    parser.add_argument("--dataset", type=Path, help="同一基准的数据集清单或目录")
    args = parser.parse_args()
    try:
        summaries = rescore(args.experiment, args.out, dataset_path=args.dataset)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.exit(1, f"复评中止，{exc}\n")
    for item in summaries:
        print(item["mode"], item["successful_cases"], "/", item["cases"])
    print(args.out.expanduser().resolve() / "report.html")
