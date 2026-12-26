# 运行 Model 评测

[English](README.md) · [简体中文](README.zh-CN.md) · [文档](../README.zh-CN.md)

每批可评测一个或多个系统，覆盖 12 道题，每个系统每题独立试验 3 次。每个系统共 36 次试验，每次试验最多调用模型 9 次。准备算力和模型额度之前，可以先浏览全部题面，检查配置。

如需快速诊断，可在第 4 步的 `intuiarch model init` 命令中加入 `--single`。每个系统每题只跑 1 次，使用布线种子 1，保留完整的验证、评分和盲评复核。诊断批次的 `intuiarch model run` 在 `trials` 阶段可用 `--jobs` 指定 1 至 18 个并发任务。请按账号额度和机器资源选择并发数。

## 1. 浏览题面

按[首页说明](../../README.zh-CN.md)安装命令行工具。以下示例在仓库根目录用 Bash 运行，保持虚拟环境处于激活状态。

~~~sh
intuiarch model spec T03 | python -c 'import json, sys; print(json.load(sys.stdin)["spec"])'
intuiarch model providers examples/model-providers.json
~~~

第一条命令以纯文本显示题面。可从[任务目录](tasks.zh-CN.md)选取其他题号。第二条命令在本地校验配置示例。这两步无需模型或硬件工具。如果已有 RTL，可以直接[验证单份设计](validation.zh-CN.md)。

## 2. 指定参评系统

~~~sh
cp examples/model-providers.json providers.json
~~~

编辑副本，只保留要运行的系统，替换全部模型名占位符，使用 API 时还需设置服务地址。认证和可选参数见[模型接入指南](providers.zh-CN.md)。评测单个 Codex 模型时可以跳过配置文件和校验。先将 `MODEL` 设为账号可用的模型 ID，再将初始化命令中的 `--providers providers.json` 替换为 `--model "$MODEL" --effort max`，确认该模型支持所选推理强度。比较多个模型时可重复传入 `--model`。

~~~sh
intuiarch model providers providers.json --check-tools
~~~

此命令探测所选 CLI 的版本。账号认证、模型可用性和 API 连通性仍须单独确认。

## 3. 准备物理实现环境

使用独立的 Linux 账号运行，隔离批次私有目录，避免模型工具或不受信任的 RTL 读取其中的内容。[工艺指南](technology.zh-CN.md)列出了工具要求及[流程锁](../../src/intuiarch/model/common.lock.json)的校验方式。**正式评测前请先确认兼容性。** 初始化同时检查工具版本和可执行文件摘要。

为 IHP SG13G2 工艺视图选择一个尚不存在的目录。安装脚本会下载指定的文件并核对摘要。已有工艺时，将 `tech` 设为其绝对路径，跳过下载。

~~~sh
mkdir -p work
tech="$PWD/work/ihp"
bash scripts/ihp/install.sh "$tech"
~~~

~~~sh
umask 077
intuiarch model characterize --tech "$tech" --batch runs/sram
~~~

确认已生成 `runs/sram/characterization.json`。表征报告仅适用于相同的工艺视图。后续命令沿用当前 Shell 中的 `tech`。

## 4. 冻结并检查批次

每个批次使用新目录。如需设置 `--alpha` 或 `--limits` 等[评分参数](scoring.zh-CN.md)，请在此步指定。初始化锁定参评系统、公开题包、评分规则、输入种子、评测代码和工具，不调用模型。

~~~sh
batch=runs/trials
intuiarch model init --batch "$batch" --tech "$tech" \
  --sram runs/sram/characterization.json --providers providers.json
intuiarch model spec T03 --batch "$batch"
intuiarch model status --batch "$batch"
~~~

冻结后的题包包含工艺技术卡。继续前请核对题目、工作单位和约束。妥善保管 `plan.json`、`blind.json`、`seeds.json`、模型回复及设计文件。

## 5. 采集设计

**此步会调用所选模型，可能产生费用。** 请先在环境中配置所需凭据。

~~~sh
intuiarch model run --batch "$batch" --tech "$tech" --cohort trials --jobs 2
intuiarch model status --batch "$batch"
~~~

每次试验从空白设计开始。C0 收取首份回复。C1 至 C4 每窗最多执行 2 次公开检查，合计最多 8 次。每次模型调用独立限时 20 分钟，含推理和输出。每条提示都会说明时限，公开检查单独计时。超时丢弃未完成的回答。若用量未知，控制器冻结该次试验的后续调用。首窗上限为 120000 个 token，整次试验累计上限为 600000 个 token，均合计输入与输出。

中断后对同一批次重复执行 `run`。控制器会复用已有回执。已发出却没有回执的请求需要核查基础设施。进入裁判阶段前检查 `trials` 下的 `sealed`。

## 6. 评测、复算和读分

~~~sh
intuiarch model adjudicate --batch "$batch" --tech "$tech" --cohort trials --jobs 2 --physical-jobs 1
intuiarch model verify --batch "$batch" --tech "$tech" --cohort trials
intuiarch model score --batch "$batch" --tech "$tech" > "$batch/public.json"
intuiarch model score --batch "$batch" --tech "$tech" --private > "$batch/private.json"
intuiarch model predictions --batch "$batch" --tech "$tech" > "$batch/predictions.json"
~~~

裁判以匿名标识对 C0 和 C4 分别运行验收集及独立复核集。每个布线种子在两套输入间共用 1 小时预算，包含符合条件的修复。`verify` 复算已保存的证据，无需再次调用模型。`--jobs` 可取 1 至 4，`--physical-jobs` 可取 1 至 2。

从 `public.json` 查看通过率和阻止发布的原因。在 `private.json` 中查看总分 `systems.<id>.score` 及其上下界 `systems.<id>.score_bounds`。用 `predictions.json` 分析预测误差。比较结果前请阅读[评分与报告解读](scoring.zh-CN.md)。

## IntuiArch Model 得分对比

![GPT-6.3 Astra Max 58.77 分，GPT-6.2 Astra Max 51.93 分，GPT-6.1 Sol Max 34.61 分，Gemini 4 Neon XHigh 25.06 分，DeepSeek V4.1 Flash 1214 19.66 分，GPT-6 Luna Max 11.47 分。](../assets/model-scores.png)
