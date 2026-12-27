"""数据集适配与任务环境接口。
职责：读取配置和真实用例、隔离评测答案、初始化与预演任务动作。
依赖：contracts.py、pathlib；不依赖模型、Agent、调度或记忆。
位置：实验入口及每轮候选动作的确定性硬校验。"""

from __future__ import annotations

from pathlib import Path
from contracts import Config, Dataset, PublicTask, TaskState, Proposal, TransitionPreview


def load_config(path: Path) -> Config:
    """读取并校验统一实验配置。

    参数:
        path (Path): 配置文件路径；必须存在且可读，路径解析相对配置文件所在目录。
    返回值:
        Config: 验证后的配置；路径可转为绝对路径，密钥仅保留环境变量名。
    逻辑步骤:
        1. 解析 JSON 配置并匹配契约。
        2. 校验 modes 非空无重复、模型标识、阈值、预算、步骤和重试上限；两个模型规格可区分。
        3. 检查价格非负或 None、币种统一、路径可解析；不读取或记录真实密钥。
    前置条件:
        配置来源明确。模型参数须在实际运行前补齐；max_steps 至少覆盖任务预期步骤。
    后置条件:
        配置合法且没有任何业务执行。
    异常与处理:
        OSError、JSONDecodeError、ValueError 分别报告文件访问、格式及约束错误，由 main 停止启动；不静默使用默认值。
    状态副作用:
        只读文件；不修改任务状态或记忆。
    上游调用:
        main.main
    下游依赖:
        标准库 JSON/Path（后续实现）；contracts.Config
    """
    raise NotImplementedError("待实现：load_config")


def load_dataset(path: Path) -> Dataset:
    """接入真实数据集并映射为统一结构。

    参数:
        path (Path): 实际测试集路径；格式由真实数据决定。
    返回值:
        Dataset: 数据集标识、原始输入内容指纹、标准化且顺序稳定的用例列表。
    逻辑步骤:
        1. 读取原始数据，计算内容哈希。
        2. 将原字段映射到 PublicTask 和 Oracle；禁止将隐藏标签拼入 task。
        3. 完成结构级检查；依赖 Config 的完整校验交由 main 调用 validate_dataset。
    前置条件:
        真实数据已提供；适配映射及规则定义已确定。
    后置条件:
        唯一 case_id；数据内容与顺序可复现；同一 Dataset 可供三种模式读取但不共享可变运行状态。
    异常与处理:
        FileNotFoundError/OSError 报告缺失或不可读；ValueError 报告字段或规则适配失败；不生成替代样本。
    状态副作用:
        只读数据文件；不修改共享记忆。
    上游调用:
        main.main
    下游依赖:
        contracts.Dataset；实际文件解析器（待定）
    """
    from campus_a.dataset import load_dataset as implementation
    return implementation(path)


def validate_dataset(dataset: Dataset, config: Config) -> None:
    """检查统一测试集可用于公平、可重复评测。

    参数:
        dataset (Dataset): 已映射测试集。
        config (Config): 实验配置。
    返回值:
        None: 校验成功；失败抛出异常而非返回部分合法数据。
    逻辑步骤:
        1. 校验 CampusBench100 全部 100 个不同 case_id，每例恰好 18 步。
        2. 检查公开任务与 oracle 隔离；检查 max_steps >= required_steps。
        3. 确认 success_checks 和 memory_checks 非空、有稳定检查 ID、可确定性验证、记忆检查具有明确里程碑；检查分母固定。
    前置条件:
        实际任务的约束与断言语义已经定义。
    后置条件:
        未改变输入；任何非法用例导致整次实验启动失败。
    异常与处理:
        ValueError: 缺字段、重复 ID、步数不足、无判分规则或预算不符；main 应在运行前停止。
    状态副作用:
        无状态修改。
    上游调用:
        main.main
    下游依赖:
        contracts.Dataset、contracts.Config；campus_a.dataset
    """
    from campus_a.dataset import validate_dataset as implementation
    return implementation(dataset, config)


def initialize_state(task: PublicTask) -> TaskState:
    """根据公开任务初始化独立环境状态。

    参数:
        task (PublicTask): 不含 oracle 的任务，初始世界状态与约束明确。
    返回值:
        TaskState: 新建 world、completed_steps=0、done 状态及初始语义里程碑。
    逻辑步骤:
        1. 深拷贝 initial_state。
        2. 校验初始值与公开约束、建立初始业务标识。
        3. 建立步骤计数及初始里程碑，不引用其他模式的状态。
    前置条件:
        公开任务通过数据集校验。
    后置条件:
        返回独立状态；不得提前执行 Agent 动作或访问隐藏评测答案。
    异常与处理:
        ValueError/RuntimeError: 任务初始状态非法或环境初始化失败；main.run_case 记录失败并保存轨迹。
    状态副作用:
        只创建新任务状态；不写共享记忆。
    上游调用:
        main.run_case
    下游依赖:
        contracts.PublicTask、contracts.TaskState；campus_a.environment
    """
    from campus_a.environment import initialize_state as implementation
    return implementation(task)


def preview_transition(task: PublicTask, state: TaskState, proposal: Proposal) -> TransitionPreview:
    """以确定性规则预演候选动作并检查任务约束。

    参数:
        task (PublicTask): 当前用例公开规则。
        state (TaskState): 当前已提交状态，按只读传入。
        proposal (Proposal): 尚未提交的动作，base_revision 由调度器核对。
    返回值:
        TransitionPreview: 基于 proposal.base_revision 的候选状态（非法时 None）及 CheckResult。
    逻辑步骤:
        1. 在状态副本上解释 action；检查参数域、前后约束、合法性及证据。
        2. 计算候选状态、有效步骤及语义里程碑，按任务停止条件给出 done。
        3. 检测冲突；如有可证实历史污染，只提出回滚版本建议（调度器再核实），不自动回滚。
    前置条件:
        任务规则有可实现的确定性校验；proposal 与当前快照对应。
    后置条件:
        原状态不变；check 不通过的候选状态不可提交；完成标志不代表离线评测成功。
    异常与处理:
        非法动作作为 check.passed=False 并附证据；不可恢复适配异常抛 RuntimeError，由调度器记录 environment_error。
    状态副作用:
        无写操作；只计算候选业务状态。
    上游调用:
        scheduler.validate_step
    下游依赖:
        contracts.TransitionPreview；campus_a.environment
    """
    from campus_a.environment import preview_transition as implementation
    return implementation(task, state, proposal)
