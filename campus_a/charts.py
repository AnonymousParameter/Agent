"""同一组汇总数据输出为中文 CSV、可独立插入文档的 SVG 和离线网页。"""

import csv
from html import escape
from io import StringIO

from .process import PROCESS_COLUMNS, PROCESS_RATES

NAMES = {"All-Small": "全小模型", "All-Large": "全大模型", "Hybrid": "混合调度"}
COLORS = {"All-Small": "#286D87", "All-Large": "#76549D", "Hybrid": "#087860"}
COLUMNS = (
    ("mode", "运行模式"), ("cases", "用例数"), ("successful_cases", "成功用例"),
    ("task_success_rate", "任务成功率"), ("memory_consistency", "记忆一致性"),
    ("memory_passed", "正确快照"), ("memory_total", "快照总数"),
    ("model_calls", "总调用"), ("large_calls", "大模型调用"), ("large_call_ratio", "大模型占比"),
    ("total_input_tokens", "输入 Token"), ("total_output_tokens", "输出 Token"),
    ("total_tokens", "总 Token"), ("total_cost", "折算费用"), ("currency", "币种"),
    ("missing_input_usage_calls", "缺输入用量"), ("missing_output_usage_calls", "缺输出用量"),
    ("missing_cost_calls", "缺费用"),
)
DIAGNOSTIC_COLUMNS = (
    ("step_accuracy", "逐步业务正确率"), ("missing_steps", "缺步数"),
    ("committed_steps", "有快照的业务步数"), ("committed_memory_errors", "已提交记忆错步数"),
    ("committed_memory_accuracy", "有快照步的记忆正确率"), ("needs_review", "需排查服务或环境"),
)
RATES = {"task_success_rate", "memory_consistency", "large_call_ratio",
         "step_accuracy", "committed_memory_accuracy"} | PROCESS_RATES


def csv_text(columns, rows):
    buffer = StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow([title for _, title in columns])
    for row in rows:
        cells = []
        for key, _ in columns:
            value = row[key]
            if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                value = "'" + value
            cells.append(value)
        writer.writerow(cells)
    return buffer.getvalue()


def _value(key, value):
    if value is None:
        return "—"
    if key in RATES:
        return f"{value:.2%}"
    if key == "total_cost":
        return f"{value:,.8g}"
    if type(value) is bool:
        return "是" if value else "否"
    return f"{value:,}" if isinstance(value, int) else escape(str(value))


def chart(metrics):
    currency = escape(metrics[0]["currency"])
    n = len(metrics)
    height = 208 + 4 * (n * 42 + 60)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1140 {height}" '
             f'width="1140" height="{height}" role="img" aria-labelledby="title">',
             '<title id="title">CampusBench100 开销与效果对比</title>',
             '<rect width="100%" height="100%" fill="#F4F7F7"/>',
             '<g font-family="Microsoft YaHei, PingFang SC, sans-serif" fill="#173348">']
    def label(x, y, content, size=16, weight=400, anchor="start"):
        parts.append(f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-size="{size}" '
                     f'font-weight="{weight}">{content}</text>')
    label(36, 47, "校园摄像机预约实验 · 开销与效果", 28, 700)
    label(36, 80, f"CampusBench100　每组 {metrics[0]['cases']} 例　每例 18 步　共 {n} 种模式", 16)
    if any(r.get("needs_review") for r in metrics):
        label(1104, 47, "需核查模型服务或环境异常", 18, 700, "end")
    panels = (("task_success_rate", "整例成功率"), ("memory_consistency", "记忆一致性"),
              ("first_memory_accuracy", "首个可解析提案的记忆正确率"), ("missing_steps", "缺步数"),
              ("total_cost", f"折算费用（{currency}）"), ("total_tokens", "总 Token"),
              ("large_call_ratio", "大模型调用占比"), ("model_calls", "模型调用次数"))
    for idx, (key, title) in enumerate(panels):
        x = 36 + (idx % 2) * 542
        y = 108 + (idx // 2) * (n * 42 + 60)
        maximum = 1 if key in RATES else max((r.get(key) or 0 for r in metrics), default=0) or 1
        parts.append(f'<rect x="{x}" y="{y}" width="526" height="{n*42+46}" rx="12" fill="white"/>')
        label(x + 18, y + 31, title, 18, 700)
        for j, row in enumerate(metrics):
            value, mode = row.get(key), row["mode"]
            line = y + 61 + 42 * j
            label(x + 18, line + 5, NAMES[mode], 15)
            if value is not None:
                for width, color in ((263, "#E6EDEE"), (263 * value / maximum, COLORS[mode])):
                    parts.append(f'<rect x="{x+109}" y="{line-7}" width="{width:.3f}" height="14" '
                                 f'rx="4" fill="{color}"/>')
            label(x + 507, line + 5, _value(key, value), 15, 600, "end")
    label(36, height-61, "比例条的满刻度为 100%。其余各项按当前各组已知最大值绘制。横线表示数据缺失或比例无定义。", 15)
    label(36, height-31, "记忆一致性按每组 1,800 步计算，缺步计错。首提案正确率只统计有可解析执行提案的业务步。", 15)
    return "".join(parts) + "</g></svg>"


def page(metrics, svg):
    headers = "".join(f'<th scope="col">{NAMES[r["mode"]]}</th>' for r in metrics)
    lines = []
    sections = (("任务与记忆", COLUMNS[1:7] + DIAGNOSTIC_COLUMNS[:5]),
                ("首次提案与纠错", PROCESS_COLUMNS[:12]),
                ("调度与摘要", PROCESS_COLUMNS[12:19]),
                ("服务与日志", DIAGNOSTIC_COLUMNS[5:] + PROCESS_COLUMNS[19:]),
                ("用量与费用", COLUMNS[7:]))
    for title, columns in sections:
        lines.append(f'<tr class="group"><th colspan="{len(metrics)+1}">{title}</th></tr>')
        for key, name in columns:
            cells = "".join(f"<td>{_value(key, r.get(key))}</td>" for r in metrics)
            lines.append(f'<tr><th scope="row">{name}</th>{cells}</tr>')
    warnings = []
    for row in metrics:
        name = NAMES[row["mode"]]
        if row.get("needs_review"):
            warnings.append(f"{name}检测到 {row['service_errors']} 次服务异常、"
                            f"{row['environment_errors']} 个环境错误用例。请核实后再解读分数。")
    if any(r["total_cost"] is None for r in metrics):
        warnings.append("部分费用未知，请勿按零费用计算节费率。")
    if not any(r.get("summary_views") for r in metrics):
        warnings.append("本批次未触发记忆摘要，无法根据本次结果判断压缩收益。")
    notices = "".join(f'<p class="notice">{msg}</p>' for msg in warnings)
    return ("""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>校园摄像机预约实验 · 结果对比</title><style>
body{font:16px/1.6 "Microsoft YaHei",sans-serif;color:#173348;margin:2rem auto;padding:0 3%;max-width:1140px}
svg{width:100%;height:auto;display:block}table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
td,th{padding:8px 14px;border-bottom:1px solid #dae5e9;text-align:right}
th:first-child{text-align:left}thead{background:#13384a;color:#fff}
.group th{background:#e3efed;color:#095e54;padding-top:12px}.notice{border-left:4px solid #a76110;padding:8px 16px;background:#fff6e8;color:#723c02}
p{color:#465e68;line-height:1.75}a{color:#006957}main{overflow:auto}@media print{body{margin:0;font-size:11px}tr,svg{break-inside:avoid}}
</style><main>""" + svg + notices + """<h2>指标明细</h2>
<p>每步只取第一个可解析的执行提案，未产出提案会降低覆盖率。错误拦截率以首提案记忆错误步数为分母，
纠正提交率以已拦截步数为分母。仲裁请求提交率包括对原案的接受和修正。分母为零时显示横线。</p>
<p>缺步在正式评分中失分，单独列出。有快照的业务步按里程碑去重，回滚后仍保留曾经提交的错误。
网关接收成功后仍可能发生格式错误，请结合错误事件检查。</p>
<p>费用与用量按各次请求的日志累计，包含失败、重试和仲裁。缺失的计费量保留为空。
<a href="comparison.csv">下载 CSV</a>　<a href="comparison.svg">打开独立图表</a></p>
<table><thead><tr><th>指标</th>""" + headers + "</tr></thead><tbody>" +
            "".join(lines) + "</tbody></table></main></html>")
