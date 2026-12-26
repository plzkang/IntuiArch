# 用自己的 RTL 验证题目可达性

[English](validation.md) · [简体中文](validation.zh-CN.md)

[Model 运行指南](README.zh-CN.md) · [压力测试](stress.zh-CN.md) · [物理验收规则](physical.zh-CN.md)

一份 RTL 通过全部公开功能、机制和服务要求，再完成一次合格的物理实现与功耗测量，即可证明该题至少存在一个解。所有记录必须对应同一份源码。证明设计及其 PPA 不参与模型排名、门槛设定或分数归一化。

以下流程适合验证自备的设计，无需模型账号。只想检查某类边界时，可直接使用 [`intuiarch model stress`](stress.zh-CN.md)。

## 1. 准备源码和工艺

在仓库根目录使用 Bash。按[运行指南](README.zh-CN.md)安装与流程锁相符的工具和工艺，将 `tech` 设为工艺目录。以 T02 为例，把自己的 RTL 放到 `designs/T02/design.sv`。使用新的证据目录，后续步骤在同一终端执行。

~~~sh
export PYTHONPATH="$PWD/src" PYTHONDONTWRITEBYTECODE=1
umask 077
bundle=runs/proof
t=T02
base="$bundle/$t"
rtl="$base/design.sv"
mkdir -p "$base"
cp "designs/$t/design.sv" "$rtl"
cp src/intuiarch/model/common.lock.json "$bundle/flow.lock.json"
~~~

## 2. 验证功能和机制

~~~sh
python3 scripts/ihp/proof_functional.py "$t" --rtl "$rtl" --tech "$tech" --batch "$base/checks"
~~~

检查 `checks/summary.json` 的 `status` 和 `coverage`。失败时从 `checks/defects.json` 查找工况和种子，逐项结果见 `checks/receipts.jsonl`。修订 RTL 后另建证据目录，避免混合不同设计的记录。除自动检查外，还应阅读 RTL，确认实际实现了题面要求的机制。

[公开测试矩阵](../../scripts/ihp/proof_functional.py)覆盖以下工况。数量按全部 12 题计算，单题只运行其对应部分。

| 类别 | 范围 | 工况数 |
| --- | --- | ---: |
| 常规 | 每题四个负载族，各取种子 0、1、123 | 144 |
| 定向边界 | T02 两项、T07 三项，其余各一项 | 15 |
| 受约束随机 | 每题一个随机模式，种子 0 至 31 | 384 |

## 3. 运行题目要求的补测

六道题另有八项补测。以下命令按 `t` 选择对应脚本。其余题目可直接进入物理测量。

~~~sh
args=(--rtl "$rtl" --tech "$tech")
case "$t" in
  T01|T02|T12) python3 scripts/ihp/review_cases.py "$t" "${args[@]}" --batch "$base/review" ;;
  T05) python3 scripts/ihp/review_refresh.py "${args[@]}" --batch "$base/review" ;;
  T07) python3 scripts/ihp/review_switch.py "${args[@]}" --batch "$base/review" ;;
  T09) python3 scripts/ihp/review_restoration.py "${args[@]}" --batch "$base/review" ;;
esac
if [[ "$t" == T12 ]]; then
  python3 scripts/ihp/review_order_bank.py "${args[@]}" --batch "$base/bank/same"
  python3 scripts/ihp/review_order_bank.py "${args[@]}" --batch "$base/bank/spread" --spread
fi
~~~

| 题目 | 补测目的 |
| --- | --- |
| T01 | 检查未退休的零值存储能否正确前递。 |
| T02 | 检查不同 warp 的嵌套分支能否独立恢复。 |
| T05 | 检查刷新与栅栏相遇时能否维持多银行并行。 |
| [T07](T07.zh-CN.md) | 起发前逐拍交替租户权重，按实际起发拍核验仲裁。 |
| T09 | 连续使用 SGRPROJ 恢复滤波，检验吞吐与延迟。 |
| [T12](T12.zh-CN.md) | 检查集中更新同档买价，再对比两组仅改变热点订单编号映射的输入。 |

## 4. 实现并测量

全部功能检查通过后，取常规种子 0 的四族报告，使用布线种子 1 进行[统一物理实现](physical.zh-CN.md)。每份证明使用一个合格布局，正式模型评分采用三个布线种子。

~~~sh
report="$base/checks/measurements/basic/0/report.json"
python3 scripts/ihp/fixed_flow_v4.py --tech "$tech" --lock "$bundle/flow.lock.json" \
  --task "$t" --rtl "$rtl" --report "$report" --route 1 --out "$base/physical"
~~~

## 5. 离线复核

[复核程序](../../scripts/ihp/verify_common.py)读取源码、功能记录、补测和布线后测量，核对事务、供电、时序及功耗，不再调用 EDA。保留原始文件，证据目录中不要使用符号链接。

~~~sh
python3 scripts/ihp/verify_common.py --bundle "$bundle" --tech "$tech" "$t"
~~~

单题返回 `status=PASS` 表示该题证据通过，`complete=false` 表示检查范围仅为子集。要验证全部题目，在同一 `bundle` 下依次为 T01 至 T12 建立各自的子目录并完成上述步骤，再省略最后的题号。

~~~sh
python3 scripts/ihp/verify_common.py --bundle "$bundle" --tech "$tech"
~~~

完整通过时须同时满足 `status=PASS` 和 `complete=true`。此时 `regular_and_stress=543`、`additional=8`，共 551 个功能工况。`gate_families=48` 单独统计四族门级测量窗口。以上结论仅覆盖给定输入和工艺条件。
