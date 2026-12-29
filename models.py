"""大小模型统一网关。
职责：抽象模型供应商、调用结果及用量/费用归一化；不决定路由。
依赖：contracts.py、evaluation.py（仅记录调用，不参与评分）。
位置：所有 Agent 与实际模型之间的唯一调用入口。"""

from __future__ import annotations

import os
from math import isfinite
from uuid import uuid4

import requests

from contracts import (
    CallContext,
    Config,
    ModelCall,
    ModelRequest,
    ModelResponse,
    ModelSpec,
    Tier,
    TraceLog,
    Usage,
)
from evaluation import record_model_call
from guards import validate_call, validate_spec


class ModelServiceError(RuntimeError):
    """远程服务不可用或配置错误，中止批次，避免把故障当作模型答错。"""


class ModelAccountingError(RuntimeError):
    """账单写入失败时中止实验，禁止自动重试。"""
    
def resolve_model(tier: Tier, config: Config) -> ModelSpec:
    """由抽象模型档位取得具体模型配置。

    参数:
        tier (Tier): small 或 large，必须由调度器选定。
        config (Config): 统一模型规格、价格与币种。
    返回值:
        ModelSpec: 对应 provider/model_id 等规格的独立只读视图或副本。
    逻辑步骤:
        1. 匹配模型档位。
        2. 核验标识与供应商配置是否完整；不实际连接或读取密钥。
    """
    if tier == "small":
        model = config["small_model"]
    elif tier == "large":
        model = config["large_model"]
    else:
        raise ValueError(f"无效的模型档位：{tier}")

    validate_spec(model)
    return model.copy()


def normalize_usage(raw_usage: dict[str, int | float | None], spec: ModelSpec, currency: str) -> Usage:
    """统一模型用量和折算费用格式。

    参数:
        raw_usage (dict[str, int | float | None]): 供应商返回的用量字段；缺失允许 None。
        spec (ModelSpec): 实际调用模型的每百万输入/输出 Token 单价。
        currency (str): 配置统一币种。
    返回值:
        Usage: 输入 Token、输出 Token、折算费用、币种；未知值为 None。
    """
    def count(value: object) -> int | None:
        return value if type(value) is int and value >= 0 else None

    input_tokens = count(raw_usage.get("input_tokens"))
    output_tokens = count(raw_usage.get("output_tokens"))
    input_price = spec["input_price_per_million"]
    output_price = spec["output_price_per_million"]
    cost = None
    if (input_tokens is not None and output_tokens is not None
            and input_price is not None and output_price is not None):
        try:
            value = (input_tokens * input_price + output_tokens * output_price) / 1_000_000
            if isfinite(value) and value >= 0:
                cost = value
        except OverflowError:
            cost = None
    
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost": cost,
        "currency": currency
    }


def _api_key(spec: ModelSpec) -> str:
    name = spec["api_key_env"]
    key = os.environ.get(name, "") if name else ""
    if not key or not key.isascii() or not key.isprintable() or " " in key:
        raise ModelServiceError(f"请在运行环境中设置有效的 {name}，不要写入配置文件")
    return key


def check_credentials(config: Config) -> None:
    """在批次开始前检查所需档位，避免先运行小模型再发现缺少大模型凭据。"""
    for tier, fixed_mode in (("small", "All-Small"), ("large", "All-Large")):
        if fixed_mode in config["modes"] or "Hybrid" in config["modes"]:
            spec = resolve_model(tier, config)
            if spec["provider"] == "openai_compatible":
                _api_key(spec)


def invoke_model(request: ModelRequest, context: CallContext, config: Config, trace: TraceLog) -> ModelResponse:
    """提供唯一物理模型调用入口，包含审计记账契约。

    参数:
        request (ModelRequest): role、purpose、tier、公开 payload；不包含 oracle 或密钥。
        context (CallContext): 当前 run、case、mode、step、attempt、base_revision。
        config (Config): 模型配置与费用口径。
        trace (TraceLog): 当前用例追加式日志，与 context 一致。
    返回值:
        ModelResponse: 唯一 call_id、原始 content 字符串；成功返回前实际调用已登记。
    上游调用:
        agents.run_planner、run_executor、run_reviewer、run_arbitrator
    下游依赖:
        resolve_model、normalize_usage、evaluation.record_model_call、requests
    """

    tier = request["tier"]
    validate_call(trace, context, request["role"], request["purpose"], tier)
    spec = resolve_model(tier, config)
    api = spec["provider"] == "openai_compatible"
    url = str(spec["endpoint"]).rstrip("/") + ("/chat/completions" if api else "/api/chat")
    payload = request["payload"]
    body = {"model": spec["model_id"], "messages": payload["messages"], "stream": False}
    headers = {}
    if api:
        headers["Authorization"] = "Bearer " + _api_key(spec)
        body.update(temperature=0.7, max_tokens=1024, response_format={"type": "json_object"})
        if "enable_thinking" in spec:
            body["enable_thinking"] = spec["enable_thinking"]
    else:
        seed = (config["seed"] + (context["step"] - 1) * config["max_attempts_per_step"]
                + context["attempt"] - 1) % (2 ** 31)
        body.update(think=False, format=payload.get("format", "json"),
                    options={"seed": seed, "temperature": 0.7, "num_ctx": 8192})

    # 4. 初始化本次模型调用记录
    call_id = uuid4().hex

    call: ModelCall = {
        "call_id": call_id,
        "context": context.copy(),
        "role": request["role"],
        "purpose": request["purpose"],
        "tier": tier,
        "model_id": spec["model_id"],
        "status": "error",
        "usage": {
            "input_tokens": None,
            "output_tokens": None,
            "cost": None,
            "currency": config["currency"]
        },
        "error": "模型调用未完成"
    }

    if not api:
        call["seed"] = seed

    # 5. 构造并发送一次物理请求
    with requests.Session() as client:
        # 请求准备失败属于本地配置错误，不计入模型调用
        try:
            prepared = client.prepare_request(requests.Request("POST", url, json=body, headers=headers))
        except (requests.RequestException, ValueError, TypeError) as exc:
            raise ValueError("模型请求配置不合法") from exc

        try:
            response = client.send(prepared, timeout=(10, 300), allow_redirects=False)
            try:
                data = response.json()
            except ValueError:
                data = None
            if isinstance(data, dict):
                if api:
                    usage = data.get("usage")
                    usage = usage if isinstance(usage, dict) else {}
                    raw = {"input_tokens": usage.get("prompt_tokens"),
                           "output_tokens": usage.get("completion_tokens")}
                else:
                    raw = {"input_tokens": data.get("prompt_eval_count"),
                           "output_tokens": data.get("eval_count")}
                call["usage"] = normalize_usage(raw, spec, config["currency"])
                missing = [k for k in ("input_tokens", "output_tokens")
                           if call["usage"][k] is None]
                if missing:
                    call["usage_warning"] = "缺失或非法用量 " + ", ".join(missing)
            if response.status_code != 200:
                service = "Chat Completions" if api else "Ollama"
                call["error"] = f"{service} HTTP {response.status_code}"
                if api:
                    # 不记录服务商错误正文，避免泄露请求头或提示词。
                    raise ModelServiceError(call["error"])
            elif not isinstance(data, dict):
                call["error"] = "模型服务未返回 JSON 对象"
            else:
                choice = data["choices"][0] if api else data
                if api and choice.get("finish_reason") not in (None, "stop"):
                    raise ValueError("API 未返回完整的文本回答")
                content = choice["message"]["content"]
                if not isinstance(content, str) or not content.strip():
                    raise ValueError("模型返回内容为空或格式错误")
                call["status"] = "ok"
                call["error"] = None
        except requests.RequestException as exc:
            call["error"] = f"模型请求异常：{type(exc).__name__}"
            if api:
                raise ModelServiceError(call["error"]) from None
        except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
            call["error"] = f"模型响应解析失败：{type(exc).__name__}"
        finally:
            try:
                record_model_call(trace, call)
            except Exception as exc:
                raise ModelAccountingError(f"模型调用 {call_id} 未能记账") from exc

    # 8. 返回响应或报告调用失败
    if call["status"] != "ok":
        raise RuntimeError(call["error"])

    return {"call_id": call_id, "content": content}
