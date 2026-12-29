"""只在正式计分完成后导出；不写标准答案，避免覆盖既有实验。"""

import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from .charts import COLUMNS, DIAGNOSTIC_COLUMNS, chart, csv_text, page
from .common import BENCHMARK, IDS, MODES, STEPS, require
from .integrity import same_json, trace_digest, validate_trace
from .process import PROCESS_COLUMNS, combine_process, process_case
from .scoring import aggregate_metrics, inspect_case

DETAILS = (("case_id", "用例"), ("success", "整例成功"), ("steps_ok", "业务正确步数"),
           ("memory_passed", "记忆正确步数"), ("first_task", "首次业务失分步"),
           ("first_memory", "首次记忆失分步"), ("missing", "缺步数"), ("status", "终态"),
           ("committed_memory_errors", "已提交记忆错步数"),
           ("first_committed_error", "首次已提交记忆错步")) + PROCESS_COLUMNS
FORBIDDEN = {"oracle", "gold", "gold_json", "success_checks", "memory_checks", "api_key",
             "apikey", "authorization", "password", "secret", "access_token", "api_secret",
             "refresh_token", "token", "headers", "endpoint"}


def _clean(obj):
    """日志按契约应已脱敏。导出时再剔除常见密钥、认证头和答案字段。"""
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()
                if k.lower().replace("-", "_") not in FORBIDDEN}
    if isinstance(obj, list):
        return [_clean(v) for v in obj]
    if isinstance(obj, str):
        return re.sub(r"(?i)\b(?:Bearer\s+[\w.~+/-]+=*|sk-[\w-]{8,})", "[已脱敏]", obj)
    return obj


def _write(path, obj):
    with path.open("x", encoding="utf-8", newline="\n") as fp:
        json.dump(obj, fp, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        fp.write("\n")


def _folder(root, experiment):
    require(isinstance(experiment, str) and re.fullmatch(r"[\w-][\w.-]*", experiment)
            and not experiment.endswith("."), "实验 ID 不能包含路径或特殊后缀")
    path = Path(root) / experiment
    path.mkdir(parents=True, exist_ok=True)
    return path


def _config(config):
    safe = {k: config[k] for k in ("seed", "max_steps", "max_attempts_per_step",
            "uncertainty_threshold", "memory_context_budget", "currency") if k in config}
    for key in ("small_model", "large_model"):
        spec = config.get(key, {})
        safe[key] = {k: spec[k] for k in ("model_id", "provider", "input_price_per_million",
                     "output_price_per_million", "enable_thinking") if k in spec}
    return _clean(safe)


def _summary(cid, result, scores, details):
    def first(key):
        return next((x["step"] for x in details if not x[key]), None)
    wrong = [x["step"] for x in details if not x["missing"] and not x["memory_ok"]]
    return {"case_id": cid, "status": result["status"], "success": scores["success"],
            "steps_ok": sum(x["task_ok"] for x in details),
            "memory_passed": scores["memory_passed"], "first_task": first("task_ok"),
            "committed_memory_errors": len(wrong), "first_committed_error": wrong[0] if wrong else None,
            "first_memory": first("memory_ok"), "missing": sum(x["missing"] for x in details)}


def save_mode_results(output_dir, experiment_id, mode, dataset, config, results, cases, metrics,
                      *, source_experiment_id=None):
    require(mode in MODES and dataset["dataset_id"] == BENCHMARK
            and tuple(c["task"]["case_id"] for c in dataset["cases"]) == IDS
            and tuple(c["case_id"] for c in cases) == IDS, "正式导出需要相同顺序的 100 例")
    require(same_json(aggregate_metrics(mode, results, cases, config), metrics), "汇总与轨迹不一致")
    source = experiment_id if source_experiment_id is None else source_experiment_id
    root = _folder(output_dir, experiment_id)
    dest = root / mode
    if dest.exists():
        raise FileExistsError(dest)
    metadata = {"experiment_id": experiment_id, "source_experiment_id": source,
                "mode": mode, "dataset_id": dataset["dataset_id"],
                "fingerprint": dataset["fingerprint"], "case_ids": list(IDS), "config": _config(config)}
    summaries, diagnostics = [], []
    fields = {}
    for case, row, result in zip(dataset["cases"], cases, results):
        validate_trace(result, source, task=case["task"])
        score, details = inspect_case(case, result)
        require(same_json(score, row), "逐例分数与轨迹不一致")
        cid = row["case_id"]
        try:
            process = process_case(case, result, details)
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ValueError(f"{mode} {cid} 过程日志不完整") from exc
        summaries.append({**_summary(cid, result, row, details), **process})
        diagnostics.append({"case_id": cid, "process": process, "errors": [x for x in details
                            if not x["task_ok"] or not x["memory_ok"]]})
        for step in details:
            for field in step["wrong_fields"]:
                fields[field] = fields.get(field, 0) + 1
    missing = sum(s["missing"] for s in summaries)
    covered = len(IDS) * STEPS - missing
    process = combine_process(summaries)
    extra = {"step_accuracy": sum(s["steps_ok"] for s in summaries) / (len(IDS) * STEPS),
             "missing_steps": missing, "committed_steps": covered,
             "committed_memory_errors": sum(s["committed_memory_errors"] for s in summaries),
             "committed_memory_accuracy": metrics["memory_passed"] / covered if covered else None,
             "needs_review": bool(process["service_errors"] or process["environment_errors"]),
             "wrong_memory_steps_by_field": fields}
    with TemporaryDirectory(prefix=".mode-", dir=root) as tmp:
        stage = Path(tmp) / mode
        stage.mkdir()
        _write(stage / "metrics.json", {"summary": metrics, "process": process, "cases": cases,
                                       "diagnostics": diagnostics, "extra": extra})
        (stage / "cases.csv").write_text(csv_text(DETAILS, summaries), encoding="utf-8-sig", newline="")
        # 按用例流式写出，避免复制整批长轨迹。原始轨迹不含 oracle。
        with (stage / "trace.json").open("x", encoding="utf-8", newline="\n") as fp:
            dump = lambda v: json.dumps(v, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            fp.write('{"experiment_id":' + dump(experiment_id) + ',"source_experiment_id":' + dump(source)
                     + ',"benchmark":' + dump(BENCHMARK) + ',"mode":' + dump(mode)
                     + ',"fingerprint":' + dump(dataset["fingerprint"]) + ',"results":[')
            for index, result in enumerate(results):
                fp.write((",\n" if index else "\n") + dump(_clean(result)))
            fp.write("\n]}\n")
        metadata["trace_sha256"] = trace_digest(stage / "trace.json")
        _write(stage / "metadata.json", metadata)
        stage.rename(dest)


def save_comparison(output_dir, experiment_id, metrics):
    require(metrics and len(metrics) == len({m["mode"] for m in metrics})
            and all(m["mode"] in MODES for m in metrics), "模式缺失、重复或非法")
    root = _folder(output_dir, experiment_id)
    baseline = None
    process_rows, display = [], []
    for m in metrics:
        folder = root / m["mode"]
        meta = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
        scores = json.loads((folder / "metrics.json").read_text(encoding="utf-8"))
        require(meta["trace_sha256"] == trace_digest(folder / "trace.json"),
                f"{m['mode']} 保存后轨迹发生变化")
        require(same_json(scores["summary"], m) and meta["mode"] == m["mode"]
                and meta["experiment_id"] == experiment_id and meta["dataset_id"] == BENCHMARK
                and meta["case_ids"] == list(IDS) and meta["config"]["currency"] == m["currency"]
                and m["cases"] == len(IDS) and m["memory_total"] == len(IDS) * STEPS,
                "汇总指标、币种、样本或分母与已落盘结果不一致")
        signature = [meta["fingerprint"], meta["config"], meta["source_experiment_id"]]
        if baseline is None:
            baseline = signature
        require(same_json(signature, baseline), "原始实验、数据指纹或公共配置不一致，无法公平比较")
        diagnostics = {k: scores["extra"][k] for k, _ in DIAGNOSTIC_COLUMNS}
        process_rows.append({"mode": m["mode"], **diagnostics, **scores["process"]})
        display.append({**m, **process_rows[-1]})
    names = ("comparison.csv", "comparison.svg", "report.html", "comparison.json")
    for name in names:
        if (root / name).exists():
            raise FileExistsError(root / name)
    with TemporaryDirectory(prefix=".compare-", dir=root) as temp:
        stage = Path(temp)
        _write(stage / "comparison.json", {"experiment_id": experiment_id, "source_experiment_id": baseline[2],
               "benchmark": BENCHMARK, "fingerprint": baseline[0], "metrics": metrics, "process": process_rows})
        svg = chart(display)
        columns = COLUMNS + DIAGNOSTIC_COLUMNS + PROCESS_COLUMNS
        (stage / "comparison.csv").write_text(csv_text(columns, display), encoding="utf-8-sig", newline="")
        (stage / "comparison.svg").write_text(svg, encoding="utf-8")
        (stage / "report.html").write_text(page(display, svg), encoding="utf-8")
        for name in names:
            (stage / name).rename(root / name)
