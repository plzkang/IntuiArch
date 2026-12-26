# Configure model providers

[English](providers.md) · [简体中文](providers.zh-CN.md) · [Run guide](README.md)

## Choose a configuration

For a mixed batch, copy the [example](../../examples/model-providers.json) to `providers.json`. Keep one entry per distinct configuration. Replace the placeholder names with model IDs your account can use. Prefer fixed revisions over moving aliases. The following example uses a single compatible API for both systems.

~~~json
[
  {"id":"a","provider":"api","model":"org/model-a","base_url":"https://api.example.com/v1","key_env":"BENCH_API_KEY"},
  {"id":"b","provider":"api","model":"org/model-b","base_url":"https://api.example.com/v1","key_env":"BENCH_API_KEY"}
]
~~~

Replace the example address with a trusted endpoint. Keep credentials in the environment. The batch plan records the configuration, including the endpoint and the variable name. Never embed secrets in URLs or JSON.

~~~sh
intuiarch model providers providers.json
intuiarch model providers providers.json --check-tools
~~~

The first check validates syntax and settings. The second also probes the selected CLI versions. Neither calls a model. Use `--providers providers.json` with `intuiarch model init`. For a Codex-only batch, you can instead specify one or more `--model` options and optionally supply a shared `--effort`. Choose one method.

## Fields and credentials

Each entry needs a unique `id`, a `provider` and a `model`. The local ID must match `[A-Za-z0-9][A-Za-z0-9_.-]{0,79}`. The provider receives the model name, which can include a namespace such as `org/model` for API calls.

| Provider | Authentication | Optional settings |
| --- | --- | --- |
| `codex` | Authenticated Codex CLI | `effort` accepts `low`, `medium` (default), `high`, `xhigh`, `max` |
| `claude-code` | [Claude Code](https://code.claude.com/docs/en/cli-reference) via `claude` | `effort` accepts `low`, `medium` (default), `high`, `xhigh`, `max` |
| `antigravity` | [Antigravity CLI](https://antigravity.google/docs/cli/headless/) via `agy` with bidirectional streaming JSON | Same `effort` options as Claude Code. Omit to use the model setting. Set `quota_group` to enable quota checks. |
| `dsh` | [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) with `DEEPSEEK_API_KEY` | Uses `headless` and `deepseek-official`. Set `effort` to `off`, `low`, `high` (default) or `max`. |
| `api` | OpenAI-compatible Chat Completions, no CLI needed | `base_url`, `key_env`, `max_tokens`, `reasoning_effort` |

Only use options supported by the selected model and client. Live collection checks for CLI version changes. Offline replay uses the versions in the plan. Record the provider and evaluation date when sharing results, since service-side models can change.

## Antigravity quotas and matched workloads

Use `quota_group` to check availability before each request. Choose `gemini` for model IDs starting with `gemini-` and `3p` for `claude-` or `gpt-`. If the 5-hour or weekly quota is exhausted, IntuiArch waits for availability outside the 20-minute response deadline. If it cannot verify the quota, it withholds the request. Only a confirmed quota refusal before generation can trigger an automatic retry. A request with an uncertain outcome is never resampled.

Give each queue a separate batch so one can continue while the other waits. Save the Gemini configuration as `neon.json`.

~~~json
[
  {"id":"neon","provider":"antigravity","model":"gemini-4-neon-xhigh","quota_group":"gemini"}
]
~~~

Save the other configuration as `opus.json`.

~~~json
[
  {"id":"opus","provider":"antigravity","model":"claude-opus-5-5-high","quota_group":"3p"}
]
~~~

After [preparing the physical flow](README.md), initialize both batches. The second command uses the first batch’s locked workload seeds.

~~~sh
intuiarch model init --batch runs/neon --tech "$tech" --sram runs/sram/characterization.json \
  --single --providers neon.json
intuiarch model init --batch runs/opus --tech "$tech" --sram runs/sram/characterization.json \
  --single --providers opus.json --match-workloads runs/neon
~~~

Use `--single --match-workloads PATH` only for diagnostics without public ranking. The source must be a compatible `--single` batch. IntuiArch checks its lock, task packets, scoring rules, budgets, tools, technology and measurement code. It reuses the calibration, acceptance and blind review seeds and records the source plan digest in `workload_source_sha256`. Each batch gets fresh blind IDs and its own designs and results. Keep both batch directories private.

**These commands call the models.** Run each command in its own shell with `tech` set to the same path. Batches with `quota_group` require `--jobs 1` during collection. Grade and verify each batch separately.

~~~sh
intuiarch model run --batch runs/neon --tech "$tech" --cohort trials --jobs 1
intuiarch model run --batch runs/opus --tech "$tech" --cohort trials --jobs 1
~~~

For Claude models via Antigravity, IntuiArch adds `cache_read_tokens` to the reported `input_tokens`. For other Antigravity models, the input count already includes cache reads. Missing or inconsistent token counts can trigger `INFRA_ERROR`.

## API contract

- `base_url` defaults to `https://api.openai.com/v1`. Omit the `/chat/completions` suffix. Remote services require HTTPS and Bearer authentication. `key_env` defaults to `OPENAI_API_KEY`. Only loopback endpoints may use HTTP or `"key_env": null`.
- Each request contains one user message, with streaming disabled and no tools. Use a positive integer for `max_tokens`. Supported `reasoning_effort` values are `none`, `minimal`, `low`, `medium`, `high` and `xhigh`.
- Return one complete text choice with `usage.prompt_tokens` and `usage.completion_tokens`. Native Messages and Responses protocols require a compatible gateway.

## Isolation and errors

Model mode uses a fresh working directory for each model call through a CLI. The harness disables tools where supported. Antigravity uses strict permissions and deny rules. It has no global switch to disable every tool. IntuiArch rejects reported tool calls as `TOOL_VIOLATION`. Event filtering cannot prevent every side effect, so isolate the clients from private material.

A timeout produces `BUDGET_EXCEEDED`. Missing usage, malformed responses and CLI failures can produce `INFRA_ERROR`. Check credentials and protocol compatibility before a paid run. A request with an unknown outcome is never automatically resampled.
