<div align="center">

![IntuiArch — 微架构设计直觉基准](docs/assets/hero.zh-CN.svg)

### 在看到布局布线结果之前，语言模型能做出怎样的微架构设计？

<p>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3b71ca?style=flat-square&labelColor=0f172a" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/PDK-IHP%20SG13G2%20130nm-475569?style=flat-square&labelColor=0f172a" alt="IHP SG13G2 130nm">
  <img src="https://img.shields.io/badge/Tasks-12%20Domains-3b71ca?style=flat-square&labelColor=0f172a" alt="12 Hardware Domains">
  <img src="https://img.shields.io/badge/Workloads-48%20Families-475569?style=flat-square&labelColor=0f172a" alt="48 Workload Families">
  <img src="https://img.shields.io/badge/EDA-Yosys%20%C2%B7%20OpenROAD%20%C2%B7%20OpenSTA-475569?style=flat-square&labelColor=0f172a" alt="Yosys OpenROAD OpenSTA">
</p>

[English](README.md) · [**简体中文**](README.zh-CN.md) · [文档](docs/README.zh-CN.md) · [任务目录](docs/model/tasks.zh-CN.md) · [评分说明](docs/model/scoring.zh-CN.md) · [运行指南](docs/model/README.zh-CN.md)

</div>

---

**IntuiArch** 评测语言模型的微架构设计直觉。模型阅读硬件规格和工艺技术卡，在无法调用 EDA 工具的情况下编写 SystemVerilog 并预测设计的功耗、性能和面积（PPA）。IntuiArch 验证 RTL，通过锁定的 ASIC 流程在 **IHP SG13G2** 上完成物理实现，对布线后网表进行门级核验，并将模型预测与实测结果逐项对照。

| 设计任务 | 负载覆盖 | 试验协议 | 物理签核流程 | 计分标尺 |
| :---: | :---: | :---: | :---: | :---: |
| **12** 个硬件领域 | **48** 个负载族（每题 `4` 类） | **3** 次试验 · **5** 个窗口（`C0`–`C4`） | IHP SG13G2 `130` nm · `50` MHz · **3** 个布线种子 | **0–100** 固定合同标尺 |

## 模型排行榜

![GPT-6.3 Astra Max 58.77 分，GPT-6.2 Astra Max 51.93 分，GPT-6.1 Sol Max 34.61 分，Gemini 4 Neon XHigh 25.06 分，DeepSeek V4.1 Flash 1214 19.66 分，GPT-6 Luna Max 11.47 分。](docs/assets/model-scores.png)

## 为什么需要 IntuiArch

两份 RTL 都能通过功能测试，哪一份更值得做成芯片？IntuiArch 评测的是模型的**微架构设计直觉**——能否在布局布线前预判不同方案的功耗、性能和面积，并据此做出取舍。

## 一次试验如何进行

以 [T03 分页注意力](docs/model/tasks.zh-CN.md)为例，设计必须让同一会话至少有 8 个读请求同时在途。究竟该为在途请求留多少个槽位？更多槽位可以隐藏访存延迟，却会增加面积和功耗。请求取消后，迟到的响应也不能影响下一次查询。

![每次试验有五个设计窗口。首交与终稿分别评测，成绩权重为 25% 和 75%。](docs/assets/trial.zh-CN.svg)

- **设计。** `model` 模式下模型仅根据提示作答，所有工具由 IntuiArch 调度。每次调用限时 20 分钟；改进窗口（`C1`–`C4`）可获得公开反馈（每窗口最多 `2` 次、共 `8` 次）以及模型上一窗口的 PPA 估计。
- **验证。** 裁判依次核验功能正确性、指定微架构机制、定向/随机压力用例和工程约束，再在 IHP SG13G2 上对合格设计完成布线后实测，并使用另一组隐藏输入执行盲评复核。
- **计分。** 每类负载族以最大化 `T^α / √(P × A)`（默认 `α = 1`）为目标，将 4 类负载的几何平均比值 `R` 映射为 `100 × R / (1 + R)`。违反任一硬门槛则该次布线计零；预测误差独立分析，不计入得分。

| 物理签核阶段 | 必须通过的验收标准 |
| --- | --- |
| **1. 综合与布线** | 在 IHP SG13G2 上完成布局、时钟树综合、全局布线与详细布线，且 DRC 违例为 `0`。 |
| **2. 电源网络与宏单元** | 通过 OpenROAD 的 `VDD`/`VSS` 连通性检查，且每个 SRAM 供电端口满足 Metal4 到 Metal5 过孔覆盖要求。 |
| **3. 时序与电学检查** | 完成寄生参数提取与独立 OpenSTA 签核，在 `20` ns 周期下全部路径组的建立/保持余量非负且无电学违例。 |
| **4. 门级网表复现** | 全部 `4` 类负载族在布线后网表上运行，事务轨迹必须与 RTL 轨迹逐字节完全一致。 |
| **5. 翻转率与功耗** | 在各工作窗口采集四值翻转活动率，核验标注覆盖率后由 OpenSTA 计算布线后功耗。 |

[评分与报告解读](docs/model/scoring.zh-CN.md) · [模型能看到哪些工艺信息](docs/model/technology.zh-CN.md) · [物理验收标准](docs/model/physical.zh-CN.md)

## 基准任务集

全部 12 道设计题覆盖三大硬件领域，每题都定义了有效工作单位、`4` 类常规负载族和必须实现的微架构机制（完整细则见[任务目录](docs/model/tasks.zh-CN.md)与[压力测试说明](docs/model/stress.zh-CN.md)）。

| 编号 | 领域 | 任务名称 | 有效工作量 | 核心微架构挑战 |
| :---: | --- | --- | --- | --- |
| [T01](src/intuiarch/contracts/t01.py) | 计算 | **RV64 处理器** | 程序迭代数 | 双发射/双退休、`32` 个在途字、`8` 读/`8` 写、`2` 级分支预测与精确异常 |
| [T02](src/intuiarch/contracts/t02.py) | 计算 | **SIMT 集群** | 线程块 | `8` 线程束 × `8` 线程、`2` 块、`12` 代栅栏、分支发散与异步拷贝 |
| [T03](src/intuiarch/contracts/t03.py) | 计算 | **分页注意力** | 完整查询数 | `2` 会话、`4`Q/`2`KV 头、`128` 位置、`8` 并发读与取消安全隔离 |
| [T04](src/intuiarch/contracts/t04.py) | 计算 | **射线遍历** | 射线查询数 | `2` 波次 `32` 射线、`16` 在途、`24` 层树、实例化与遮挡判定 |
| [T05](src/intuiarch/contracts/t05.py) | 存储与互连 | **HBM 控制器** | 有效字节数 | `4` 租户、`2` × `8` 存储体、`256` 位总线、刷新、信用与公平调度 |
| [T06](src/intuiarch/contracts/t06.py) | 存储与互连 | **闪存转换层** | 逻辑字节数 | `4` × `64` × `32` 页、垃圾回收、持久化版本与 `4` 类掉电恢复 |
| [T07](src/intuiarch/contracts/t07.py) | 存储与互连 | **分组交换** | 有效载荷字节 | `2` × `2` 交换矩阵、`2` 租户 × `2` 流、仲裁、令牌桶与拥塞标记 |
| [T08](src/intuiarch/contracts/t08.py) | 存储与互连 | **芯粒链路** | 双向唯一字节 | `4` 流、每向 `32` 槽、`544` flit、`8` 位序号、CRC、流控暂停与重传 |
| [T09](src/intuiarch/contracts/t09.py) | 流式系统 | **AV1 滤波** | 亮度像素数 | `10` 位 `4:2:0`、CDEF、Wiener、SGRPROJ 环路恢复与旁路 |
| [T10](src/intuiarch/contracts/t10.py) | 流式系统 | **MIMO 检测** | 软比特数 | `32` 天线、`8` 流层、`4` 上下文、`64`/`256`-QAM 与天线域有理数校验 |
| [T11](src/intuiarch/contracts/t11.py) | 流式系统 | **雷达成像** | 雷达帧数 | `128` × `32` 采样、`4` × `4` 阵列、CFAR、并发回读与稳定 Top `64` |
| [T12](src/intuiarch/contracts/t12.py) | 流式系统 | **行情簿** | 唯一增量发布 | 双路行情、`8` 标的、`256` 订单号、双边前 `5` 档与快照恢复 |

## 快速开始

### 给 Agent 的安装提示词

**安装 CLI**

~~~
请从 https://github.com/plzkang/IntuiArch.git 克隆项目，在 Python 3.11+ 虚拟环境中安装 IntuiArch CLI，然后读取 T03 题面并校验示例配置。
~~~

**安装物理评测依赖**

~~~
请按 IntuiArch 仓库中的 docs/model/technology.zh-CN.md 安装并校验指定版本的 EDA 工具链和 IHP SG13G2 工艺库。
~~~

### 免账号与免 EDA 工具试用

在 Linux 下使用 Python 3.11 或更高版本（零外部 Python 依赖），安装命令行工具、查看题包并在本地校验配置。以下操作无需模型凭据、工艺库或 EDA 工具。

~~~sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
intuiarch model spec T03
intuiarch model providers examples/model-providers.json
~~~

第一条 `intuiarch` 命令输出 JSON 题包模板（可重点查看 `top`、`families` 和 `spec`）；第二条在本地校验[示例配置](examples/model-providers.json)，不会发起任何推理请求。

### 支持的模型接入方式

| 提供方标识 | 后端形态 | 核心能力 |
| --- | --- | --- |
| `codex` | Codex CLI | 支持 `low` / `medium` / `high` / `xhigh` / `max` 推理档位，及 `--model` 快捷模式 |
| `claude-code` | Claude Code（`claude`） | 独立隔离工作目录与可配置推理档位 |
| `antigravity` | Antigravity CLI（`agy`） | 双向流式 JSON、`quota_group` 配额门控（`gemini` / `3p`）与同负载对照 |
| `dsh` | DeepSeek Harness（`dsh`） | 通过 `DEEPSEEK_API_KEY` 以无头模式调用 `deepseek-official` |
| `api` | 兼容 OpenAI 的 Chat Completions | 无需本地 CLI，支持 `base_url`、`key_env`、`max_tokens` 与 `reasoning_effort` |

### 运行完整评测或快速诊断

- **完整计分批次：** `12` 道题 × `3` 次独立试验（每模型共 `36` 次试验，每检查点 `3` 个布线种子，含盲评复核及榜单所需的 `2` 次独立复算背书）。
- **单次试验诊断（`--single`）：** 每题在布线种子 `1` 上执行 `1` 次试验，保留完整验证、计分与盲评，支持通过 `--jobs` 设置 `1`–`18` 并发。

关于固定版 IHP SG13G2 安装、SRAM 表征、批次采集、判分与离线复算，请参阅[模型接入指南](docs/model/providers.zh-CN.md)和[运行指南](docs/model/README.zh-CN.md)。

## 文档导航

| 文档 | 内容说明 |
| --- | --- |
| [文档总览](docs/README.zh-CN.md) | 全部评测与验证指南的入口索引 |
| [运行 Model 评测](docs/model/README.zh-CN.md) | 端到端操作指南：IHP SG13G2 安装、SRAM 表征、模型采集、判分与复算 |
| [任务目录](docs/model/tasks.zh-CN.md) | 全部任务（`T01`–`T12`）的规格摘要、有效工作单位与测量细则 |
| [评分与预测误差](docs/model/scoring.zh-CN.md) | 合同标尺公式、工程上限配置（`--alpha`、`--limits`）与 PPA 预测误差分析 |
| [模型接入指南](docs/model/providers.zh-CN.md) | CLI 与 API 配置、Antigravity 配额控制、`--match-workloads` 与隔离要求 |
| [工艺与工具链](docs/model/technology.zh-CN.md) | 必备 EDA 二进制、加密流程锁校验与公开工艺技术卡内容 |
| [物理验收标准](docs/model/physical.zh-CN.md) | 布线、电源网格检查、OpenSTA 路径组签核、`3600` 秒种子预算与保持时间重试规则 |
| [功能与压力测试](docs/model/stress.zh-CN.md) | 覆盖全部 `12` 道题的定向边界用例与受限随机压力画像 |
| [单设计可行性证明](docs/model/validation.zh-CN.md) | 用自有 RTL 跑通全部 `551` 项功能测试、布线后物理流与离线审计 |
| [门级仿真说明](scripts/ihp/largegate/README.md) | 四值布线后网表仿真架构与事务轨迹核对（英文） |

## 许可证

IntuiArch 采用 [MIT 许可证](LICENSE)。
