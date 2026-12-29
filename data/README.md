# CampusBench100 数据接入

本仓库使用 `campus-100-v1.0`。每种模式按 `01` 至 `100` 的顺序处理 100 例，每例 18 步，共 1,800 个里程碑。请保留外部数据包的原始字节，勿将测试题、标注、答案页面、密钥或运行轨迹提交到仓库。

```text
工作目录/
├── Agent/
│   └── data/dataset.json
└── CampusBench100/
    ├── data/
    │   ├── test.json
    │   ├── rules.txt
    │   └── gold.json
    ├── verify_gold.py
    ├── selftest.py
    └── evaluate.py
```

- `dataset.json` 中的 `../../CampusBench100/data` 相对于清单所在的 `Agent/data/` 解析。默认测试按上图放置完整数据包。运行主程序时也可将 `dataset_path` 指向另一份清单、数据包目录、其 `data` 目录或 `test.json`。
- `tasks.load_dataset` 读入规则、公开输入和标注，计算指纹，拆分 `task` 与 `oracle`。`validate_dataset` 校验固定用例、里程碑和步数上限。正式实验设置 `max_steps >= 18`，示例为 30，允许回滚后重放。
- 在运行用例的进程先加载数据。调度侧只接收公开任务，用 `current_event(task, state)` 读取下一条消息。标注仅供本地校验和离线判分，不能传给模型或写到共享记忆。
- 在 `Agent` 根目录运行 `python -B check_A.py` 验证数据和评分。若指纹不符，请找回原始文件，避免用新题库复评旧轨迹。完整流程见 [A 的联调说明](../A_INTEGRATION.md)。
