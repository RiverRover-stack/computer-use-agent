# Experiment Latency Comparison (ms)

| Run | Arch | Resolution | Trials | TTFT P50 | 1st Cmd P50 | Total P50 | Total P95 | Commit |
|---|---|---|---|---|---|---|---|---|
| `phase1_baseline_768x432` | sequential | 1024x576 | 5 | 895.5 | 1238.7 | 1336.1 | 1356.4 | `uncommitted` |
| `phase1_baseline_768x432` | sequential | 768x432 | 5 | 556.2 | 914.6 | 961.2 | 966.5 | `uncommitted` |
| `phase2_concurrent_768x432` | concurrent_4loop | 768x432 | 5 | 657.1 | 986.0 | 990.4 | 1024.8 | `uncommitted` |
| `phase2_voice_768x432` | concurrent_4loop | 768x432 | 3 | 734.3 | 1104.4 | 1109.3 | 1132.4 | `uncommitted` |
| `phase1_baseline_768x432` | sequential | 768x432 | 5 | 607.6 | 978.0 | 1025.5 | 1037.3 | `284cd68` |
| `phase2_concurrent_768x432` | concurrent_4loop | 768x432 | 5 | 673.9 | 1031.1 | 1033.0 | 1083.0 | `284cd68` |
