"""大小模型统一网关。
职责：抽象模型供应商、调用结果及用量/费用归一化；不决定路由。
依赖：contracts.py、evaluation.py（仅记录调用，不参与评分）。
位置：所有 Agent 与实际模型之间的唯一调用入口。"""

from __future__ import annotations

from contracts import CallContext, Config, ModelRequest, ModelResponse, Tier, ModelSpec, TraceLog, Usage
from evaluation import record_model_call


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
    前置条件:
        config 已验证；档位合法。
    后置条件:
        返回规格不更改 config；不自动切换档位。
    异常与处理:
        ValueError: 档位或规格无效；调用方停止该次调用，不能静默换模型。
    状态副作用:
        无状态修改。
    上游调用:
        models.invoke_model
    下游依赖:
        contracts.ModelSpec
    """
    raise NotImplementedError("待实现：resolve_model")


def normalize_usage(raw_usage: dict[str, int | float | None], spec: ModelSpec, currency: str) -> Usage:
    """统一模型用量和折算费用格式。

    参数:
        raw_usage (dict[str, int | float | None]): 供应商返回的用量字段；缺失允许 None。
        spec (ModelSpec): 实际调用模型的每百万输入/输出 Token 单价。
        currency (str): 配置统一币种。
    返回值:
        Usage: 输入 Token、输出 Token、折算费用、币种；未知值为 None。
    逻辑步骤:
        1. 映射供应商计费字段，核查非负整数。
        2. 后续按实际计费口径计算输入和输出成本；默认公式为 (input_tokens*input_price + output_tokens*output_price)/1_000_000。
        3. 缺失任一必要用量或价格时费用为 None；不推定免费、不填虚构值。
    前置条件:
        供应商字段含义已定义；价格与币种已确认一致。
    后置条件:
        可辨别真正的 0 与未知；不创建模型调用记录。
    异常与处理:
        ValueError: 非法用量或价格；网关应记录原始调用且对应统计字段记为未知、附异常信息。
    状态副作用:
        无状态修改。
    上游调用:
        models.invoke_model
    下游依赖:
        contracts.Usage；未来供应商用量适配器
    """
    raise NotImplementedError("待实现：normalize_usage")


def invoke_model(request: ModelRequest, context: CallContext, config: Config, trace: TraceLog) -> ModelResponse:
    """提供唯一物理模型调用入口，包含审计记账契约。

    参数:
        request (ModelRequest): role、purpose、tier、公开 payload；不包含 oracle 或密钥。
        context (CallContext): 当前 run、case、mode、step、attempt、base_revision。
        config (Config): 模型配置与费用口径。
        trace (TraceLog): 当前用例追加式日志，与 context 一致。
    返回值:
        ModelResponse: 唯一 call_id、原始 content 字符串；成功返回前实际调用已登记。
    逻辑步骤:
        1. 校验模式/档位与 context；调用 resolve_model，构造真实供应商请求（本阶段不实现）；供应商支持时传递 config.seed，不承诺跨运行完全确定。
        2. 未来执行一次物理请求并通过 normalize_usage 转换用量，创建 ModelCall。
        3. 成功或失败均通过 record_model_call 追加一次；记录实际档位、错误和可获得用量。
        4. 成功返回响应；失败登记后抛 RuntimeError。禁止隐藏重试、自动升级、漏记仲裁请求。
    前置条件:
        所有模型访问仅走本网关；trace 归属正确。All-Small 拒绝 large，All-Large 拒绝 small；Hybrid 档位服从 scheduler。
    后置条件:
        每个实际发出的请求对应一条唯一 call_id；未发请求的本地配置错误只记录事件，不虚增模型调用数。
    异常与处理:
        本地 ValueError 在发请求前抛出；网络、超时、供应商失败等转 RuntimeError，先尽力保留调用记录和未知用量；由调度器决定有限重试。
    状态副作用:
        只追加 trace.model_calls，不改变环境、共享记忆或 config；禁止输出密钥。
    上游调用:
        agents.run_planner、run_executor、run_reviewer、run_arbitrator
    下游依赖:
        resolve_model、normalize_usage、evaluation.record_model_call；未来模型 SDK/HTTP 接口
    """
    raise NotImplementedError("待实现：invoke_model")
