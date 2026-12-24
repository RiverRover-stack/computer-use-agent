from __future__ import annotations

import json
import platform
import statistics
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any


def _git_commit() -> str:
    try:
        return (
            subprocess.check_output(
                ["git", "rev-parse", "--short", "HEAD"],
                stderr=subprocess.DEVNULL,
            )
            .decode("utf-8")
            .strip()
        )
    except Exception:
        return "uncommitted"


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = (len(ordered) - 1) * (p / 100.0)
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return ordered[lo] + (ordered[hi] - ordered[lo]) * frac


class ExperimentLogger:
    """Zero-bloat local experiment logger: config.json + metrics.jsonl + summary.json."""

    def __init__(
        self,
        name: str,
        config: dict[str, Any],
        notes: str = "",
        base_dir: str | Path = "experiments/runs",
    ) -> None:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.run_id = f"{ts}_{name}"
        self.run_dir = Path(base_dir) / self.run_id
        self.run_dir.mkdir(parents=True, exist_ok=True)

        self.config_path = self.run_dir / "config.json"
        self.metrics_path = self.run_dir / "metrics.jsonl"
        self.summary_path = self.run_dir / "summary.json"
        self._trials: list[dict[str, Any]] = []

        meta = {
            "run_id": self.run_id,
            "name": name,
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "git_commit": _git_commit(),
            "host_os": f"{platform.system()} {platform.release()}",
            "python": platform.python_version(),
            "notes": notes,
            "config": config,
        }
        self.config_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")

    def log_trial(self, trial: dict[str, Any]) -> None:
        """Append one trial measurement to metrics.jsonl."""
        record = {"trial_idx": len(self._trials) + 1, **trial}
        self._trials.append(record)
        with self.metrics_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")

    def finalize(self, metric_keys: list[str] | None = None) -> dict[str, Any]:
        """Compute mean / P50 / P95 / min / max across numeric metrics and save summary.json."""
        if metric_keys is None:
            metric_keys = [
                k
                for k in (
                    "t_capture_ms",
                    "t_encode_ms",
                    "t_stt_ms",
                    "t_ttft_ms",
                    "t_first_cmd_ms",
                    "t_exec_ms",
                    "t_total_ms",
                    "payload_kb",
                )
                if any(isinstance(t.get(k), (int, float)) for t in self._trials)
            ]

        stats: dict[str, Any] = {}
        for key in metric_keys:
            vals = [float(t[key]) for t in self._trials if isinstance(t.get(key), (int, float))]
            if vals:
                stats[key] = {
                    "mean": round(statistics.mean(vals), 1),
                    "p50": round(_percentile(vals, 50), 1),
                    "p95": round(_percentile(vals, 95), 1),
                    "min": round(min(vals), 1),
                    "max": round(max(vals), 1),
                }

        aborted = sum(1 for t in self._trials if t.get("stale_aborted") is True)
        summary = {
            "run_id": self.run_id,
            "num_trials": len(self._trials),
            "stale_aborted_count": aborted,
            "metrics": stats,
        }
        self.summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return summary