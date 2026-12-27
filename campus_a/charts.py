"""同一组汇总数据输出为中文 CSV、可独立插入文档的 SVG 和离线网页。"""

import csv
from html import escape
from io import StringIO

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
RATES = {"task_success_rate", "memory_consistency", "large_call_ratio"}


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
    return f"{value:,}" if isinstance(value, int) else escape(str(value))


def chart(metrics):
    currency = escape(metrics[0]["currency"])
    n = len(metrics)
    height = 208 + 3 * (n * 42 + 60)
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
    panels = (("task_success_rate", "整例成功率"), ("memory_consistency", "记忆一致性"),
              ("total_cost", f"折算费用（{currency}）"), ("total_tokens", "总 Token"),
              ("large_call_ratio", "大模型调用占比"), ("model_calls", "模型调用次数"))
    for idx, (key, title) in enumerate(panels):
        x = 36 + (idx % 2) * 542
        y = 108 + (idx // 2) * (n * 42 + 60)
        maximum = 1 if key in RATES else max((r[key] or 0 for r in metrics), default=0) or 1
        parts.append(f'<rect x="{x}" y="{y}" width="526" height="{n*42+46}" rx="12" fill="white"/>')
        label(x + 18, y + 31, title, 18, 700)
        for j, row in enumerate(metrics):
            value, mode = row[key], row["mode"]
            line = y + 61 + 42 * j
            label(x + 18, line + 5, NAMES[mode], 15)
            if value is not None:
                for width, color in ((263, "#E6EDEE"), (263 * value / maximum, COLORS[mode])):
                    parts.append(f'<rect x="{x+109}" y="{line-7}" width="{width:.3f}" height="14" '
                                 f'rx="4" fill="{color}"/>')
            label(x + 507, line + 5, _value(key, value), 15, 600, "end")
    label(36, height-61, "比例条的满刻度为 100%。其余各项按当前各组已知最大值绘制。横线表示数据缺失或比例无定义。", 15)
    label(36, height-31, "整例成功要求 18 步业务全部正确且正常结束。每一步四项记忆均正确才计一次，回滚保留已提交的错误。", 15)
    return "".join(parts) + "</g></svg>"


def page(metrics, svg):
    headers = "".join(f'<th scope="col">{NAMES[r["mode"]]}</th>' for r in metrics)
    lines = []
    for key, name in COLUMNS[1:]:
        cells = "".join(f"<td>{_value(key, r[key])}</td>" for r in metrics)
        lines.append(f'<tr><th scope="row">{name}</th>{cells}</tr>')
    return ("""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>校园摄像机预约实验 · 结果对比</title><style>
body{font:16px/1.6 "Microsoft YaHei",sans-serif;color:#173348;margin:2rem auto;padding:0 3%;max-width:1140px}
svg{width:100%;height:auto;display:block}table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
td,th{padding:8px 14px;border-bottom:1px solid #dae5e9;text-align:right}
th:first-child{text-align:left}thead{background:#13384a;color:#fff}
p{color:#465e68}a{color:#006957}main{overflow:auto}@media print{body{margin:0;font-size:11px}tr,svg{break-inside:avoid}}
</style><main>""" + svg + """<h2>指标明细</h2>
<p>费用与用量按各次请求的日志累计，包含失败、重试和仲裁。缺失的计费量保留为空。
<a href="comparison.csv">下载 CSV</a>　<a href="comparison.svg">打开独立图表</a></p>
<table><thead><tr><th>指标</th>""" + headers + "</tr></thead><tbody>" +
            "".join(lines) + "</tbody></table></main></html>")
