"""统一数据契约与配置类型。

职责：定义模块间交换的数据结构、枚举取值与实验配置；不包含运行逻辑。
依赖：仅 Python 标准库 typing。所有业务模块均可依赖本文件。
位置：系统底层契约。TypedDict 仅描述字典字段，不是有行为的业务类。
"""

from __future__ import annotations

from typing import Literal, TypeAlias, TypedDict, Union

JSONValue: TypeAlias = Union[None, bool, int, float, str, list["JSONValue"], dict[str, "JSONValue"]]
JSONObject: TypeAlias = dict[str, JSONValue]
Mode: TypeAlias = Literal["All-Small", "All-Large", "Hybrid"]
Tier: TypeAlias = Literal["small", "large"]
Role: TypeAlias = Literal["planner", "executor", "reviewer", "arbitrator"]
Trust: TypeAlias = Literal["pinned", "verified"]
RunStatus: TypeAlias = Literal["running", "completed", "step_limit", "attempt_limit", "validation_failed", "model_error", "environment_error"]
Route: TypeAlias = Literal["commit", "retry", "arbitrate", "rollback", "stop"]


class ModelOptions(TypedDict, total=False):
    """仅在兼容接口明确支持该扩展字段时设置。"""
    enable_thinking: bool


class ModelSpec(ModelOptions):
    """模型配置：密钥只保存环境变量名；未知价格用 None，不得视为免费。"""
    provider: str
    model_id: str
    endpoint: str | None
    api_key_env: str | None
    input_price_per_million: float | None
    output_price_per_million: float | None


class Config(TypedDict):
    """实验配置：所有模式共享配置，只有路由策略随 mode 改变。"""
    dataset_path: str
    output_dir: str
    modes: list[Mode]
    seed: int
    max_steps: int                  # 外层调度轮数上限；回滚不重置
    max_attempts_per_step: int      # 每轮尝试上限；至少 1
    uncertainty_threshold: float    # [0, 1]，越大越不确定
    memory_context_budget: int      # 记忆上下文 token 上限，正整数
    currency: str                   # 同一币种
    small_model: ModelSpec
    large_model: ModelSpec


class PublicTask(TypedDict):
    """运行期任务；不得包含隐藏答案、评测 oracle 或标签。"""
    case_id: str
    instruction: str
    initial_state: JSONObject
    constraints: list[JSONObject]
    required_steps: int             # 场景预期有效步骤数；课程要求至少 12


class Oracle(TypedDict):
    """仅离线评测使用；断言语法由真实任务适配层确定。"""
    success_checks: list[JSONObject]
    memory_checks: list[JSONObject]


class TestCase(TypedDict):
    """标准化测试用例；进入系统前必须分离 task 与 oracle。"""
    task: PublicTask
    oracle: Oracle


class Dataset(TypedDict):
    """统一测试集及原始内容指纹。"""
    dataset_id: str
    fingerprint: str
    cases: list[TestCase]


class TaskState(TypedDict):
    """已确认业务状态，不含未提交的提案。"""
    world: JSONObject
    completed_steps: int
    done: bool
    checkpoint_ids: list[str]       # 业务语义里程碑 ID，由任务适配层定义


class MemoryCandidate(TypedDict):
    """Agent 提出的候选记忆；不得由 Agent 自行宣称可信等级。"""
    key: str
    value: JSONValue
    evidence_refs: list[str]


class MemoryRecord(TypedDict):
    """已授权写入的记忆；记录来源、证据和写入版本。"""
    record_id: str
    key: str
    value: JSONValue
    trust: Trust
    evidence_refs: list[str]
    source_role: Role | Literal["task"]
    source_call_id: str | None
    revision: int


class Snapshot(TypedDict):
    """原子快照：业务状态与共享记忆同属一个版本。"""
    revision: int
    state: TaskState
    records: list[MemoryRecord]


class Session(TypedDict):
    """当前快照及只追加的历史快照；历史包含初始、提交、回滚版本。"""
    current: Snapshot
    history: list[Snapshot]


class MemoryView(TypedDict):
    """只读记忆投影；压缩只影响上下文，不覆盖原始权威记忆。"""
    base_revision: int
    pinned_records: list[MemoryRecord]
    relevant_records: list[MemoryRecord]
    summary: str
    summary_source_ids: list[str]
    omitted_record_ids: list[str]
    estimated_tokens: int


class CallContext(TypedDict):
    """模型调用与日志关联键；step 是外层轮号，attempt 从 1 开始。"""
    run_id: str
    case_id: str
    mode: Mode
    step: int
    attempt: int
    base_revision: int


class ModelRequest(TypedDict):
    """模型网关接收的统一请求；payload 不含 oracle。"""
    role: Role
    purpose: Literal["plan", "execute", "review", "arbitrate"]
    tier: Tier
    payload: JSONObject


class Usage(TypedDict):
    """未知用量/费用以 None 表示；无调用与缺失统计应明确区分。"""
    input_tokens: int | None
    output_tokens: int | None
    cost: float | None
    currency: str


class CallExtras(TypedDict, total=False):
    seed: int
    usage_warning: str


class ModelCall(CallExtras):
    """单次真实物理模型调用记录，失败及仲裁也必须记录。"""
    call_id: str
    context: CallContext
    role: Role
    purpose: str
    tier: Tier
    model_id: str
    status: Literal["ok", "error"]
    usage: Usage
    error: str | None


class ModelResponse(TypedDict):
    """网关成功响应；格式解析由 agents.py 负责。"""
    call_id: str
    content: str


class Plan(TypedDict):
    """规划 Agent 的输出；不得直接写入记忆或改变环境。"""
    base_revision: int
    call_id: str
    next_goal: str
    substeps: list[str]
    uncertainty: float | None
    evidence_refs: list[str]


class Proposal(TypedDict):
    """执行或仲裁生成的候选动作及记忆增量，均未提交。"""
    base_revision: int
    source_role: Literal["executor", "arbitrator"]
    call_id: str
    action: JSONObject
    memory_updates: list[MemoryCandidate]
    uncertainty: float | None
    evidence_refs: list[str]


class Review(TypedDict):
    """审核输出；先独立核对事实，再给出结论。"""
    base_revision: int
    call_id: str
    proposal_call_id: str
    passed: bool
    issues: list[str]
    evidence_refs: list[str]
    uncertainty: float | None


class CheckResult(TypedDict):
    """规则校验结果；rollback_target 仅用于已有历史污染的可证实情形。"""
    passed: bool
    violations: list[str]
    conflicts: list[str]
    evidence_refs: list[str]
    rollback_target: int | None


class TransitionPreview(TypedDict):
    """环境试运行结果，不修改当前环境。"""
    base_revision: int
    candidate_state: TaskState | None
    check: CheckResult


class MemoryCheck(TypedDict):
    """防污染判断与待提交记忆，失败时不得写入任何候选记录。"""
    base_revision: int
    check: CheckResult
    prepared_records: list[MemoryRecord]


class ValidationReport(TypedDict):
    """统一验证结论；包含所有可追溯的子检查与路由所需信号。"""
    base_revision: int
    proposal_call_id: str
    passed: bool
    uncertainty: float | None
    transition: TransitionPreview
    memory: MemoryCheck
    review: Review
    conflicts: list[str]
    rollback_target: int | None


class Arbitration(TypedDict):
    """仲裁建议不是授权；accept/revise 均须带候选并再次校验。"""
    call_id: str
    decision: Literal["accept", "revise", "reject"]
    proposal: Proposal | None
    explanation: str


class RouteDecision(TypedDict):
    """调度器路由决策及可复盘原因。"""
    action: Route
    reason: str
    rollback_target: int | None


class StepOutcome(TypedDict):
    """一个外层轮次的结果；running 表示继续，不等于已完成任务。"""
    session: Session
    status: RunStatus
    reason: str


class TraceEvent(TypedDict):
    """结构化事件；总序号递增，details 中保存可复盘证据，snapshot 保存必要公开快照。"""
    sequence: int
    event: str
    step: int
    attempt: int
    revision: int
    details: JSONObject
    snapshot: Snapshot | None


class TraceLog(TypedDict):
    """单个用例、单种模式的完整追加式轨迹。"""
    run_id: str
    case_id: str
    mode: Mode
    events: list[TraceEvent]
    model_calls: list[ModelCall]


class RunResult(TypedDict):
    """任务执行结果；不含评测 oracle 或模型自评成功率。"""
    session: Session | None
    status: RunStatus
    reason: str
    trace: TraceLog


class CaseMetrics(TypedDict):
    """离线规则评测结果；每条固定记忆断言独立判定。"""
    case_id: str
    success: bool
    memory_passed: int
    memory_total: int
    failure_reasons: list[str]


class ExperimentMetrics(TypedDict):
    """模式级指标；缺失用量/价格或无有效分母时返回 None。"""
    mode: Mode
    cases: int
    successful_cases: int
    task_success_rate: float | None
    memory_passed: int
    memory_total: int
    memory_consistency: float | None
    total_input_tokens: int | None
    total_output_tokens: int | None
    total_tokens: int | None
    total_cost: float | None
    currency: str
    model_calls: int
    large_calls: int
    large_call_ratio: float | None
    missing_input_usage_calls: int
    missing_output_usage_calls: int
    missing_cost_calls: int
