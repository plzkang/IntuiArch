# Technology and toolchain

[English](technology.md) · [简体中文](technology.zh-CN.md) · [Run guide](README.md)

## What do I need?

| Operation | Requirements |
| --- | --- |
| Read task templates, validate provider settings | Linux, Python 3.11 or later, IntuiArch |
| Download the IHP views | Bash, curl, GNU coreutils and internet access |
| Characterize SRAM | Icarus Verilog, VVP, standalone OpenSTA and the pinned views |
| Initialize and grade a batch | Toolchain below, matching process files and selected model clients |
| Replay a completed batch | Matching IntuiArch source, technology files, complete batch and saved evidence |

## Check the flow lock

The ASIC flow uses a C++17 compiler, Icarus with VPI development files, Yosys with ABC, OpenROAD, standalone OpenSTA and util-linux. From the repository root, check that the commands are on the search path.

~~~sh
for tool in python3 g++ iverilog iverilog-vpi vvp yosys yosys-abc openroad sta prlimit; do
  command -v "$tool" || echo "Missing: $tool"
done
~~~

A scored batch uses the [committed flow lock](../../src/intuiarch/model/common.lock.json). It fixes the implementation recipe, tool binaries, scripts and technology digests for all systems. The following read-only check lists any executable that is missing or differs from the lock.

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

No output means the executable hashes match. Initialization also checks the platform, technology files and measurement code. If you see `frozen physical tools or scripts changed`, compare the installed builds with the lock. A matching version string alone is insufficient. Changing the lock creates a different experimental condition.

The [installer](../../scripts/ihp/install.sh) fetches [IHP SRAM views](https://github.com/IHP-GmbH/IHP-Open-PDK/tree/e73adb4045731ddec21634146d536380057f6a26/ihp-sg13g2/libs.ref/sg13g2_sram) and [ORFS platform files](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts/tree/6db8d4d4e61e09480e439870b1e083476d0304ad/flow/platforms/ihp-sg13g2) and validates the [file manifest](../../src/intuiarch/model/sha256.txt). Install EDA executables separately. Keep the libraries readable by the EDA worker and separate from private batch data.

## What the model sees

The [card generator](../../src/intuiarch/model/technology_card.py) builds `public_technology` in `plan.json` from the technology views, [timing constraints](../../src/intuiarch/model/ihp/constraints.sdc) and SRAM report. The public packets in `public/` all include the same card.

- **Standard cells.** Area, leakage, load range and delay for an inverter, NAND, XOR, multiplexer, buffer and flip-flop. Delay is interpolated at 50 ps input transition and 10 fF load.
- **Single-port SRAM.** The 64×64, 256×32, 512×64 and 1024×64 macros have area, leakage, clock-to-output delay, clock-pin energy and read/write power data. Probes use 50 MHz, activity 0.2, duty cycle 0.5, transition 40 ps and load 10 fF. Clock-pin energy is already included in total power.
- **Physical constraints.** The implementation point is TT, 1.20 V, 25 °C and 20 ns. Input delays are 0.2 to 0.4 ns, output delays are −0.02 to 0.4 ns, and setup and hold uncertainty are 0.1 and 0.01 ns.

## Measurement scope

SRAM characterization checks address access, masks and write-through behavior. It cross-checks Liberty and LEF data at TT (1.20 V, 25 °C), SS (1.08 V, 125 °C) and FF (1.32 V, −55 °C). It uses upstream characterization data. It does not rerun transistor-level SPICE.

The [post-route flow](physical.md) estimates on-chip power at a fixed frequency. It excludes glitches, package effects and external memory energy. Results do not establish foundry signoff, maximum frequency or measured silicon performance.
