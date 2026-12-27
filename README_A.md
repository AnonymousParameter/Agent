# CampusBench100 任务环境与评测

## 运行离线测试

使用 Python 3.10 或更新版本，无需第三方包和模型密钥。从小组已有的 CampusBench100.zip 解压出 CampusBench100 文件夹，放到与 Agent 仓库并列的位置。完整数据包保留在仓库之外。

    工作目录/
      Agent/
        tasks.py
        evaluation.py
        campus_a/
        data/dataset.json
        check_A.py
        rescore.py
      CampusBench100/
        data/
        collect.py
        evaluate.py
        verify_gold.py
        selftest.py
        report.py

在 Agent 根目录执行 `python -B check_A.py`。脚本先独立重放 100 例、每例 18 步的标准操作，再运行原包 12 项自检和框架 16 项测试。测试使用临时轨迹，不能作为模型成绩。完整实验需要接入真实记忆和调用日志。

## 接入与复评

- 原框架配置中的 `data/dataset.json` 现在指向外部 CampusBench100 数据包。标准答案只用于离线检查和评分。模型输入只使用公开规则、当前一步消息及允许访问的记忆。
- `tasks.py`、`evaluation.py` 保留 8 个 A 部分入口，具体实现见 `campus_a/`。调用示例、记忆字段和计分规则见 [联调约定](A_INTEGRATION.md)。
- 获得框架实验轨迹后，可执行 `python -B rescore.py outputs/experiment_id --out ../rescored`。请将 experiment_id 替换成实际实验编号，输出到一个尚不存在的目录。
- 每组导出 trace.json、metrics.json、metadata.json、cases.csv。跨组生成 comparison.json、comparison.csv、comparison.svg 和 report.html。不要提交运行日志、个人配置和评测答案。
