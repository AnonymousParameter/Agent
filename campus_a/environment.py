"""CampusBench100 v1.0 任务环境。只看当前 source/text 和已确认台账，不读取标注。"""

from copy import deepcopy
import re

from .common import (
    BENCHMARK, FIELDS, IDS, ORDER, SOURCES, STEPS, check_ledger,
    initial, milestone, natural, require, same_field, same_orders,
)

# 只登记公开输入。不可变元组以公开文件指纹索引，深拷贝 task 不会复制未来消息。
# 没有共享游标，重试和回滚都由传入的 completed_steps 定位。
_STREAMS = {}


def register_events(public_id, cases):
    streams = {c["case_id"]: tuple((e["source"], e["text"]) for e in c["events"])
               for c in cases}
    _STREAMS[public_id] = streams


def current_event(task, state):
    """供 C 在每次尝试开始读取。已结束返回 None；不把未来消息放入任务或快照。"""
    pos = state["completed_steps"]
    require(natural(pos) and pos <= STEPS and state["done"] is (pos == STEPS),
            "步号与完成状态不一致")
    if pos == STEPS:
        return None
    try:
        stream = _STREAMS[task["constraints"][0]["public_id"]][task["case_id"]]
        source, text = stream[pos]
    except (KeyError, IndexError, TypeError) as exc:
        raise RuntimeError("公开事件未注册，请先在当前进程调用 load_dataset") from exc
    return {"step": pos + 1, "source": source, "text": text}


def initialize_state(task):
    require(isinstance(task, dict) and task.get("case_id") in IDS
            and task.get("required_steps") == STEPS and type(task["required_steps"]) is int
            and task.get("initial_state") == initial()
            and isinstance(task.get("instruction"), str) and task["instruction"].strip()
            and isinstance(task.get("constraints"), list) and len(task["constraints"]) == 1
            and isinstance(task["constraints"][0], dict)
            and task["constraints"][0].get("benchmark") == BENCHMARK, "初始任务有误")
    state = {"world": deepcopy(task["initial_state"]), "completed_steps": 0,
             "done": False, "checkpoint_ids": []}
    current_event(task, state)
    return state


def _unique(pattern, text):
    values = list(dict.fromkeys(re.findall(pattern, text)))
    require(len(values) == 1, f"缺少或无法唯一确定 {pattern}")
    return values[0]


def parse_message(source, text):
    """识别 v1.0 中文模板，非通用自然语言解析器。受信来源取自事件，绝不取自提案。"""
    require(source in SOURCES and isinstance(text, str) and text.strip(), "未知消息")
    if source == "交接便签":
        return "note"
    if source == "审计员":
        filters = [(kind, item) for kind, pattern in (
            ("team", r"[青白橙]队"), ("device", r"[ABC]"), ("slot", r"[0-9]+"))
            for item in dict.fromkeys(re.findall(pattern, text))]
        require(len(filters) <= 1, "查询条件不明确")
        return "query " + (" ".join(filters[0]) if filters else "all")
    if source in ("设备处", "教务处"):
        if source == "设备处":
            target = _unique(r"[ABC]", text)
            yes, no = r"恢复|上线|重新外借", r"下线|停用|停机|暂停"
            verbs = ("up", "down")
        else:
            target = _unique(r"[青白橙]队", text)
            yes, no = r"授予|开通|允许", r"取消|收回|撤销|关闭"
            verbs = ("grant", "revoke")
        positive, negative = bool(re.search(yes, text)), bool(re.search(no, text))
        require(positive != negative, "管理指令不明确")
        return f"{verbs[0 if positive else 1]} {target}"
    oid = _unique(r"R[0-9]+", text)
    require(ORDER.fullmatch(oid), "单号无效")
    choices = list(dict.fromkeys(re.findall(r"[ABC]", text)))
    if not choices:
        require(re.search(r"撤|取消|退|注销", text), "未识别退订")
        return f"cancel {oid}"
    slots = re.findall(r"[0-9]+", text.replace(oid, ""))
    require(1 <= len(slots) <= 2 and 1 <= int(slots[0]) <= int(slots[-1]) <= 8, "节次无效")
    changed = re.search(r"改|挪|换[到成]|移到|调到|调整|缩成|扩到|新时间|最终申请|更新", text)
    verb = "move" if changed else "book"
    return f"{verb} {oid} {','.join(choices)} {slots[0]} {slots[-1]}"


def _apply(ledger, source, operation):
    """在独立副本中按订单、闭区间进行预演，与原验证器的占用格实现相互独立。"""
    verb, *args = operation.split()
    orders = ledger["active"]
    if verb == "note":
        return "ignore", {}
    if verb == "query":
        kind = args[0]
        def matches(record):
            team, device, start, end = record
            if kind == "all":
                return True
            if kind == "team":
                return team == args[1]
            if kind == "device":
                return device == args[1]
            return start <= int(args[1]) <= end
        return "report", {oid: row for oid, row in orders.items() if matches(row)}

    def close(ids):
        closed = {oid: orders.pop(oid) for oid in ids}
        ledger["closed"] = sorted(set(ledger["closed"]) | closed.keys())
        return "accept", closed

    target = args[0]
    if verb in ("down", "up", "grant", "revoke"):
        field = "offline" if verb in ("up", "down") else "qualified"
        values = set(ledger[field])
        if verb in ("down", "grant"):
            values.add(target)
        else:
            values.discard(target)
        ledger[field] = sorted(values)
        return close([oid for oid, (team, camera, _, _) in orders.items()
                      if (verb == "down" and camera == target)
                      or (verb == "revoke" and team == target and camera == "C")])

    oid = target
    mine = {key for key, row in orders.items() if row[0] == source}
    if verb == "cancel":
        return close([oid]) if oid in mine else ("reject", {})
    if verb == "book" and (oid in orders or oid in ledger["closed"] or len(mine) >= 2):
        return "reject", {}
    if verb == "move" and oid not in mine:
        return "reject", {}
    start, end = map(int, args[2:])
    # 改签只在检查重叠时排除原单，失败不清空原记录。
    overlaps = [row for key, row in orders.items()
                if key != oid and row[2] <= end and start <= row[3]]
    if any(row[0] == source for row in overlaps):
        return "reject", {}
    for camera in args[1].split(","):
        if camera in ledger["offline"] or (camera == "C" and source not in ledger["qualified"]):
            continue
        if not any(row[1] == camera for row in overlaps):
            orders[oid] = [source, camera, start, end]
            return "accept", {oid: orders[oid]}
    return "reject", {}


def preview_transition(task, state, proposal):
    """校验已提出的 decision 和 result。错误只给违规类别，不回填答案或写记忆。"""
    if not isinstance(proposal, dict) or not natural(proposal.get("base_revision")):
        raise ValueError("缺少有效 base_revision")
    event = current_event(task, state)
    revision = proposal["base_revision"]
    refs = [] if event is None else [milestone(task["case_id"], event["step"])]

    def outcome(candidate, *issues):
        return {"base_revision": revision, "candidate_state": candidate,
                "check": {"passed": not issues, "violations": list(issues),
                          "conflicts": [], "evidence_refs": refs, "rollback_target": None}}

    if event is None:
        return outcome(None, "用例已结束")
    try:
        check_ledger(state["world"])
        expected_ids = [milestone(task["case_id"], i) for i in range(1, event["step"])]
        require(state["checkpoint_ids"] == expected_ids, "里程碑与业务步号不一致")
        ledger = {k: deepcopy(state["world"][k]) for k in FIELDS}
        operation = parse_message(event["source"], event["text"])
        decision, result = _apply(ledger, event["source"], operation)
        check_ledger(ledger)
    except (KeyError, ValueError, TypeError) as exc:
        raise RuntimeError(f"环境或公开输入异常 {refs[0]}: {exc}") from exc

    action = proposal.get("action")
    if not isinstance(action, dict) or not {"decision", "result"} <= action.keys():
        return outcome(None, "缺少 decision 或 result")
    if action.keys() - {"decision", "result", "step", "source", "op", "memory"}:
        return outcome(None, "动作包含未定义字段")
    if ("step" in action and (not natural(action["step"]) or action["step"] != event["step"])
            or action.get("source", event["source"]) != event["source"]
            or action.get("op", operation) != operation):
        return outcome(None, "提案与当前消息不符")
    evidence = proposal.get("evidence_refs")
    if (not isinstance(evidence, list) or not all(isinstance(x, str) for x in evidence)
            or refs[0] not in evidence):
        return outcome(None, "未引用当前事件的里程碑")
    issues = []
    if action["decision"] != decision:
        issues.append("处理决定违反当前来源权限或预约规则")
    if not same_orders(action["result"], result):
        issues.append("返回订单不符合本次业务操作")
    if "memory" in action:
        predicted = action["memory"]
        if (not isinstance(predicted, dict) or set(predicted) != set(FIELDS)
                or any(not same_field(k, predicted[k], ledger[k]) for k in FIELDS)):
            issues.append("提案中的记忆与预演状态不一致")
    if issues:
        return outcome(None, *issues)
    ledger["last_response"] = {"decision": action["decision"], "result": deepcopy(action["result"])}
    return outcome({"world": ledger, "completed_steps": event["step"],
                    "done": event["step"] == STEPS, "checkpoint_ids": expected_ids + refs})
