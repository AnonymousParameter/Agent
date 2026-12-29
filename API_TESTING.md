# 在本地检查记忆和模型接口

使用 Python 3.10 或更新版本和现有的 `requests` 依赖。命令均在仓库根目录执行。

## 离线回归

将数据包放到仓库旁边的 `../CampusBench100/`。项目中的 `data/dataset.json` 指向该目录内的 `data/`，其中应有 `test.json`、`rules.txt` 和 `gold.json`。测试不会向外部模型发送任何内容。

```sh
python -B ../CampusBench100/verify_gold.py
python -B ../CampusBench100/selftest.py
python -B -m unittest discover -s tests -v
```

未安装数据集时可单独运行最后一条命令。全量记忆回归会标记为跳过，其余测试仍可执行。测试中使用的规则替身和注入错误只验证程序行为，不能当成模型成绩。

## 最多两次请求的 API 检查

`config.example.json` 保留本地 Ollama 配置。单独的 `config.api.example.json` 用[百炼北京地域的兼容接口](https://help.aliyun.com/zh/model-studio/base-url)演示调用。它用 `qwen3.7-flash` 和 `qwen3.7-plus` 检查两档服务。原项目的 Qwen3 8B 和 32B 已列入[百炼下线清单](https://help.aliyun.com/zh/model-studio/model-depreciation)，请勿把示例两档的结果标成这两个参数规模。

在 zsh 中可临时读取对应地域的 [API Key](https://help.aliyun.com/zh/model-studio/get-api-key)，输入不会回显。已设置环境变量时直接运行 Python 命令即可。

```zsh
read -rs 'DASHSCOPE_API_KEY?请输入百炼 API Key '
echo
export DASHSCOPE_API_KEY
python -B main.py --config config.api.example.json --smoke-test
unset DASHSCOPE_API_KEY
```

每个用到的档位只发送一条固定的 JSON 指令，不读取数据包，不重试，不生成实验成绩。请求可能计费。检查通过只代表该模型能响应并返回所需格式，业务准确性仍需单独评测。

若使用其他供应商，把示例复制为 `config.api.local.json`，在两档中分别填写可信的 HTTPS 基础地址、模型 ID 和密钥环境变量名。程序自动拼接 `/chat/completions`。不要在配置里写密钥。供应商需支持非流式 Chat Completions、Bearer 认证、JSON 对象输出、temperature 和 max_tokens。不支持百炼扩展参数的服务请删除 `enable_thinking` 字段。兼容接口不传 Ollama 的 seed，日志只给实际传入的请求记录种子。

## 用 GPT 兼容网关复测

先复制 `config.api.example.json` 为 `config.api.local.json`。两个档位都保留 `provider` 为 `openai_compatible`，将 `endpoint` 改成自己的服务基础地址，并按服务商实际返回的模型列表分别填写 `model_id`。两档共用密钥时可以都设置 `api_key_env` 为 `CAMPUS_GPT_API_KEY`。删除两处百炼专用的 `enable_thinking`。本地配置副本已加入 Git 忽略列表。

```zsh
read -rs 'CAMPUS_GPT_API_KEY?请输入网关 API Key '
echo
export CAMPUS_GPT_API_KEY
python -B main.py --config config.api.local.json --smoke-test
```

确认两个模型均能返回 JSON 并检查网关报告的用量，再决定是否发送首步公开材料。试跑结束后清除当前终端中的密钥。

```zsh
python -B main.py --config config.api.local.json --trial
unset CAMPUS_GPT_API_KEY
```

兼容性检查可以把两个不同模型临时分配给两档路由。如果没有可核实的参数规模，报告应注明这一限制。Hybrid 首步直接提交时只调用常规角色，不能据此证明线上大模型仲裁已验证。

## 单步试跑与完整实验

连通性检查通过后，可以在密钥仍有效时运行 `python -B main.py --config config.api.example.json --trial`。这会发送第 01 例第 1 步的公开材料，每种模式只跑一次尝试，三种模式合计最多 11 次模型请求。若审核或校验失败，程序会报告未提交的模式并以非零状态退出。该命令不写正式成绩。

通过命令行使用 API 配置时，只有显式指定 `--full` 才会运行整套数据。完整批次会把公开任务规则、当前事件、已确认状态及各角色所需材料发送给配置的服务商。标准答案和后续事件留在本地。应先和小组确认模型、是否允许外发、价格、限流及预算。

三种模式全部完成且每步一次通过、无仲裁时共 16,200 次请求。重试与仲裁会增加调用。当前脚本没有总费用上限。示例单价为空，费用显示为未知。配置每百万输入、输出 Token 的统一币种单价后，程序按返回的 usage 粗估费用，未扣除缓存优惠或免费额度。实际收费以服务商为准。

遇到 API 认证、限流或其他 HTTP 非成功状态，程序中止批次，避免重复发送请求。网络中断前已完成的用例可在本地输出目录的部分轨迹文件中查看，未完成用例需要对照服务商的用量记录。请勿上传密钥、配置副本、数据包或运行轨迹。
