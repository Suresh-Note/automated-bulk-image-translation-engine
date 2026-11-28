"""Run the project's Locust workload on a disposable authenticated workspace."""

import argparse
import csv
import json
import os
import subprocess
import sys
from time import monotonic, sleep

import httpx
import psutil

from tests.staging import running_stage


def run_stage(folder, stage, backend, index, users, seconds):
    env = dict(os.environ, IMAGE_TRANSLATE_TEST_MANIFEST=str(folder / "stage.json"),
               IMAGE_TRANSLATE_TEST_SCENARIO=str(index), PYTHONUTF8="1")
    prefix = folder / f"load-{users}"
    command = [sys.executable, "-m", "locust", "-f", "tests/locustfile.py", "--headless", "--only-summary",
               "--users", str(users), "--spawn-rate", str(users), "--run-time", f"{seconds}s",
               "--stop-timeout", "5", "--csv", str(prefix)]
    live = psutil.Process(backend.pid)
    memory = []
    max_cpu = 0.0
    previous = None
    log = prefix.with_suffix(".log")
    with log.open("w", encoding="utf-8") as output, subprocess.Popen(command, env=env, stdout=output, stderr=output) as load:
        try:
            deadline = monotonic() + seconds + 35
            while load.poll() is None:
                if backend.poll() is not None or monotonic() >= deadline:
                    raise RuntimeError("Local load test exceeded its runtime or its backend exited")
                processes = [live, *live.children(recursive=True)]
                memory.append(sum(process.memory_info().rss for process in processes) / (1024 ** 2))
                elapsed = monotonic()
                cpu = sum(sample.user + sample.system for sample in (process.cpu_times() for process in processes))
                if previous:
                    previous_time, previous_cpu = previous
                    max_cpu = max(max_cpu, (cpu - previous_cpu) / (elapsed - previous_time) * 100)
                previous = elapsed, cpu
                sleep(0.3)
        finally:
            if load.poll() is None:
                load.terminate()
    stats_path = folder / (prefix.name + "_stats.csv")
    if not stats_path.is_file():
        raise RuntimeError(log.read_text(encoding="utf-8", errors="replace")[-2500:])
    with stats_path.open(encoding="utf-8", newline="") as report:
        stats = {row["Name"]: row for row in csv.DictReader(report)}
    total = stats["Aggregated"]
    checks = [row for name, row in stats.items() if name.startswith("Cross-member access")]
    return {"users": users, "requests": int(total["Request Count"]), "errors": int(total["Failure Count"]),
            "progress_p95_ms": stats["GET progress"]["95%"], "history_p95_ms": stats["GET history"]["95%"],
            "cross_member_requests": sum(int(row["Request Count"]) for row in checks),
            "cross_member_errors": sum(int(row["Failure Count"]) for row in checks),
            "duplicate_checks": int(stats["POST duplicate batch"]["Request Count"]),
            "duplicate_errors": int(stats["POST duplicate batch"]["Failure Count"]),
            "peak_rss_mib": round(max(memory), 1), "final_rss_mib": round(memory[-1], 1), "peak_cpu_percent": round(max_cpu, 1)}


def verify_batches(stage, users, index):
    terminal = set()
    deadline = monotonic() + 25
    with httpx.Client(base_url=stage["backend"], timeout=5) as client:
        while monotonic() < deadline:
            for user in stage["users"][:users]:
                if user["id"] in terminal:
                    continue
                response = client.get("/batches?limit=10", headers={"Authorization": "Bearer " + user["access"]})
                response.raise_for_status()
                batches = [row for row in response.json() if row["first_filename"] == f"fixture-{index}.png"]
                if len(batches) > 1:
                    raise RuntimeError("Duplicate entries were found in batch history")
                if batches and batches[0]["status"] == "needs_review":
                    terminal.add(user["id"])
            if len(terminal) == users:
                break
            sleep(0.5)
    return len(terminal)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--seconds", type=int, default=15, choices=range(5, 121), metavar="5-120")
    cli.add_argument("--users", type=int, nargs="+", default=[1, 5, 10, 25, 50], choices=range(1, 51), metavar="1-50")
    args = cli.parse_args()
    if len(args.users) > 6:
        cli.error("Choose up to six concurrency stages")
    results = []
    with running_stage(max(args.users)) as (folder, stage, backend):
        for index, users in enumerate(args.users):
            summary = run_stage(folder, stage, backend, index, users, args.seconds)
            summary["finished_batches"] = verify_batches(stage, users, index)
            results.append(summary)
            print(json.dumps(summary), flush=True)
    return int(any(row["errors"] or row["finished_batches"] != row["users"] for row in results))


if __name__ == "__main__":
    raise SystemExit(main())
