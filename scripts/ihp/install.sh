#!/usr/bin/env bash
# Fetch only the pinned IHP Open PDK and ORFS views used by this worker.
set -eu -o pipefail
dir=${1:?provide a fresh destination for the PDK}
lock=$(realpath "$(dirname "$0")/../../src/intuiarch/model/sha256.txt")
mkdir "$dir"
cd "$dir"
pdk=https://raw.githubusercontent.com/IHP-GmbH/IHP-Open-PDK/e73adb4045731ddec21634146d536380057f6a26/ihp-sg13g2/libs.ref/sg13g2_sram
orfs=https://raw.githubusercontent.com/The-OpenROAD-Project/OpenROAD-flow-scripts/6db8d4d4e61e09480e439870b1e083476d0304ad/flow/platforms/ihp-sg13g2
while read -r hash f; do
    case "$f" in
        core.v) url=$pdk/verilog/RM_IHPSG13_1P_core_behavioral_bm_bist.v ;;
        RM_*.v) url=$pdk/verilog/$f ;;
        RM_*.lef) url=$pdk/lef/$f ;;
        RM_*.txt) url=$pdk/doc/$f ;;
        RM_*.lib) url=$pdk/lib/$f ;;
        *.lef) url=$orfs/lef/$f ;;
        *.lib) url=$orfs/lib/$f ;;
        *.v) url=$orfs/verilog/$f ;;
        *) url=$orfs/$f ;;
    esac
    curl --proto '=https' --proto-redir '=https' --retry 3 --fail --location --silent --show-error "$url" -o "$f"
    printf '%s  %s\n' "$hash" "$f" | sha256sum -c -
done < "$lock"
