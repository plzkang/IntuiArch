# 配置模型接入

[English](providers.md) · [简体中文](providers.zh-CN.md) · [运行指南](README.zh-CN.md)

## 选择配置方式

混合批次可将[配置示例](../../examples/model-providers.json)复制为 `providers.json`。每种配置保留一项，并将占位符换成账号可用的模型 ID。尽量指定固定版本，避免别名指向的模型变化。下面的例子让两个系统使用同一个兼容 API。

~~~json
[
  {"id":"a","provider":"api","model":"org/model-a","base_url":"https://api.example.com/v1","key_env":"BENCH_API_KEY"},
  {"id":"b","provider":"api","model":"org/model-b","base_url":"https://api.example.com/v1","key_env":"BENCH_API_KEY"}
]
~~~

将示例地址替换为可信服务地址，通过环境变量注入凭据。批次计划会保存配置，包括地址和变量名。请勿把密钥写入 URL 或 JSON。

~~~sh
intuiarch model providers providers.json
intuiarch model providers providers.json --check-tools
~~~

第一条命令检查格式和参数，第二条还会探测选中 CLI 的版本。两条命令都不调用模型。执行 `intuiarch model init` 时使用 `--providers providers.json`。只用 Codex 时也可传入一个或多个 `--model`，并用 `--effort` 统一指定推理强度。两种方式选其一。

## 字段和认证

每项都需要唯一的 `id`、调用方式 `provider` 和模型名 `model`。本地标识须匹配 `[A-Za-z0-9][A-Za-z0-9_.-]{0,79}`。模型名会原样传给提供方，API 模型名可包含 `org/model` 这样的命名空间。

| 调用方式 | 认证 | 可选设置 |
| --- | --- | --- |
| `codex` | 已认证的 Codex CLI | `effort` 可选 `low`、`medium`（默认）、`high`、`xhigh`、`max` |
| `claude-code` | 通过 `claude` 登录 [Claude Code](https://code.claude.com/docs/en/cli-reference) | `effort` 可选 `low`、`medium`（默认）、`high`、`xhigh`、`max` |
| `antigravity` | 登录支持双向流式 JSON 的 [Antigravity CLI](https://antigravity.google/docs/cli/headless/)，命令为 `agy` | `effort` 可选值同 Claude Code，省略时使用模型设置。设置 `quota_group` 可启用额度检查 |
| `dsh` | [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)，设置 `DEEPSEEK_API_KEY` | 使用 `headless` 和 `deepseek-official`，`effort` 可选 `off`、`low`、`high`（默认）、`max` |
| `api` | 兼容 OpenAI 的 Chat Completions，无需 CLI | `base_url`、`key_env`、`max_tokens`、`reasoning_effort` |

只使用所选模型和客户端支持的选项。采集时会检查 CLI 版本是否变化，离线复算使用计划中的版本。服务端模型可能变动，分享结果时请附上调用方式和评测日期。

## Antigravity 额度与跨批次负载匹配

设置 `quota_group` 后，IntuiArch 在每次请求前检查剩余额度。模型 ID 以 `gemini-` 开头时选 `gemini`，以 `claude-` 或 `gpt-` 开头时选 `3p`。若 5 小时额度或每周额度耗尽，IntuiArch 会等待额度恢复，等待时间不计入单次回复的 20 分钟时限。无法核实额度时，控制器暂停派发。只有确认生成前因额度不足被拒的请求才会自动重试，结果不明的请求不会重抽。

为各队列分别建批次，这样其中一个等待时，另一个仍可继续。将 Gemini 的配置保存为 `neon.json`。

~~~json
[
  {"id":"neon","provider":"antigravity","model":"gemini-4-neon-xhigh","quota_group":"gemini"}
]
~~~

将另一个队列的配置保存为 `opus.json`。

~~~json
[
  {"id":"opus","provider":"antigravity","model":"claude-opus-5-5-high","quota_group":"3p"}
]
~~~

按[运行指南](README.zh-CN.md)准备好物理流程后，初始化两个批次。第二条命令使用第一批锁定的负载种子。

~~~sh
intuiarch model init --batch runs/neon --tech "$tech" --sram runs/sram/characterization.json \
  --single --providers neon.json
intuiarch model init --batch runs/opus --tech "$tech" --sram runs/sram/characterization.json \
  --single --providers opus.json --match-workloads runs/neon
~~~

`--single --match-workloads PATH` 仅用于不参与公开排名的诊断，来源须为兼容的 `--single` 批次。IntuiArch 核对来源批次的锁、题包、评分规则、预算、工具、工艺和测量代码。新批次复用校准、验收和盲评复核的种子，并在 `workload_source_sha256` 中记录来源计划摘要。各批次分别生成盲评标识，独立采集设计和结果。两个批次目录都应保密。

**以下命令会调用模型。** 可在两个终端中分别执行，每个终端的 `tech` 都设为同一路径。配置了 `quota_group` 的批次在采集阶段必须使用 `--jobs 1`。后续分别对两个批次评分和复算。

~~~sh
intuiarch model run --batch runs/neon --tech "$tech" --cohort trials --jobs 1
intuiarch model run --batch runs/opus --tech "$tech" --cohort trials --jobs 1
~~~

通过 Antigravity 调用 Claude 模型时，IntuiArch 将 `cache_read_tokens` 加到服务报告的 `input_tokens` 上。其他 Antigravity 模型的输入计数已包含缓存读取量。缺少 token 用量或计数不一致可能触发 `INFRA_ERROR`。

## API 协议

- `base_url` 默认为 `https://api.openai.com/v1`，省略末尾的 `/chat/completions`。远程服务须使用 HTTPS 和 Bearer 认证。`key_env` 默认为 `OPENAI_API_KEY`。只有本机回环地址允许 HTTP 或 `"key_env": null`。
- 每次请求只发送一条用户消息，关闭流式输出，不附加工具。`max_tokens` 须为正整数。`reasoning_effort` 可选 `none`、`minimal`、`low`、`medium`、`high`、`xhigh`。
- 服务须返回一个完整文本结果及 `usage.prompt_tokens` 和 `usage.completion_tokens`。原生 Messages 和 Responses 协议需要兼容网关。

## 隔离与错误处理

Model 模式每次通过 CLI 调用模型时都会创建新的工作目录，并在客户端支持时关闭工具。Antigravity 采用严格权限和拒绝规则，缺少全局禁用所有工具的开关。IntuiArch 将检测到的工具调用记为 `TOOL_VIOLATION` 并拒收回答。事件过滤无法阻止所有副作用，请将客户端与私有资料隔离。

超时记为 `BUDGET_EXCEEDED`。缺少用量、响应格式异常或 CLI 执行失败可能触发 `INFRA_ERROR`。付费运行前请核对凭据和协议兼容性。结果不明的请求不会自动重抽。
