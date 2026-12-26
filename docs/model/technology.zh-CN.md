# 工艺和工具链

[English](technology.md) · [简体中文](technology.zh-CN.md) · [运行指南](README.zh-CN.md)

## 按用途准备环境

| 操作 | 依赖 |
| --- | --- |
| 浏览题面、校验接入配置 | Linux、Python 3.11 或更高版本、IntuiArch |
| 下载 IHP 工艺视图 | Bash、curl、GNU coreutils 和网络连接 |
| 表征 SRAM | Icarus Verilog、VVP、独立 OpenSTA 及指定的工艺视图 |
| 初始化批次与执行评测 | 下方列出的工具链、配套工艺文件和所选模型客户端 |
| 复算已完成的批次 | 对应的 IntuiArch 源码、工艺文件、完整批次和已保存的证据 |

## 检查流程锁

ASIC 流程使用支持 C++17 的编译器、含 VPI 开发文件的 Icarus、含 ABC 的 Yosys、OpenROAD、独立 OpenSTA 和 util-linux。在仓库根目录检查能否找到相关命令。

~~~sh
for tool in python3 g++ iverilog iverilog-vpi vvp yosys yosys-abc openroad sta prlimit; do
  command -v "$tool" || echo "Missing: $tool"
done
~~~

正式批次采用[仓库中的流程锁](../../src/intuiarch/model/common.lock.json)，为所有系统统一固定实现流程、工具二进制、脚本和工艺摘要。下列只读检查会列出缺失的工具或与流程锁不一致的可执行文件。

~~~sh
python - <<'PY'
import hashlib, json, pathlib, shutil
lock = json.loads(pathlib.Path("src/intuiarch/model/common.lock.json").read_bytes())
for name, expected in lock["binaries"].items():
    path = shutil.which(name)
    if not path:
        print(name, "missing")
        continue
    with open(path, "rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            print(name, "different binary")
PY
~~~

没有输出表示工具二进制摘要一致。初始化还要核对平台、工艺文件和测量代码。遇到 `frozen physical tools or scripts changed` 时，请核对安装的工具构建与流程锁。仅版本号相同仍可能无法通过。修改流程锁会改变实验条件。

[安装脚本](../../scripts/ihp/install.sh)下载 [IHP SRAM 视图](https://github.com/IHP-GmbH/IHP-Open-PDK/tree/e73adb4045731ddec21634146d536380057f6a26/ihp-sg13g2/libs.ref/sg13g2_sram)和 [ORFS 平台文件](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/tree/6db8d4d4e61e09480e439870b1e083476d0304ad/flow/platforms/ihp-sg13g2)，逐项核对[文件清单](../../src/intuiarch/model/sha256.txt)。EDA 工具需单独安装。确保 EDA 进程可读取工艺库，并将工艺库与批次私有数据分开。

## 模型可见信息

[技术卡生成器](../../src/intuiarch/model/technology_card.py)依据工艺视图、[时序约束](../../src/intuiarch/model/ihp/constraints.sdc)和 SRAM 报告生成 `plan.json` 的 `public_technology` 字段。`public/` 里的各题都包含同一份技术卡。

- **标准单元**　反相器、与非门、异或门、多路选择器、缓冲器和触发器的面积、漏电、负载范围和延迟。延迟取 50 ps 输入转换时间、10 fF 负载下的插值。
- **单口 SRAM**　64×64、256×32、512×64 和 1024×64 四种宏均列出面积、漏电、时钟到输出延迟、时钟引脚能量及读写功耗。探针使用 50 MHz、活动率 0.2、占空比 0.5、转换时间 40 ps 和负载 10 fF。总功耗已包含时钟引脚能量。
- **物理约束**　实现条件为 TT、1.20 V、25 °C、20 ns。输入延迟为 0.2 至 0.4 ns，输出延迟为 −0.02 至 0.4 ns，建立和保持不确定度分别为 0.1 和 0.01 ns。

## 测量范围

SRAM 表征检查地址读写、掩码和写穿行为，并在 TT（1.20 V、25 °C）、SS（1.08 V、125 °C）和 FF（1.32 V、−55 °C）工艺角核对 Liberty 和 LEF 数据。测量使用上游表征数据，未重新运行晶体管级 SPICE。

[布线后流程](physical.zh-CN.md)在固定频率下估算片上功耗，未计入毛刺、封装效应和外部存储能量。结果不能替代代工厂签核，也无法给出最高频率或硅片实测表现。
