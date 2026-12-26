# Model task catalog

[English](tasks.md) · [简体中文](tasks.zh-CN.md) · [Run guide](README.md)

Each task defines a unit of useful work, 4 workload families, a hardware interface and required mechanisms. Use the task ID to print the public specification or inspect a frozen batch. The second command requires an initialized batch.

~~~sh
intuiarch model spec T03
intuiarch model spec T03 --batch runs/trials
~~~

## Compute

| Contract | Useful work | Design constraints |
| --- | --- | --- |
| [T01 · RV64](../../src/intuiarch/contracts/t01.py) | Program iterations | Dual issue and retirement, 32 in-flight words, 8 reads, 8 writes, 2 pending branch levels, wrong-path replies and precise traps |
| [T02 · SIMT](../../src/intuiarch/contracts/t02.py) | Thread blocks | 8 resident warps of 8 threads, 2 blocks, 12 barrier generations, divergence, asynchronous copies and bank conflicts |
| [T03 · Paged attention](../../src/intuiarch/contracts/t03.py) | Complete queries | 2 sessions, 4 query heads sharing 2 KV heads, 8 dimensions, 4 positions per page, up to 128 positions, 8 concurrent reads in one session |
| [T04 · Ray traversal](../../src/intuiarch/contracts/t04.py) | Ray queries | 32 rays in 2 waves, 16 in flight, 24 tree levels, instancing, nearest hits and occlusion |

## Memory and interconnect

| Contract | Useful work | Design constraints |
| --- | --- | --- |
| [T05 · HBM](../../src/intuiarch/contracts/t05.py) | Useful bytes | 4 tenants, 2 × 8 banks, 256-bit bus, 64 requests of 32 bytes per segment, refresh, credits and fairness |
| [T06 · Flash translation](../../src/intuiarch/contracts/t06.py) | Logical bytes | 4 × 64 × 32 pages, placement, garbage collection, prepare operations, commit, persistent versions and 4 power-loss scenarios |
| [T07 · Packet switch](../../src/intuiarch/contracts/t07.py) | Payload bytes | 2 × 2 switch, 2 tenants with 2 flows each, 32 packets of 1, 2, 4 or 8 bytes, arbitration, token buckets and congestion marking |
| [T08 · Chiplet link](../../src/intuiarch/contracts/t08.py) | Unique bytes in both directions | 4 flows, 32 slots per direction, 544 flits, 8-bit sequence numbers, generation tracking, CRC, pause and replay |

## Streaming systems

| Contract | Useful work | Design constraints |
| --- | --- | --- |
| [T09 · AV1](../../src/intuiarch/contracts/t09.py) | Luma pixels | 10-bit 4:2:0, first frame 24×128, 32×128 or 64×128, second frame 16×128, CDEF, Wiener, SGRPROJ and bypass |
| [T10 · MIMO](../../src/intuiarch/contracts/t10.py) | Soft bits | 32 antennas, 8 layers, 4 interleaved contexts, 64/256-QAM and an antenna-domain rational arithmetic check |
| [T11 · Radar](../../src/intuiarch/contracts/t11.py) | Radar frames | 128×32 samples, 4×4 array, CFAR, concurrent readback, angle estimation and stable top 64 |
| [T12 · Order book](../../src/intuiarch/contracts/t12.py) | Unique incremental publications | Dual feeds, 8 symbols, 256 order IDs, 1024 updates after deduplication, top 5 levels on each side and snapshot recovery |

## Measurement details

- T05 uses the saturated segment for throughput and a separately reset sparse segment for tail latency. For T03, T05 and T07, the small-sample P99 equals the observed maximum. It cannot predict production tail latency.
- For T09, let W be the first frame’s luma width and N the number of input pixels across all planes in both frames. Input lead is capped at 128W pixels, the first row is due within 6144W cycles and the run is limited to 400N + 8192 cycles. See the [libaom cross-check](../../tests/test_model_t09_12_aom.py).

Detailed notes in Chinese cover [T03 cancellation](T03.zh-CN.md), [T07 arbitration](T07.zh-CN.md) and [T12 recovery](T12.zh-CN.md). For validation across all domains, see [stress tests](stress.md).
