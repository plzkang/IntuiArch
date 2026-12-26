<div align="center">

![IntuiArch — Microarchitectural Intuition Benchmark](docs/assets/hero.svg)

### How well can a language model design a microarchitecture before it sees the layout?

<p>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3b71ca?style=flat-square&labelColor=0f172a" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/PDK-IHP%20SG13G2%20130nm-475569?style=flat-square&labelColor=0f172a" alt="IHP SG13G2 130nm">
  <img src="https://img.shields.io/badge/Tasks-12%20Domains-3b71ca?style=flat-square&labelColor=0f172a" alt="12 Hardware Domains">
  <img src="https://img.shields.io/badge/Workloads-48%20Families-475569?style=flat-square&labelColor=0f172a" alt="48 Workload Families">
  <img src="https://img.shields.io/badge/EDA-Yosys%20%C2%B7%20OpenROAD%20%C2%B7%20OpenSTA-475569?style=flat-square&labelColor=0f172a" alt="Yosys OpenROAD OpenSTA">
</p>

[**English**](README.md) · [简体中文](README.zh-CN.md) · [Documentation](docs/README.md) · [Task Catalog](docs/model/tasks.md) · [Scoring](docs/model/scoring.md) · [Run Guide](docs/model/README.md)

</div>

---

**IntuiArch** measures microarchitectural intuition in language models. Given a hardware specification and a process technology card, a model writes SystemVerilog and predicts the design’s power, performance and area (PPA) without access to EDA tools. IntuiArch verifies the RTL, implements it through a locked ASIC flow on **IHP SG13G2**, checks the routed netlist at gate level and compares the model’s forecast against post-route measurements.

| Tasks | Workloads | Trial Protocol | Physical Signoff Flow | Score Scale |
| :---: | :---: | :---: | :---: | :---: |
| **12** hardware domains | **48** families (`4` per task) | **3** trials · **5** windows (`C0`–`C4`) | IHP SG13G2 `130` nm · `50` MHz · **3** route seeds | **0–100** fixed contract scale |

## Leaderboard

![GPT-6.3 Astra Max 58.77, GPT-6.2 Astra Max 51.93, GPT-6.1 Sol Max 34.61, Gemini 4 Neon XHigh 25.06, DeepSeek V4.1 Flash 1214 19.66, GPT-6 Luna Max 11.47.](docs/assets/model-scores.png)

## Why IntuiArch?

If two RTL designs both pass the functional tests, which one would you put on a chip? IntuiArch tests a model’s **microarchitectural intuition** by asking it to anticipate and weigh the power, performance and area tradeoffs before placement and routing.

## Inside a trial

Take [T03, paged attention](docs/model/tasks.md). One session must keep at least 8 memory reads in flight at once. How much state should the design reserve for outstanding reads? Extra slots may hide memory latency, but each slot costs area and power. A late reply from a canceled request must never corrupt the next query.

![Each trial has five design windows. IntuiArch evaluates the first and last designs independently and weights their scores 25% and 75%.](docs/assets/trial.svg)

- **Design.** In `model` mode the model works from the prompt alone while IntuiArch runs all tools. Each call has a 20-minute limit. Refinement windows (`C1`–`C4`) receive public feedback (up to `2` checks per window, `8` total) and the model’s previous PPA estimate.
- **Verify.** The evaluator checks functionality, required microarchitectural mechanisms, directed/random stress profiles and engineering limits, then implements eligible designs on IHP SG13G2 and cross-checks them on hidden blind-review inputs.
- **Score.** For each workload family, maximize `T^α / √(P × A)` with `α = 1` by default, mapping the 4-family geometric mean ratio `R` to `100 × R / (1 + R)`. Any failed hard requirement gives zero for that route. Predictions are analyzed separately and carry no points.

| Physical Stage | Required Signoff Criterion |
| --- | --- |
| **1. Synthesis & Routing** | Complete placement, CTS, global and detailed routing on IHP SG13G2 with `0` DRC violations. |
| **2. Power Grid & Macros** | OpenROAD `VDD`/`VSS` connectivity check plus Metal4-to-Metal5 via coverage on every SRAM supply port. |
| **3. Timing & Electrical** | Parasitic extraction and standalone OpenSTA signoff with nonnegative setup/hold slack across all path groups at `20` ns. |
| **4. Gate-Level Replay** | All `4` workload families executed on the routed netlist must match RTL transaction traces byte for byte. |
| **5. Activity & Power** | Four-state switching activity collected per work window with verified annotation coverage and post-route OpenSTA power. |

[How scores work](docs/model/scoring.md) · [What the model sees](docs/model/technology.md) · [Physical acceptance criteria](docs/model/physical.md)

## Benchmark tasks

All 12 tasks span three architectural domains, each specifying a unit of useful work, `4` regular workload families and required microarchitectural mechanisms (see the full [task catalog](docs/model/tasks.md) and [stress suite](docs/model/stress.md)).

| ID | Domain | Task | Useful Work | Core Microarchitectural Challenge |
| :---: | --- | --- | --- | --- |
| [T01](src/intuiarch/contracts/t01.py) | Compute | **RV64 core** | Program iterations | Dual issue/retire, `32` in-flight words, `8`R/`8`W, `2` branch levels, precise traps |
| [T02](src/intuiarch/contracts/t02.py) | Compute | **SIMT cluster** | Thread blocks | `8` warps × `8` threads, `2` blocks, `12` barrier gens, divergence & async copies |
| [T03](src/intuiarch/contracts/t03.py) | Compute | **Paged attention** | Complete queries | `2` sessions, `4`Q/`2`KV heads, `128` positions, `8` concurrent reads & safe cancel |
| [T04](src/intuiarch/contracts/t04.py) | Compute | **Ray traversal** | Ray queries | `32` rays in `2` waves, `16` in flight, `24` tree levels, instancing & occlusion |
| [T05](src/intuiarch/contracts/t05.py) | Memory & Interconnect | **HBM controller** | Useful bytes | `4` tenants, `2` × `8` banks, `256`-bit bus, refresh, credits & fairness |
| [T06](src/intuiarch/contracts/t06.py) | Memory & Interconnect | **Flash translation** | Logical bytes | `4` × `64` × `32` pages, GC, persistent versions & `4` power-loss recoveries |
| [T07](src/intuiarch/contracts/t07.py) | Memory & Interconnect | **Packet switch** | Payload bytes | `2` × `2` switch, `2` tenants × `2` flows, arbitration, token buckets & ECN marking |
| [T08](src/intuiarch/contracts/t08.py) | Memory & Interconnect | **Chiplet link** | Bidirectional unique bytes | `4` flows, `32` slots/dir, `544` flits, `8`-bit seq, CRC, pause & replay |
| [T09](src/intuiarch/contracts/t09.py) | Streaming Systems | **AV1 filtering** | Luma pixels | `10`-bit `4:2:0`, CDEF, Wiener, SGRPROJ restoration & bypass |
| [T10](src/intuiarch/contracts/t10.py) | Streaming Systems | **MIMO detection** | Soft bits | `32` antennas, `8` layers, `4` contexts, `64`/`256`-QAM & rational arithmetic check |
| [T11](src/intuiarch/contracts/t11.py) | Streaming Systems | **Radar imaging** | Radar frames | `128` × `32` samples, `4` × `4` array, CFAR, concurrent readback & stable top `64` |
| [T12](src/intuiarch/contracts/t12.py) | Streaming Systems | **Order book** | Incremental publications | Dual feeds, `8` symbols, `256` order IDs, top `5` levels/side & snapshot recovery |

## Quick start

### Installation prompts for your coding agent

**Install the CLI**

~~~
Clone https://github.com/plzkang/IntuiArch.git and install the IntuiArch CLI in a Python 3.11+ virtual environment, then read the T03 specification and validate the example provider configuration.
~~~

**Install dependencies for physical evaluation**

~~~
Follow docs/model/technology.md in the IntuiArch repository to install and verify the pinned EDA toolchain and IHP SG13G2 PDK.
~~~

### Explore without credentials or EDA tools

On Linux with Python 3.11 or later (zero external Python dependencies), install the CLI, inspect a task packet and validate a provider file locally. These commands require no model accounts, PDK files or EDA tools.

~~~sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
intuiarch model spec T03
intuiarch model providers examples/model-providers.json
~~~

The first `intuiarch` command prints the JSON task packet (`top`, `families`, `spec`). The second validates the [example configuration](examples/model-providers.json) locally without making any inference requests.

### Supported model providers

| Provider | Backend | Key Capabilities |
| --- | --- | --- |
| `codex` | Codex CLI | `low` / `medium` / `high` / `xhigh` / `max` effort; single-flag `--model` shortcut |
| `claude-code` | Claude Code (`claude`) | Isolated working directories with configurable reasoning effort |
| `antigravity` | Antigravity CLI (`agy`) | Bidirectional streaming JSON, `quota_group` gating (`gemini` / `3p`) & matched workloads |
| `dsh` | DeepSeek Harness (`dsh`) | Headless `deepseek-official` harness via `DEEPSEEK_API_KEY` |
| `api` | OpenAI-compatible Chat Completions | No CLI required; supports `base_url`, `key_env`, `max_tokens` and `reasoning_effort` |

### Run a full or diagnostic benchmark

- **Full scored batch:** `12` tasks × `3` independent trials (`36` trials per model, `3` routing seeds per checkpoint, blind review and `2` independent replay attestations for ranking).
- **Single-trial diagnostic (`--single`):** `1` trial per task on routing seed `1` with full validation, scoring, blind review and `1`–`18` concurrent jobs via `--jobs`.

See [Configure providers](docs/model/providers.md) and the [Run guide](docs/model/README.md) for the pinned IHP SG13G2 installation, SRAM characterization, batch collection, grading and offline replay.

## Documentation

| Guide | What it covers |
| --- | --- |
| [Documentation Hub](docs/README.md) | Overview and quick routing across all Model and validation guides |
| [Run a Model Evaluation](docs/model/README.md) | End-to-end walkthrough: IHP SG13G2 setup, SRAM characterization, collection, grading and replay |
| [Task Catalog](docs/model/tasks.md) | Detailed specs, work units, measurement rules and domain notes (`T01`–`T12`) |
| [Scoring & Prediction Errors](docs/model/scoring.md) | Contract-scale math, engineering limits (`--alpha`, `--limits`) and PPA forecasting error analysis |
| [Configure Model Providers](docs/model/providers.md) | CLI and API configuration, Antigravity quota gating, `--match-workloads` and isolation rules |
| [Technology & Toolchain](docs/model/technology.md) | Required EDA binaries, cryptographic flow lock checks and public technology card contents |
| [Physical Acceptance Criteria](docs/model/physical.md) | Routing, power-grid checks, OpenSTA path-group signoff, `3600` s route budgets and hold-retry rules |
| [Functional & Stress Tests](docs/model/stress.md) | Directed corner cases and constrained-random stress profiles across all `12` tasks |
| [Single-Design Feasibility Proof](docs/model/validation.md) | Verify your own RTL against all `551` functional cases, post-route flow and offline auditor |
| [Gate-Level Simulation](scripts/ihp/largegate/README.md) | Four-state routed-netlist simulation architecture and trace checking |

## License

IntuiArch is licensed under the [MIT License](LICENSE).
