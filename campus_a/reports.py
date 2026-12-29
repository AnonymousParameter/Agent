"""只在正式计分完成后导出；不写标准答案，避免覆盖既有实验。"""

import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from .charts import COLUMNS, chart, csv_text, page
from .common import BENCHMARK, IDS, MODES, STEPS, require
from .scoring import aggregate_metrics, inspect_case

DETAILS = (("case_id", "用例"), ("success", "整例成功"), ("steps_ok", "业务正确步数"),
           ("memory_passed", "记忆正确步数"), ("first_task", "首次业务错步"),
           ("first_memory", "首次记忆错步"), ("missing", "缺步数"), ("status", "终态"))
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
    return {"case_id": cid, "status": result["status"], "success": scores["success"],
            "steps_ok": sum(x["task_ok"] for x in details),
            "memory_passed": scores["memory_passed"], "first_task": first("task_ok"),
            "first_memory": first("memory_ok"), "missing": sum(x["missing"] for x in details)}


def save_mode_results(output_dir, experiment_id, mode, dataset, config, results, cases, metrics):
    require(mode in MODES and dataset["dataset_id"] == BENCHMARK
            and tuple(c["task"]["case_id"] for c in dataset["cases"]) == IDS
            and tuple(c["case_id"] for c in cases) == IDS, "正式导出需要相同顺序的 100 例")
    require(aggregate_metrics(mode, results, cases, config) == metrics, "汇总与轨迹不一致")
    root = _folder(output_dir, experiment_id)
    dest = root / mode
    if dest.exists():
        raise FileExistsError(dest)
    metadata = {"experiment_id": experiment_id, "mode": mode, "dataset_id": dataset["dataset_id"],
                "fingerprint": dataset["fingerprint"], "case_ids": list(IDS), "config": _config(config)}
    summaries, diagnostics = [], []
    fields = {}
    for case, row, result in zip(dataset["cases"], cases, results):
        score, details = inspect_case(case, result)
        require(score == row, "逐例分数与轨迹不一致")
        cid = row["case_id"]
        summaries.append(_summary(cid, result, row, details))
        diagnostics.append({"case_id": cid, "errors": [x for x in details
                            if not x["task_ok"] or not x["memory_ok"]]})
        for step in details:
            for field in step["wrong_fields"]:
                fields[field] = fields.get(field, 0) + 1
    extra = {"step_accuracy": sum(s["steps_ok"] for s in summaries) / (len(IDS) * STEPS),
             "missing_steps": sum(s["missing"] for s in summaries),
             "wrong_memory_steps_by_field": fields}
    with TemporaryDirectory(prefix=".mode-", dir=root) as tmp:
        stage = Path(tmp) / mode
        stage.mkdir()
        _write(stage / "metadata.json", metadata)
        _write(stage / "metrics.json", {"summary": metrics, "cases": cases,
                                       "diagnostics": diagnostics, "extra": extra})
        (stage / "cases.csv").write_text(csv_text(DETAILS, summaries), encoding="utf-8-sig", newline="")
        # 按用例流式写出，避免复制整批长轨迹。原始轨迹不含 oracle。
        with (stage / "trace.json").open("x", encoding="utf-8", newline="\n") as fp:
            dump = lambda v: json.dumps(v, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            fp.write('{"benchmark":' + dump(BENCHMARK) + ',"mode":' + dump(mode)
                     + ',"fingerprint":' + dump(dataset["fingerprint"]) + ',"results":[')
            for index, result in enumerate(results):
                fp.write((",\n" if index else "\n") + dump(_clean(result)))
            fp.write("\n]}\n")
        stage.rename(dest)


def save_comparison(output_dir, experiment_id, metrics):
    require(metrics and len(metrics) == len({m["mode"] for m in metrics})
            and all(m["mode"] in MODES for m in metrics), "模式缺失、重复或非法")
    root = _folder(output_dir, experiment_id)
    baseline = None
    for m in metrics:
        folder = root / m["mode"]
        meta = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
        scores = json.loads((folder / "metrics.json").read_text(encoding="utf-8"))
        require(scores["summary"] == m and meta["mode"] == m["mode"]
                and meta["experiment_id"] == experiment_id and meta["dataset_id"] == BENCHMARK
                and meta["case_ids"] == list(IDS) and meta["config"]["currency"] == m["currency"]
                and m["cases"] == len(IDS) and m["memory_total"] == len(IDS) * STEPS,
                "汇总指标、币种、样本或分母与已落盘结果不一致")
        signature = (meta["fingerprint"], meta["config"])
        if baseline is None:
            baseline = signature
        require(signature == baseline, "实验数据指纹或公共配置不一致，无法公平比较")
    names = ("comparison.csv", "comparison.svg", "report.html", "comparison.json")
    for name in names:
        if (root / name).exists():
            raise FileExistsError(root / name)
    with TemporaryDirectory(prefix=".compare-", dir=root) as temp:
        stage = Path(temp)
        _write(stage / "comparison.json", {"experiment_id": experiment_id, "benchmark": BENCHMARK,
               "fingerprint": baseline[0], "metrics": metrics})
        svg = chart(metrics)
        (stage / "comparison.csv").write_text(csv_text(COLUMNS, metrics), encoding="utf-8-sig", newline="")
        (stage / "comparison.svg").write_text(svg, encoding="utf-8")
        (stage / "report.html").write_text(page(metrics, svg), encoding="utf-8")
        for name in names:
            (stage / name).rename(root / name)
