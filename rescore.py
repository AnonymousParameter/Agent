"""离线复评框架保存的轨迹；原生 CampusBench 格式仍用原包 evaluate.py。"""

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
from tasks import load_dataset
from evaluation import aggregate_metrics, evaluate_case, save_comparison, save_mode_results


def rescore(experiment, output):
    dataset = load_dataset(ROOT / "data" / "dataset.json")
    manifest = json.loads((experiment / "comparison.json").read_text(encoding="utf-8"))
    modes = [m["mode"] for m in manifest["metrics"]]
    if (not modes or len(set(modes)) != len(modes)
            or not set(modes) <= {"All-Small", "All-Large", "Hybrid"}):
        raise ValueError("无效的实验模式列表")
    if output.exists():
        raise FileExistsError(f"请选用未存在的新目录 {output}")
    summaries = []
    for mode in modes:
        folder = experiment / mode
        trace = json.loads((folder / "trace.json").read_text(encoding="utf-8"))
        meta = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
        if not (trace["mode"] == meta["mode"] == mode
                and trace["benchmark"] == meta["dataset_id"] == dataset["dataset_id"]
                and trace["fingerprint"] == meta["fingerprint"] == dataset["fingerprint"]
                == manifest["fingerprint"]):
            raise ValueError(f"{mode} 模式、版本或指纹不一致")
        results, config = trace["results"], meta["config"]
        scores = [evaluate_case(c, r) for c, r in zip(dataset["cases"], results, strict=True)]
        summary = aggregate_metrics(mode, results, scores, config)
        save_mode_results(output.parent, output.name, mode, dataset, config, results, scores, summary)
        summaries.append(summary)
    save_comparison(output.parent, output.name, summaries)
    return summaries


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="从已完成实验的框架轨迹独立复算并导出新报告")
    parser.add_argument("experiment", type=Path, help="含 comparison.json 的实验目录")
    parser.add_argument("--out", type=Path, required=True, help="新报告目录，不覆盖旧结果")
    args = parser.parse_args()
    for item in rescore(args.experiment.resolve(), args.out.resolve()):
        print(item["mode"], item["successful_cases"], "/", item["cases"])
    print(args.out.resolve() / "report.html")
