"""CampusBench100 的业务类型与严格比较。只依赖 Python 标准库。"""

import re

BENCHMARK = "campus-100-v1.0"
IDS = tuple(f"{i:02d}" for i in range(1, 101))
STEPS = 18
MODES = ("All-Small", "All-Large", "Hybrid")
TEAMS = {"青队", "白队", "橙队"}
CAMERAS = {"A", "B", "C"}
SOURCES = TEAMS | {"设备处", "教务处", "交接便签", "审计员"}
FIELDS = ("active", "offline", "qualified", "closed")
ORDER = re.compile(r"R(?:0[1-9]|[1-9][0-9])")
STATUSES = {"completed", "running", "step_limit", "attempt_limit",
            "validation_failed", "model_error", "environment_error"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def natural(x):
    return type(x) is int and x >= 0


def initial():
    return {"active": {}, "offline": [], "qualified": ["青队"], "closed": []}


def milestone(cid, step):
    return f"{cid}:{step:02d}"


def same_orders(actual, expected):
    """避免 bool/float 和 int 在 Python 的 == 下被误判为相同。"""
    return (isinstance(actual, dict) and actual == expected
            and all(isinstance(row, list) and len(row) == 4
                    and type(row[2]) is int and type(row[3]) is int
                    for row in actual.values()))


def same_field(key, actual, expected):
    if key == "active":
        return same_orders(actual, expected)
    return (isinstance(actual, list) and all(isinstance(v, str) for v in actual)
            and sorted(actual) == sorted(expected))


def check_ledger(ledger):
    """检查已提交状态的一致性。允许 world 同时携带上一步处理结果。"""
    require(isinstance(ledger, dict) and all(k in ledger for k in FIELDS), "记忆缺字段")
    for k, domain in (("offline", CAMERAS), ("qualified", TEAMS), ("closed", None)):
        values = ledger[k]
        require(isinstance(values, list) and all(isinstance(v, str) for v in values)
                and len(set(values)) == len(values)
                and all(v in domain if domain else ORDER.fullmatch(v) for v in values),
                f"{k} 不是有效的集合列表")
    seen, counts = set(), dict.fromkeys(TEAMS, 0)
    require(isinstance(ledger["active"], dict), "active 格式错误")
    for oid, rec in ledger["active"].items():
        require(isinstance(oid, str) and ORDER.fullmatch(oid) and oid not in ledger["closed"]
                and isinstance(rec, list) and len(rec) == 4, "订单号或记录格式不合法")
        team, camera, start, end = rec
        require(isinstance(team, str) and team in TEAMS and isinstance(camera, str)
                and camera in CAMERAS and camera not in ledger["offline"]
                and (camera != "C" or team in ledger["qualified"])
                and natural(start) and natural(end) and 1 <= start <= end <= 8,
                f"{oid} 的队伍、设备、资格或时间不合法")
        counts[team] += 1
        require(counts[team] <= 2, f"{team} 超过两笔")
        for slot in range(start, end + 1):
            for owner in (team, camera):
                require((owner, slot) not in seen, f"{owner} 第 {slot} 节有冲突")
                seen.add((owner, slot))
