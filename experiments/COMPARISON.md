# Experiment Latency Comparison (ms)

| Run | Arch | Resolution | Trials | TTFT P50 | 1st Cmd P50 | Total P50 | Total P95 | Commit |
|---|---|---|---|---|---|---|---|---|
| `phase1_baseline_768x432` | sequential | 1024x576 | 5 | 895.5 | 1238.7 | 1336.1 | 1356.4 | `uncommitted` |
| `phase1_baseline_768x432` | sequential | 768x432 | 5 | 556.2 | 914.6 | 961.2 | 966.5 | `uncommitted` |
| `phase2_concurrent_768x432` | concurrent_4loop | 768x432 | 5 | 657.1 | 986.0 | 990.4 | 1024.8 | `uncommitted` |
| `phase2_voice_768x432` | concurrent_4loop | 768x432 | 3 | 734.3 | 1104.4 | 1109.3 | 1132.4 | `uncommitted` |
| `phase1_baseline_768x432` | sequential | 768x432 | 5 | 607.6 | 978.0 | 1025.5 | 1037.3 | `284cd68` |
| `phase2_concurrent_768x432` | concurrent_4loop | 768x432 | 5 | 673.9 | 1031.1 | 1033.0 | 1083.0 | `284cd68` |
| `phase2_voice_768x432` | concurrent_4loop | 768x432 | 9 | 761.9 | 1141.8 | 1143.4 | 1523.9 | `284cd68` |
| `phase2_concurrent_768x432` | concurrent_4loop | 768x432 | 5 | 630.4 | 991.6 | 993.1 | 1018.3 | `284cd68` |
| `phase2_concurrent_768x432` | concurrent_4loop | 768x432 | 5 | 638.1 | 999.4 | 1001.3 | 1017.9 | `284cd68` |
| `phase2_concurrent_768x432` | concurrent_4loop | 768x432 | 5 | 705.3 | 1143.5 | 1145.0 | 1146.8 | `2749ff3` |
| `phase2_voice_768x432` | concurrent_4loop | 768x432 | 2 | 845.3 | 1293.8 | 1295.8 | 1307.3 | `2749ff3` |
| `phase2_voice_768x432` | concurrent_4loop | 768x432 | 15 | 843.7 | 1265.3 | 1267.1 | 1788.7 | `2749ff3` |
| `phase2_concurrent_768x432` | concurrent_4loop | 768x432 | 5 | 639.7 | 970.5 | 975.9 | 1018.7 | `2749ff3` |
