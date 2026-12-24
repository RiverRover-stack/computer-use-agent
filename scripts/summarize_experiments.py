import json
from pathlib import Path

RUNS_DIR = Path("experiments/runs")
OUT_FILE = Path("experiments/COMPARISON.md")


def fmt(metrics: dict, key: str, stat: str = "p50") -> str:
    val = metrics.get(key, {}).get(stat)
    return f"{val:.1f}" if isinstance(val, (int, float)) else "—"


def main() -> None:
    rows = []
    for run_dir in sorted(RUNS_DIR.iterdir()):
        cfg_file = run_dir / "config.json"
        sum_file = run_dir / "summary.json"
        if not (cfg_file.exists() and sum_file.exists()):
            continue

        cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
        summary = json.loads(sum_file.read_text(encoding="utf-8"))
        m = summary.get("metrics", {})
        c = cfg.get("config", {})

        rows.append(
            f"| `{cfg['name']}` "
            f"| {c.get('arch', '—')} "
            f"| {c.get('resolution', '—')} "
            f"| {summary.get('num_trials', 0)} "
            f"| {fmt(m, 't_ttft_ms', 'p50')} "
            f"| {fmt(m, 't_first_cmd_ms', 'p50')} "
            f"| {fmt(m, 't_total_ms', 'p50')} "
            f"| {fmt(m, 't_total_ms', 'p95')} "
            f"| `{cfg.get('git_commit', '—')}` |"
        )

    header = "# Experiment Latency Comparison (ms)\n\n| Run | Arch | Resolution | Trials | TTFT P50 | 1st Cmd P50 | Total P50 | Total P95 | Commit |\n|---|---|---|---|---|---|---|---|---|"
    OUT_FILE.write_text(header + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
    print(f"Wrote {len(rows)} run(s) to {OUT_FILE}")


if __name__ == "__main__":
    main()