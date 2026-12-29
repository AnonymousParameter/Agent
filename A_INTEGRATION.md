# CampusBench100 联调与复评

A 负责公开任务、环境预演、离线评分、轨迹校验和报告。B 负责共享记忆与独立审核，C 负责运行入口、请求、调度和日志。当前主流程已经用完整参数记录事件和快照。本页按现有接口说明如何联合验收。

## 1. 先跑离线验收

使用 Python 3.10 或更高版本。按[数据接入说明](data/README.md)将完整的 `CampusBench100/` 放在 `Agent/` 旁。以下命令均在仓库根目录运行。A 自检和复评只依赖标准库，联调还需模型网关使用的 `requests`，缺少时可运行 `python -m pip install requests`。

```powershell
python -B check_A.py
$env:CAMPUS_FULL_OFFLINE = '1'
python -B -m unittest discover -s tests -v
```

1. `check_A.py` 用原包工具重放标注和自测，再验证 A 的数据加载、公开输入隔离、正确与错误提案、记忆污染、计费、旧版轨迹和导出。
2. 全量联调使用项目的入口、网关、调度、盲审、记忆和评分。在测试进程替换 HTTP 响应并阻断网络，按当前公开事件和业务规则构造回复。三模式合计 300 次用例运行、5,400 个业务步。无故障路径每步有规划、执行、审核三次请求，共 16,200 次模拟请求。测试在临时目录生成报告，连续离线复评两轮并逐字节比对 9 个文件，结束后清理。
3. 只跑快速测试可在新终端省略环境变量。命令返回成功时仍要看 `skipped`。未开启全量开关会跳过三模式大测试，数据包缺失也会跳过依赖数据的测试。验收全量时两项命令都应成功且无跳过。

模拟结果只用于验证程序和计分。真实实验请先按 [API 测试说明](API_TESTING.md) 和 [B 的联调说明](B_INTEGRATION.md) 配置服务、模型和单价。使用自己的配置依次运行 `python -B main.py --config config.json --smoke-test`、`python -B main.py --config config.json --trial`。确认服务和费用后才运行 `python -B main.py --config config.json --full`。这三项会实际请求模型，试跑只覆盖首步。

## 2. 一步如何进入评分

- A 在当前进程执行 `load_dataset` 和 `validate_dataset`。运行侧只传 `task`。`current_event(task, snapshot["state"])` 根据已提交业务步取当前消息，重试读取同一条，回滚按恢复位置读取，结束返回 `None`。请勿把完整数据集、后续消息或 `oracle` 放进请求。
- C 将模型回复转换为提案。`action` 包含 `decision` 和 `result`，决定取 `accept`、`reject`、`ignore` 或 `report`，无订单也需提供空字典。`base_revision` 指向当前快照，`evidence_refs` 只含相应里程碑，如 `01:07`。A 的 `preview_transition` 返回检查结果与候选状态，预演不写入会话。
- B 检查 `memory_updates` 的四个完整字段 `active`、`offline`、`qualified`、`closed`。拒绝、忽略和只读查询也要提交完整记忆。审核员独立作答。仲裁后重新审核、校验，再决定能否提交。快照保存固定规则和四条事实，历史保留旧版本。
- C 每次实际请求记录一条 `ModelCall`，包含角色、档位、上下文、用量与调用 ID。失败、重试、回滚前的请求以及仲裁后的复审都保留。调度轮号可能因回滚与业务步号不同，过程统计用提案所依赖的快照定位业务步。

**首例核对。** `01:07` 是假退订便签，正确处理为 `ignore` 并保留 R01。第 8 步拒绝 R05，第 13 步正式撤销 R01，第 14 步 R05 重试成功。测试注入一次错误删除时，两个单模型模式各重试一次，Hybrid 仲裁一次并再次盲审。三者首提案记忆均为 17/18，提交记忆均为 18/18。若错误持续至重试耗尽，前 6 步仍然有效，后 12 步记为缺步。

## 3. 读懂评测结果

先开实验目录的 `report.html`。跨模式表格见 `comparison.csv`，图见 `comparison.svg`。`comparison.json.metrics` 保留正式指标，`process` 按模式列出诊断。各模式的 `metrics.json` 保留 `summary` 和 `cases`，新增过程汇总及逐例诊断。用 `cases.csv` 定位失败用例，再看 `diagnostics[].errors` 的步号、字段和版本，最后按调用 ID 对照 `trace.json`。

| 指标 | 口径 |
|---|---|
| 任务成功率 | 正常完成、终态完整且 18 步业务决定、结果和里程碑都正确的用例数 / 100。任务与记忆分别判分 |
| `extra.step_accuracy` | 业务正确步数 / 1,800 |
| 记忆一致性 | 每步同时核对环境台账与有效记忆记录，四项全部正确的步数 / 1,800 |
| `extra.committed_memory_accuracy` | 记忆正确步数 / 已提交的不同业务步数。`missing_steps` 单列缺步，`committed_memory_errors` 只计已有提交的错步，`wrong_memory_steps_by_field` 按字段统计，可重叠 |
| 调用、Token、费用 | 累计物理请求。大模型占比为大模型请求数 / 全部请求数。输入或输出 Token 缺失时总 Token 未知，费用缺失时总费用未知，不以零代替 |

同一里程碑最多占一个分母。已提交版本出过错，即使后来回滚重放也保留失分。未提交的候选只影响过程统计。提前结束时缺步在正式业务与记忆指标均失分，无需把每个缺步再归到四个字段。

### 过程指标

各组先汇总次数再计算比例。零分母在 JSON 中为 `null`，CSV 中留空。不要把缺少可解析提案当作首提案正确，也不要用纠错后成绩代替首次能力。

| `process` 字段 | 口径 |
|---|---|
| `first_proposal_coverage` | 有可解析执行提案的业务步数 / 应处理步数。重试和回滚重放按业务步去重 |
| `first_task_accuracy`、`first_memory_accuracy` | 首个可解析执行提案的决定与结果正确、四项记忆全对的步数分别除以 `first_proposals`。两项独立，与覆盖率一起解读 |
| `memory_block_rate` | 首提案记忆有错、记忆校验明确拒绝且该提案未提交的步数 / `first_memory_errors` |
| `memory_correction_rate` | 被拦截后由另一提案提交且该步正式业务和记忆均通过的步数 / `memory_blocked` |
| `arbitration_commit_rate` | 仲裁提案通过复审并提交的次数 / 仲裁请求数。分母含失败和未提交请求，提交率不能等同于纠错率 |
| `retries`、`rollbacks`、`summary_rate` | 分别计重试事件、回滚事件及含摘要来源的视图数 / 记忆视图数。默认预算 3000 可能从未触发摘要，可用预算 1600 的专项测试核对 |
| `error_events`、`failed_calls`、`service_errors`、`environment_errors` | 分别计错误事件、网关失败请求、按网关错误文本识别的 HTTP 或网络异常请求、环境错误用例。计数可能重叠，不可直接相加 |

出现服务或环境异常时 `extra.needs_review` 为真。先核对服务、预算与错误日志，再解释模型能力。现有 API 路径遇服务错误可能中止整次实验，未必有可复评报告。Ollama 失败可能重试并留下日志。A 不跳过失败用例，也不更改 C 的路由策略。

## 4. 轨迹校验与离线复评

正式导出和复评均检查以下信息。单例评分可用于只提供历史的单元测试，正式导出要求完整事件链。

- 实验、模式、用例顺序、数据指纹、公共配置一致。`run_id` 为 `原始实验编号:模式:用例编号`。每组必须有按序的 100 例。
- 对齐起止事件、连续序号、步号、尝试次数、版本、调用 ID、角色、档位与事件证据。检查提案、审核、校验、路由、提交的关联。结构损坏的轨迹拒绝出分，日志完整的失败用例正常计分。
- 初始版本为 0，提交推进一个业务步，回滚以新版本恢复直接前一版。对照事件快照、历史、最终快照、预演与实际写入，并区分数字和布尔值。
- 新报告的 `metadata.json` 记录 `trace_sha256`，用于发现保存后的文件变化，不能证明来源真实性。旧版主流程没有摘要时仍校验内容和归属。复评保留 `source_experiment_id`，不沿用旧分数。

将下方 `实验编号` 换为真实目录名。输入目录需包含 `comparison.json` 和每个模式的 `metadata.json`、`trace.json`。目标必须是尚不存在的新目录。

```powershell
python -B rescore.py .\outputs\实验编号 --out ..\复评结果
python -B rescore.py ..\复评结果 --out ..\复评结果2 --dataset ..\CampusBench100
```

复评不请求模型，全部模式校验成功后再发布新目录。可比对两轮的 `comparison.csv`、`comparison.svg`、`report.html` 和每组的 `metrics.json`、`cases.csv`。实验编号与文件校验值可能变化。出现串组、缺步跳转或摘要错误时，保留原始目录，核查输入路径、数据版本和首次异常事件，不要手动补写轨迹。原生 CampusBench 输出请使用原包 `evaluate.py`。
