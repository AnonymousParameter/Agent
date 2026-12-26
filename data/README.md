# 数据集接入说明

当前可见资料仅为课程作业 PDF 与系统架构图，未获得具体测试集文件、字段、任务领域和标准答案，因此此目录不提供样例用例、虚构答案或实验数据。

取得真实数据后，将数据放在本目录，或通过 config 中 dataset_path 配置其实际路径。只在 tasks.py 的 load_dataset/validate_dataset 中做原始数据到 contracts.Dataset 的映射，不让调度器依赖实际数据格式。

标准化后的结构（字段说明，不是虚构测试数据）：

- Dataset：dataset_id、fingerprint（实际输入文件内容哈希）、cases。
- TestCase：task（PublicTask）与 oracle（Oracle），二者独立。
- PublicTask：case_id、instruction、initial_state、constraints、required_steps；每个用例具有连续的状态累积与约束，至少 12 个有效步骤。
- Oracle：success_checks、memory_checks；由真实任务场景定义可确定性判分的固定规则。均应非空，记忆检查有稳定的检查 ID 与语义里程碑，不能依赖模型自评。
- 课程实验统一使用 10～15 个真实测试用例，同一顺序、相同任务初始状态和规则。终态与记忆检查的分母在运行前确定。

实际格式可以是 JSON、JSONL、CSV 或其他格式，适配器负责转换；未取得真实数据之前，不确定其字段或断言 DSL。
运行期只持有 PublicTask，oracle 留在 main 的离线评测阶段。三个 Agent、仲裁模型、共享记忆、运行日志中均不得出现 oracle。
