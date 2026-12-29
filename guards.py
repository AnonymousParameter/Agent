"""跨模块纯校验，避免模型、调度器和日志之间的循环导入。"""
import json
import math
import re
from typing import get_args
from urllib.parse import urlsplit

from contracts import JSONObject, Mode, ModelSpec


def json_object(value: object) -> JSONObject:
    result = json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    if not isinstance(result, dict):
        raise ValueError("要求 JSON 对象")
    return result


def validate_spec(spec):
    if not isinstance(spec, dict) or ModelSpec.__required_keys__ - spec.keys():
        raise ValueError("模型字段不完整")
    if spec.keys() - ModelSpec.__annotations__.keys():
        raise ValueError("模型配置含未知字段，密钥只能用 api_key_env 指定环境变量名")
    provider, key_env = spec["provider"], spec["api_key_env"]
    if provider == "ollama":
        if key_env is not None or "enable_thinking" in spec:
            raise ValueError("Ollama 不使用 api_key_env 或 enable_thinking")
    elif provider == "openai_compatible":
        if not isinstance(key_env, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", key_env):
            raise ValueError("api_key_env 必须是环境变量名")
        if "enable_thinking" in spec and type(spec["enable_thinking"]) is not bool:
            raise ValueError("enable_thinking 必须是布尔值")
    else:
        raise ValueError("模型服务须为 ollama 或 openai_compatible")
    name = spec["model_id"]
    if not isinstance(name, str) or not name or any(c.isspace() for c in name):
        raise ValueError("模型名称不能为空或含空白")
    endpoint = spec["endpoint"]
    if not isinstance(endpoint, str) or any(c.isspace() for c in endpoint):
        raise ValueError("模型地址格式错误")
    url = urlsplit(endpoint)
    if (url.scheme not in ("http", "https") or not url.hostname
            or url.username is not None or url.port == 0 or url.query or url.fragment
            or url.path.rstrip("/").endswith(("/api/chat", "/chat/completions"))):
        raise ValueError("endpoint 应为服务基础地址，不含认证信息、查询串或请求路径")
    if provider == "openai_compatible" and url.scheme != "https" and url.hostname not in (
            "localhost", "127.0.0.1", "::1"):
        raise ValueError("远程 API 必须通过 HTTPS 调用")
    for key in ("input_price_per_million", "output_price_per_million"):
        price = spec[key]
        if price is not None and (type(price) not in (int, float)
                                  or price < 0 or not math.isfinite(price)):
            raise ValueError(f"{key} 必须为非负有限数或 null")


def validate_call(trace, context, role, purpose, tier):
    mode = context["mode"]
    if mode not in get_args(Mode) or any(
        context[k] != trace[k] for k in ("run_id", "case_id", "mode")
    ):
        raise ValueError("调用归属不符")
    purposes = {"planner": "plan", "executor": "execute",
                "reviewer": "review", "arbitrator": "arbitrate"}
    if role not in purposes or purposes[role] != purpose:
        raise ValueError("角色与调用目的不符")
    if role == "arbitrator" and mode != "Hybrid":
        raise ValueError("固定模式不能仲裁")
    expected = "large" if mode == "All-Large" or role == "arbitrator" else "small"
    if tier != expected:
        raise ValueError("模型档位与实验策略不符")
    for k, minimum in (("step", 1), ("attempt", 1), ("base_revision", 0)):
        if type(context.get(k)) is not int or context[k] < minimum:
            raise ValueError(f"非法调用字段 {k}")
    if trace["events"]:
        last = trace["events"][-1]
        if last["event"] == "finish" or context["base_revision"] != last["revision"]:
            raise ValueError("调用已结束或版本不一致")
        if last["event"] != "init" and (context["step"], context["attempt"]) != (
                last["step"], last["attempt"]):
            raise ValueError("调用与当前尝试不匹配")