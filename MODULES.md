# Python 文件接口索引

本文依次给出每个文件的路径、职责、依赖、公开接口、流程位置以及对应 Python 源码。完整代码骨架直接存放在对应 .py 文件中，避免在文档里维护两份代码。

## 1. contracts.py

- **文件路径：** contracts.py
- **主要职责：** 统一类型、实验模式、状态、候选提案、评测、追踪和配置；所有字段定义均可追溯。
- **依赖模块：** 标准库 typing；无项目内部依赖。
- **公开接口：** 下方列出的类型别名和 TypedDict 数据结构，无业务函数、无有行为的类。
- **流程位置：** 全系统底层，各模块参数和返回值共享的数据契约。
- **对应代码骨架：** [contracts.py](contracts.py)

**类型别名：** `JSONValue`, `JSONObject`, `Mode`, `Tier`, `Role`, `Trust`, `RunStatus`, `Route`。

**数据结构：** `ModelSpec`, `Config`, `PublicTask`, `Oracle`, `TestCase`, `Dataset`, `TaskState`, `MemoryCandidate`, `MemoryRecord`, `Snapshot`, `Session`, `MemoryView`, `CallContext`, `ModelRequest`, `Usage`, `ModelCall`, `ModelResponse`, `Plan`, `Proposal`, `Review`, `CheckResult`, `TransitionPreview`, `MemoryCheck`, `ValidationReport`, `Arbitration`, `RouteDecision`, `StepOutcome`, `TraceEvent`, `TraceLog`, `RunResult`, `CaseMetrics`, `ExperimentMetrics`。

## 2. tasks.py

- **文件路径：** tasks.py
- **主要职责：** 配置、数据集接入与环境接口；隔离 oracle、预演候选动作。
- **依赖模块：** contracts.py、pathlib。
- **公开类：** 无。
- **流程位置：** 系统输入与验证阶段。
- **对应代码骨架：** [tasks.py](tasks.py)

| 对外函数 | 功能 |
|---|---|
| `load_config` | 读取并校验统一实验配置。 |
| `load_dataset` | 接入真实数据集并映射为统一结构。 |
| `validate_dataset` | 检查统一测试集可用于公平、可重复评测。 |
| `initialize_state` | 根据公开任务初始化独立环境状态。 |
| `preview_transition` | 以确定性规则预演候选动作并检查任务约束。 |

**完整签名（具体参数、约束、返回、步骤、前后置条件、异常与副作用见对应源码）：**

```python
def load_config(path: Path) -> Config: ...
def load_dataset(path: Path) -> Dataset: ...
def validate_dataset(dataset: Dataset, config: Config) -> None: ...
def initialize_state(task: PublicTask) -> TaskState: ...
def preview_transition(task: PublicTask, state: TaskState, proposal: Proposal) -> TransitionPreview: ...
```

## 3. models.py

- **文件路径：** models.py
- **主要职责：** 统一实际模型调用、选择具体规格、归一化计费用量。
- **依赖模块：** contracts.py、evaluation.py（只用于记录调用）。
- **公开类：** 无。
- **流程位置：** 各 Agent 和大小模型供应商之间。
- **对应代码骨架：** [models.py](models.py)

| 对外函数 | 功能 |
|---|---|
| `resolve_model` | 由抽象模型档位取得具体模型配置。 |
| `normalize_usage` | 统一模型用量和折算费用格式。 |
| `invoke_model` | 提供唯一物理模型调用入口，包含审计记账契约。 |

**完整签名（具体参数、约束、返回、步骤、前后置条件、异常与副作用见对应源码）：**

```python
def resolve_model(tier: Tier, config: Config) -> ModelSpec: ...
def normalize_usage(raw_usage: dict[str, int | float | None], spec: ModelSpec, currency: str) -> Usage: ...
def invoke_model(request: ModelRequest, context: CallContext, config: Config, trace: TraceLog) -> ModelResponse: ...
```

## 4. agents.py

- **文件路径：** agents.py
- **主要职责：** 生成下一步计划、未提交动作及记忆、独立审核、条件仲裁。
- **依赖模块：** contracts.py、models.py。
- **公开类：** 无。
- **流程位置：** 调度器角色分配之后、共享记忆验证之前；仲裁后再次审核。
- **对应代码骨架：** [agents.py](agents.py)

| 对外函数 | 功能 |
|---|---|
| `run_planner` | 调用规划 Agent 生成下一轮计划。 |
| `run_executor` | 调用执行 Agent，将计划转换为候选动作及候选记忆。 |
| `run_reviewer` | 调用审核 Agent 进行独立事实核查与防从众审核。 |
| `run_arbitrator` | 调用仲裁模型，针对具体现存冲突提供独立裁决建议。 |

**完整签名（具体参数、约束、返回、步骤、前后置条件、异常与副作用见对应源码）：**

```python
def run_planner(task: PublicTask, snapshot: Snapshot, memory: MemoryView, tier: Tier, context: CallContext, config: Config, trace: TraceLog) -> Plan: ...
def run_executor(task: PublicTask, snapshot: Snapshot, memory: MemoryView, plan: Plan, tier: Tier, context: CallContext, config: Config, trace: TraceLog) -> Proposal: ...
def run_reviewer(task: PublicTask, snapshot: Snapshot, memory: MemoryView, proposal: Proposal, tier: Tier, context: CallContext, config: Config, trace: TraceLog) -> Review: ...
def run_arbitrator(task: PublicTask, snapshot: Snapshot, memory: MemoryView, proposal: Proposal, report: ValidationReport, tier: Tier, context: CallContext, config: Config, trace: TraceLog) -> Arbitration: ...
```

## 5. memory.py

- **文件路径：** memory.py
- **主要职责：** 可信度分级、冲突检测、压缩、原子快照、提交、历史回滚。
- **依赖模块：** contracts.py。
- **公开类：** 无。
- **流程位置：** 各 Agent 上下文读取与候选校验、授权写入/恢复阶段。
- **对应代码骨架：** [memory.py](memory.py)

| 对外函数 | 功能 |
|---|---|
| `initialize_session` | 为每个用例创建独立共享记忆及初始原子快照。 |
| `compress_memory` | 构造保留关键约束与相关事实的预算内上下文。 |
| `check_memory` | 检查候选记忆可信度、证据及与已确认事实的冲突。 |
| `commit_step` | 将已授权动作状态与记忆增量以原子方式共同提交。 |
| `rollback` | 在证据证明已有历史污染时恢复状态与记忆的共同快照。 |

**完整签名（具体参数、约束、返回、步骤、前后置条件、异常与副作用见对应源码）：**

```python
def initialize_session(task: PublicTask, state: TaskState) -> Session: ...
def compress_memory(task: PublicTask, snapshot: Snapshot, config: Config) -> MemoryView: ...
def check_memory(task: PublicTask, snapshot: Snapshot, proposal: Proposal, preview: TransitionPreview, review: Review) -> MemoryCheck: ...
def commit_step(task: PublicTask, session: Session, proposal: Proposal, report: ValidationReport, config: Config) -> Session: ...
def rollback(session: Session, target_revision: int, reason: str) -> Session: ...
```

## 6. scheduler.py

- **文件路径：** scheduler.py
- **主要职责：** 模式控制、角色编排、检查报告汇合、有限重试、动态仲裁及原子提交决策。
- **依赖模块：** contracts.py、agents.py、tasks.py、memory.py、evaluation.py。
- **公开类：** 无。
- **流程位置：** 长周期任务的每一调度轮。
- **对应代码骨架：** [scheduler.py](scheduler.py)

| 对外函数 | 功能 |
|---|---|
| `select_model` | 统一三种模式的角色模型选择。 |
| `validate_step` | 汇聚环境预演、共享记忆检查和独立审核的统一校验结果。 |
| `decide_route` | 根据共用校验结论、模型模式及尝试预算给出下一动作。 |
| `run_step` | 编排一个长周期调度轮次，直至提交、回滚或有限失败。 |

**完整签名（具体参数、约束、返回、步骤、前后置条件、异常与副作用见对应源码）：**

```python
def select_model(mode: Mode, role: Role, arbitration: bool) -> Tier: ...
def validate_step(task: PublicTask, snapshot: Snapshot, plan: Plan, proposal: Proposal, review: Review) -> ValidationReport: ...
def decide_route(mode: Mode, report: ValidationReport, session: Session, attempt: int, arbitration_used: bool, config: Config) -> RouteDecision: ...
def run_step(task: PublicTask, session: Session, mode: Mode, config: Config, step: int, trace: TraceLog) -> StepOutcome: ...
```

## 7. evaluation.py

- **文件路径：** evaluation.py
- **主要职责：** 追加结构化事件与调用账单、离线规则评测、聚合与导出。
- **依赖模块：** contracts.py、pathlib。
- **公开类：** 无。
- **流程位置：** 贯穿运行轨迹；执行结束后隔离的评测层。
- **对应代码骨架：** [evaluation.py](evaluation.py)

| 对外函数 | 功能 |
|---|---|
| `new_trace` | 初始化单个用例在单种模式下的追踪对象。 |
| `record_event` | 追加一次可复盘的状态、验证、压缩、路由或错误事件。 |
| `record_model_call` | 追加一次真实模型调用账单，不复用事件统计次数。 |
| `evaluate_case` | 在执行结束后用隐藏规则评估任务成功与记忆一致性。 |
| `aggregate_metrics` | 聚合同一模式全部用例的可比指标。 |
| `save_mode_results` | 持久化模式级实际实验轨迹、评测结果与脱敏元数据。 |
| `save_comparison` | 保存各模式实际汇总以供后续开销—效果图绘制。 |

**完整签名（具体参数、约束、返回、步骤、前后置条件、异常与副作用见对应源码）：**

```python
def new_trace(run_id: str, case_id: str, mode: Mode) -> TraceLog: ...
def record_event(trace: TraceLog, event: str, step: int, attempt: int, revision: int, details: JSONObject, snapshot: Snapshot | None=None) -> None: ...
def record_model_call(trace: TraceLog, call: ModelCall) -> None: ...
def evaluate_case(case: TestCase, result: RunResult) -> CaseMetrics: ...
def aggregate_metrics(mode: Mode, results: list[RunResult], cases: list[CaseMetrics], config: Config) -> ExperimentMetrics: ...
def save_mode_results(output_dir: Path, experiment_id: str, mode: Mode, dataset: Dataset, config: Config, results: list[RunResult], cases: list[CaseMetrics], metrics: ExperimentMetrics) -> None: ...
def save_comparison(output_dir: Path, experiment_id: str, metrics: list[ExperimentMetrics]) -> None: ...
```

## 8. main.py

- **文件路径：** main.py
- **主要职责：** 实验入口与有界长周期主循环，三组实验复用同一数据与接口。
- **依赖模块：** contracts.py、tasks.py、memory.py、scheduler.py、evaluation.py、标准库。
- **公开类：** 无。
- **流程位置：** 系统最上层，统一入口及最终比对输出。
- **对应代码骨架：** [main.py](main.py)

| 对外函数 | 功能 |
|---|---|
| `run_case` | 在指定模式下执行单个长周期任务的流程骨架。 |
| `main` | 三模式实验统一入口，仅给出主函数控制流程。 |

**完整签名（具体参数、约束、返回、步骤、前后置条件、异常与副作用见对应源码）：**

```python
def run_case(task: PublicTask, mode: Mode, config: Config, run_id: str) -> RunResult: ...
def main(config_path: Path) -> None: ...
```
