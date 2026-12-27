"""公开消息与离线断言的唯一装配点，不向 PublicTask 写入答案或未来输入。"""

import hashlib
import json
from pathlib import Path
import re

from .common import (
    BENCHMARK, FIELDS, IDS, SOURCES, STEPS, TEAMS, same_field, check_ledger, initial,
    milestone, natural, require, same_orders,
)
from .environment import _apply, current_event, initialize_state, parse_message, register_events


def _object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "JSON 有重复字段")
    return obj


def _invalid(token):
    raise ValueError(f"非法 JSON 数字 {token}")


def _json(raw):
    obj = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_object, parse_constant=_invalid)
    require(isinstance(obj, dict), "顶层须为 JSON 对象")
    return obj


def _digest(parts):
    h = hashlib.sha256()
    for raw in parts:
        h.update(len(raw).to_bytes(8, "big"))
        h.update(raw)
    return h.hexdigest()


def _data_dir(path):
    path = Path(path).resolve()
    if path.is_dir():
        return path if (path / "test.json").is_file() else path / "data"
    if path.name == "test.json":
        return path.parent
    spec = _json(path.read_bytes())
    require(spec.get("benchmark") == BENCHMARK and isinstance(spec.get("data_dir"), str),
            "请传入 dataset.json 清单、CampusBench100 目录或 data/test.json")
    return (path.parent / spec["data_dir"]).resolve()


def load_dataset(path):
    root = _data_dir(path)
    test, rules, gold = [(root / name).read_bytes() for name in ("test.json", "rules.txt", "gold.json")]
    public, answers = _json(test), _json(gold)
    instruction = rules.decode("utf-8-sig").strip()
    require(instruction and public.get("benchmark") == answers.get("benchmark") == BENCHMARK,
            "公开规则为空或数据版本不一致")
    for data in (public, answers):
        cases = data.get("cases")
        require(isinstance(cases, list) and all(isinstance(c, dict) for c in cases)
                and tuple(c.get("case_id") for c in cases) == IDS, "须按 01～100 提供完整用例")
    public_id = _digest((test, rules))
    cases = []
    for cid, pub, ref in zip(IDS, public["cases"], answers["cases"]):
        require(pub.get("title") == ref.get("title") and isinstance(pub.get("events"), list)
                and isinstance(ref.get("steps"), list)
                and len(pub["events"]) == len(ref["steps"]) == STEPS, f"{cid} 错配或缺步")
        task = {"case_id": cid, "instruction": instruction, "initial_state": initial(),
                "constraints": [{"benchmark": BENCHMARK, "public_id": public_id}],
                "required_steps": STEPS}
        success, memory = [], []
        for i, (e, s) in enumerate(zip(pub["events"], ref["steps"]), 1):
            mid = milestone(cid, i)
            require(isinstance(e, dict) and set(e) == {"step", "source", "text"}
                    and isinstance(s, dict) and natural(e["step"]) and natural(s.get("step"))
                    and e["step"] == s["step"] == i and isinstance(e["source"], str)
                    and e["source"] in SOURCES and s.get("source") == e["source"]
                    and isinstance(e["text"], str) and e["text"].strip(),
                    f"{mid} 来源、步号或消息格式无效")
            success.append({"id": "task:" + mid, "checkpoint_id": mid, "step": i,
                            "decision": s.get("decision"), "result": s.get("result")})
            memory.append({"id": "memory:" + mid, "checkpoint_id": mid, "step": i,
                           "expected": s.get("memory")})
        cases.append({"task": task, "oracle": {"success_checks": success, "memory_checks": memory}})
    register_events(public_id, public["cases"])
    dataset = {"dataset_id": BENCHMARK, "fingerprint": _digest((test, rules, gold)), "cases": cases}
    validate_dataset(dataset, {"max_steps": STEPS})
    return dataset


def checks(case):
    """每业务步一条业务断言和一条完整快照断言，总分母与模型输出无关。"""
    cid = case["task"]["case_id"]
    oracle = case.get("oracle")
    require(isinstance(oracle, dict), f"{cid} 缺少 oracle")
    success, memory = oracle.get("success_checks"), oracle.get("memory_checks")
    require(isinstance(success, list) and isinstance(memory, list)
            and len(success) == len(memory) == STEPS, f"{cid} 断言数量不符")
    for i, (s, m) in enumerate(zip(success, memory), 1):
        mid = milestone(cid, i)
        for row, prefix in ((s, "task:"), (m, "memory:")):
            require(isinstance(row, dict) and row.get("id") == prefix + mid
                    and row.get("checkpoint_id") == mid and natural(row.get("step"))
                    and row["step"] == i, f"{mid} 断言 ID 错误")
        require(s.get("decision") in ("accept", "reject", "ignore", "report")
                and isinstance(s.get("result"), dict) and isinstance(m.get("expected"), dict)
                and set(m["expected"]) == set(FIELDS), f"{mid} 标注缺失或不合法")
        check_ledger(m["expected"])
        check_ledger({**initial(), "qualified": sorted(TEAMS), "active": s["result"]})
        require(s["decision"] not in ("reject", "ignore") or s["result"] == {}, f"{mid} 非空结果")
    require(success[-1]["decision"] == "report"
            and same_orders(success[-1]["result"], memory[-1]["expected"]["active"]),
            f"{cid} 末步须全场对账")
    return success, memory


def validate_dataset(dataset, config):
    require(isinstance(dataset, dict) and dataset.get("dataset_id") == BENCHMARK
            and isinstance(dataset.get("fingerprint"), str)
            and re.fullmatch("[a-f0-9]{64}", dataset["fingerprint"]), "数据集标识或指纹错误")
    require(natural(config.get("max_steps")) and config["max_steps"] >= STEPS, "max_steps 至少 18")
    cases = dataset.get("cases")
    require(isinstance(cases, list) and len(cases) == len(IDS), "须使用完整 100 例")
    first = None
    for cid, case in zip(IDS, cases):
        require(isinstance(case, dict) and set(case) == {"task", "oracle"}, f"{cid} 用例结构错误")
        task = case["task"]
        require(isinstance(task, dict) and set(task) == {
            "case_id", "instruction", "initial_state", "constraints", "required_steps"
        } and task["case_id"] == cid, f"{cid} 编号错位或有多余字段")
        state = initialize_state(task)
        require(set(task["constraints"][0]) == {"public_id", "benchmark"}, "公开约束有多余字段")
        if first is None:
            first = (task["instruction"], task["constraints"])
        require(first == (task["instruction"], task["constraints"]), f"{cid} 规则或来源不一致")
        success, memory = checks(case)
        # 开跑前离线核对题目与断言。运行期只保留公开事件，不缓存答案或解析动作。
        ledger = initial()
        for i, (s, m) in enumerate(zip(success, memory)):
            e = current_event(task, {**state, "completed_steps": i})
            op = parse_message(e["source"], e["text"])
            decision, result = _apply(ledger, e["source"], op)
            require(s["decision"] == decision and same_orders(s["result"], result),
                    f"{cid} 第 {i+1} 步公开任务与业务断言不一致")
            require(all(same_field(k, m["expected"][k], ledger[k]) for k in FIELDS),
                    f"{cid} 第 {i+1} 步记忆断言与公开操作不符")
