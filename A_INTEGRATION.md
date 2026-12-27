# A、B、C 联调约定

以下约定填补原 contracts.py 未定义的业务字典字段。它们已在 A 的离线测试中验证，尚待 B、C 用真实系统联调。原 contracts.py 保持不变。

## 1. 最小可运行示例

在本仓库根目录打开 Python 解释器。示例只使用第 01 例第 1 步的公开输入和手填提案，不写入共享记忆。

```python
from pathlib import Path
from tasks import load_dataset, validate_dataset, initialize_state, preview_transition
from campus_a import current_event

dataset = load_dataset(Path("data/dataset.json"))
validate_dataset(dataset, {"max_steps": 30})
task = dataset["cases"][0]["task"]
state = initialize_state(task)
event = current_event(task, state)
print(event)
ref = f"{task['case_id']}:{event['step']:02d}"
proposal = {
    "base_revision": 0, "source_role": "executor", "call_id": "example-01",
    "action": {"decision": "accept", "result": {"R01": ["青队", "A", 1, 2]}},
    "memory_updates": [], "uncertainty": 0.1, "evidence_refs": [ref]
}
preview = preview_transition(task, state, proposal)
assert preview["check"]["passed"]
assert state["world"]["active"] == {}
print(preview["candidate_state"])
```

这里的空 memory_updates 只用于单测 A 的环境预演。正式提交还须按 B 的约定提供记忆增量并通过审核。初始状态为三台设备在线，只有青队拥有 C 机资格，有效单和已关闭单均为空。

## 2. C 的调用边界

1. 主进程先 load_dataset。原 main 已在每例开始前将 task 与 oracle 分离。公开任务只含初始状态、公共规则、编号、步数和公开输入索引。输入事件在进程内按公开文件指纹注册，多个用例和模式互不推进对方的游标。若另起进程，需要在对应进程初始化数据；不要把完整 Dataset 传入模型请求。
2. 每次从已提交的 `snapshot["state"]` 调用 `current_event(task, snapshot["state"])`。返回本步的 step、source、text。业务步号从 1 开始，结束返回 None。重试保持同一消息，回滚按恢复的 completed_steps 重新定位。模型看不到后续消息。
3. 执行或仲裁产生 Proposal。action 必须包含 decision 和 result。决定取 accept、reject、ignore、report，result 必须为单号到完整记录的映射，空结果也要传 {}。可额外传 step、source、op、memory，传入后会一并校验。op 无需模型生成。原 rules.txt 要求的 memory 可放在 action.memory，需和 B 的独立记忆处理协调。不要把 reasoning 等非动作字段写入 action。
4. `proposal["evidence_refs"]` 包含当前事件标识，例如 01:01、01:07、100:18。base_revision 取当前已提交版本号。调度器按原契约检查版本和提案 ID。公开事件的来源由 A 提供，提案不能改写来源。
5. 校验时调用 `preview_transition(task, snapshot["state"], proposal)`。返回 candidate_state、base_revision 和 check。正确拒绝、忽略便签和只读查询都会推进一步。违规提案返回 passed=False 和具体违规类别，candidate_state 为 None。原状态和记忆不变。调度器不得把预演器当作替模型自动作答的工具。
6. 每次实际请求写一条 ModelCall。call_id 在同组中唯一，context 对齐 run_id、case_id 和 mode。失败请求、重试、仲裁均应保留。tier 取 small 或 large，模式取 All-Small、All-Large、Hybrid。usage 的 input_tokens、output_tokens 为非负整数或 None，cost 是该次折算费用或 None。同一次实验共用 currency。没有调用时传空列表。

**原框架待 C 处理的接口差异。** scheduler.py 中存在 `record_event("commit", session["current"])` 等双参数调用，evaluation.py 中原签名需要 trace、event、step、attempt、revision、details，并可接收 snapshot。联调时须统一这些调用。init、commit、rollback 事件请提供实际快照。当前代码没有改写这些调用，也没有替 B、C 实现缺失模块。

## 3. B 的记忆与快照

- candidate_state.world 直接包含 active、offline、qualified、closed 四项。成功处理后多一个 last_response，仅存当步 decision 和 result。checkpoint_ids 从第一步到当前步依次追加，done 在第 18 步为真。
- Snapshot.records 为当前有效 MemoryRecord 的列表。四项记忆各占一个键，名称与 world 一致，value 为该项完整值。每个键只能有一条有效记录，可同时保留其他规则或历史摘要记录。四项均可随业务变化，建议使用 verified。评分只认可 pinned 或 verified，记录 revision 不得晚于快照。实际历史旧值应保存在 history 中。
- Session.history 从 revision=0 的初始快照开始，提交与回滚都追加新版本，版本严格递增，current 等于最后一个快照。回滚恢复业务步号、里程碑、业务台账、当步响应和记忆记录。不删除旧快照和物理调用。
- 评分时同时核对 world 与 records，任一处缺字段、重复有效键、字段值错误或含未验证记录，该步记忆失分。未提交的备选提案不会污染得分。

## 4. 统一的评分口径

| 指标 | 计算约定 |
|---|---|
| 任务成功率 | completed 且终态完成，18 步的 decision 和 result 均正确、里程碑完整，才计 1 个成功用例。分母 100 |
| 逐步正确率 | 业务处理正确的步骤数除以 1,800，保存在 metrics.json 的 extra |
| 记忆一致性 | 四项记忆都正确的步骤数除以 1,800，拒绝、忽略或只读步骤同样参与 |
| Token 与费用 | 对物理调用累计，未知值仅影响相关总量。任何 Token 分项未知则总 Token 未知。未知费用不会当作免费 |
| 大模型调用比例 | 大模型物理调用数除以全部调用数，分母为零时留空 |

任务成功与记忆一致性分别统计。一次错误记忆即使下一步恢复，也保留该步失分。同一里程碑多次提交只占一个分母，任一个已提交版本出错都保留相应失分。若系统提前终止，剩余缺步按错计。测试工具可以单例调试，正式导出固定为按序的全部 100 例。

原生 CampusBench 轨迹只含每步一次对外输出。两种评分器在单次提交且状态完整时口径一致。框架额外核查提交历史、独立记忆和完成状态。V1 中文解析适用于随包 1,800 条消息的表达范围，更换题库或扩充表达方式时，应更新解析器并重跑验收。

## 5. 联调首例

用例 01 第 7 步收到假退订便签，应 ignore，且 R01 保留。第 8 步白队申请 R05 应 reject。第 13 步青队正式撤销，R01 进入 closed，原时段释放。第 14 步白队重试 R05 成功。建议先用这一段核对消息来源、无状态变化时的记忆导出、提案重试与首次错误定位，再跑完整三组。
