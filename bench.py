"""Measure a burst of file-history requests against a prepared curl repository."""

import argparse
import csv
import hashlib
import json
import os
import platform
import random
import re
import resource
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REVISION = "7eb8c048470ed2cc14dca75be9c1cdae7ac8498b"
TAG = "curl-8_10_1"
CONFIGS = {
    "serial": (1, False),
    "bloom": (1, True),
    "parallel": (4, False),
    "combined": (4, True),
}
# Williams design: each condition occupies every slot and follows every other
# condition once in four rounds. Repeat twice for the default eight rounds.
ORDERS = (
    ("serial", "bloom", "combined", "parallel"),
    ("bloom", "parallel", "serial", "combined"),
    ("parallel", "combined", "bloom", "serial"),
    ("combined", "serial", "parallel", "bloom"),
)
SEED = 20241214
DEPTH_LIMITS = {"full": None, "recent20": 20}


def batch_order(index, compare_depths):
    # Keep both depths adjacent. The second four rounds reverse each depth pair,
    # placing each of the eight combinations in every absolute position once.
    schedule = []
    for slot, name in enumerate(ORDERS[index % len(ORDERS)], 1):
        depths = ["full"]
        if compare_depths:
            depths.append("recent20")
            if (index + slot - 1 + index // 4) % 2:
                depths.reverse()
        for depth in depths:
            schedule.append((depth, name, slot))
    return schedule


def git_env():
    # Do not inherit the caller's Git config, trace, repository or pathspec flags.
    return {
        "PATH": os.environ["PATH"],
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_NO_REPLACE_OBJECTS": "1",
    }


def history_cmd(repo, path, bloom, graph=True, limit=None):
    return [
        "git", "-C", str(repo), "--no-pager", "--literal-pathspecs",
        "-c", f"core.commitGraph={str(graph).lower()}",
        "-c", f"commitGraph.readChangedPaths={str(bloom).lower()}",
        "log", "--format=%H", "--no-color", "--no-notes", "--no-show-signature",
        *(["-n", str(limit)] if limit is not None else []), REVISION, "--", path,
    ]


def run(cmd, env):
    result = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace"))
    return result


def reference_outputs(repo, paths, env, limit):
    included = run(["git", "-C", str(repo), "ls-tree", "-rz", "--name-only",
                    REVISION, "--", *paths], env).stdout.decode().split("\0")
    missing = set(paths) - set(included)
    if missing:
        raise ValueError(f"Paths missing at {TAG}: {sorted(missing)}")
    expected = {}
    for path in paths:
        data = run(history_cmd(repo, path, bloom=False, graph=False, limit=limit), env).stdout
        if not re.fullmatch(rb"(?:[0-9a-f]{40}\n)+", data):
            raise ValueError(f"Invalid or empty history for {path}")
        expected[path] = data
    return expected


def trace_filters(repo, expected, env, limit):
    records = []
    trace_env = dict(env, GIT_TRACE2_EVENT="1")
    for bloom in (False, True):
        for path, reference in expected.items():
            proc = run(history_cmd(repo, path, bloom, limit=limit), trace_env)
            if proc.stdout != reference:
                raise ValueError(f"Trace run returned different history for {path}")
            stats = None
            for line in proc.stderr.splitlines():
                if not line.startswith(b"{"):
                    continue
                event = json.loads(line)
                if event.get("category") == "bloom" and event.get("key") == "statistics":
                    stats = event["value"]
            used = stats is not None and stats["definitely_not"] > 0
            if used != bloom or (not bloom and stats and stats["maybe"]):
                raise ValueError(f"Bloom switch ineffective for {path}: {stats}")
            records.append({"bloom": bloom, "path": path, "statistics": stats})
    return records


def timed_history(repo, path, bloom, env, limit):
    start = time.perf_counter_ns()
    data = run(history_cmd(repo, path, bloom, limit=limit), env).stdout
    finish = time.perf_counter_ns()
    return start, finish, data


def batch(repo, path_order, name, env, expected, round_no, slot, limit):
    workers, bloom = CONFIGS[name]
    cpu_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    arrived = time.perf_counter_ns()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(timed_history, repo, path, bloom, env, limit) for path in path_order]
        outputs = [f.result() for f in futures]
    elapsed = time.perf_counter_ns() - arrived
    cpu_after = resource.getrusage(resource.RUSAGE_CHILDREN)
    batch_row = {
        "round": round_no, "slot": slot, "condition": name, "workers": workers,
        "bloom": int(bloom), "elapsed_ms": elapsed / 1e6,
        "qps": len(path_order) * 1e9 / elapsed,
        "user_cpu_ms": (cpu_after.ru_utime - cpu_before.ru_utime) * 1000,
        "sys_cpu_ms": (cpu_after.ru_stime - cpu_before.ru_stime) * 1000,
    }
    requests = []
    for seq, (path, result) in enumerate(zip(path_order, outputs), 1):
        start, finish, data = result
        if data != expected[path]:
            raise ValueError(f"Different ordered history: round {round_no}, {name}, {path}")
        requests.append({
            "round": round_no, "condition": name, "sequence": seq, "path": path,
            "service_ms": (finish - start) / 1e6, "response_ms": (finish - arrived) / 1e6,
            "commits": data.count(b"\n"), "sha256": hashlib.sha256(data).hexdigest(),
        })
    return batch_row, requests


def machine_info():
    info = {
        "os": platform.system(), "kernel_release": platform.release(),
        "machine": platform.machine(), "logical_cpus": os.cpu_count(),
        "python": platform.python_version(),
    }
    if info["os"] == "Darwin":
        info["os_version"] = platform.mac_ver()[0]
        keys = {"cpu_model": "machdep.cpu.brand_string", "physical_cpus": "hw.physicalcpu",
                "memory_bytes": "hw.memsize", "perf_level_count": "hw.nperflevels"}
        for name, key in keys.items():
            result = subprocess.run(["sysctl", "-n", key], capture_output=True, text=True)
            if result.returncode == 0:
                value = result.stdout.strip()
                info[name] = int(value) if value.isdigit() else value
    elif info["os"] == "Linux":
        cpuinfo = Path("/proc/cpuinfo").read_text()
        model = re.search(r"^model name\s*:\s*(.+)$", cpuinfo, re.M)
        if model:
            info["cpu_model"] = model.group(1)
        info["memory_bytes"] = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    return info


def write_csv(path, records):
    with path.open("w", newline="", encoding="utf-8") as fp:
        writer = csv.DictWriter(fp, fieldnames=records[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def check_prefixes(full, recent):
    # Check the native limited-query oracle itself before trusting it in any mode.
    limit = DEPTH_LIMITS["recent20"]
    digests = {}
    for path, entire_output in full.items():
        prefix = b"".join(entire_output.splitlines(keepends=True)[:limit])
        if recent[path] != prefix:
            raise ValueError(f"Graph-free limited history differs from full prefix: {path}")
        digests[path] = hashlib.sha256(prefix).hexdigest()
    return {"limit": limit, "checked_paths": len(full), "mismatches": 0, "sha256": digests}


def write_measurement(directory, run_info, batches, requests, traces, expected, prefix_check):
    reference = "git log, core.commitGraph=false; full untruncated ordered stdout"
    if run_info.get("query_depth") == "recent20":
        reference = "git log -n 20, core.commitGraph=false; complete ordered stdout"
    verification = {
        "reference": reference,
        "measured_request_outputs_compared": len(requests),
        "warmup_request_outputs_compared": len(expected) * len(CONFIGS),
        "diagnostic_request_outputs_compared": len(traces),
        "mismatches": 0,
        "paths": {p: {"commits": data.count(b"\n"), "sha256": hashlib.sha256(data).hexdigest()}
                  for p, data in expected.items()},
    }
    if prefix_check is not None:
        verification["prefix_check"] = prefix_check
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        staging = Path(tmp)
        write_csv(staging / "batches.csv", batches)
        write_csv(staging / "requests.csv", requests)
        write_json(staging / "trace.json", traces)
        write_json(staging / "verification.json", verification)
        write_json(staging / "run.json", run_info)
        for file in sorted(staging.iterdir()):
            file.replace(directory / file.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, default=ROOT / ".work")
    parser.add_argument("--out", type=Path, default=ROOT / ".work/measurement")
    parser.add_argument("--rounds", type=int, default=8, help="positive multiple of 4")
    parser.add_argument("--compare-depths", action="store_true",
                        help="pair full and recent-20 queries (multiple of 8 rounds)")
    args = parser.parse_args()
    block = 8 if args.compare_depths else 4
    if args.rounds < block or args.rounds % block:
        parser.error(f"--rounds must be a positive multiple of {block}")

    repo = (args.work / "curl.git").resolve()
    paths = (ROOT / "paths.txt").read_text().splitlines()
    if not paths or len(set(paths)) != len(paths):
        raise ValueError("paths.txt must contain distinct file paths")
    env = git_env()
    def git_value(*args):
        return run(["git", "-C", str(repo), *args], env).stdout.decode().strip()
    if git_value("rev-parse", f"refs/tags/{TAG}^{{commit}}") != REVISION:
        raise ValueError(f"Unexpected revision for {TAG}; run prepare.py")
    if git_value("rev-parse", "--is-shallow-repository") != "false":
        raise ValueError("Full history required; run prepare.py")
    if not (repo / "objects/info/commit-graph").is_file():
        raise ValueError("Single-file commit graph missing; run prepare.py")

    print("Validating reference queries and collecting Trace2 diagnostics...", flush=True)
    depths = list(DEPTH_LIMITS) if args.compare_depths else ["full"]
    expected = {d: reference_outputs(repo, paths, env, DEPTH_LIMITS[d]) for d in depths}
    prefix_check = None
    if args.compare_depths:
        prefix_check = check_prefixes(expected["full"], expected["recent20"])
    traces = {d: trace_filters(repo, expected[d], env, DEPTH_LIMITS[d]) for d in depths}

    warmup = batch_order(0, args.compare_depths)
    for depth, name, slot in warmup:
        batch(repo, paths, name, env, expected[depth], 0, slot, DEPTH_LIMITS[depth])

    batches = {depth: [] for depth in depths}
    requests = {depth: [] for depth in depths}
    schedules = [batch_order(index, args.compare_depths) for index in range(args.rounds)]
    for round_no, schedule in enumerate(schedules, 1):
        order = paths.copy()
        random.Random(SEED + round_no).shuffle(order)
        for depth, name, slot in schedule:
            row, request_rows = batch(repo, order, name, env, expected[depth], round_no,
                                      slot, DEPTH_LIMITS[depth])
            batches[depth].append(row)
            requests[depth].extend(request_rows)
            label = f"{depth}/{name}" if args.compare_depths else name
            print(f"Round {round_no}/{args.rounds} {label}: {row['qps']:.2f} queries/s",
                  flush=True)
    run_info = {
        "tag": TAG, "commit": REVISION, "rounds": args.rounds, "paths": len(paths),
        "workers": [1, 4], "round_orders": ORDERS, "warmup_batches_per_condition": 1,
        "path_order_seed_plus_round": SEED, "git": git_value("--version"),
        "host": machine_info(), "timer": "time.perf_counter_ns",
        "batch_arrival": "all paths ready before executor creation",
        "service_ms": "worker start to Git completion and captured stdout",
        "response_ms": "batch arrival to individual Git completion and captured stdout",
        "cpu_ms": "completed child Git processes, excludes Python driver",
    }
    for depth in depths:
        details = run_info.copy()
        directory = args.out
        if args.compare_depths:
            directory = args.out / depth
            details.update(
                query_depth=depth, max_count=DEPTH_LIMITS[depth],
                slot_definition="1-based position of the condition within this query depth",
                paired_warmup_order=[f"{d}/{name}" for d, name, _ in warmup],
                paired_round_orders=[[f"{d}/{name}" for d, name, _ in schedule]
                                     for schedule in schedules],
            )
        write_measurement(directory, details, batches[depth], requests[depth], traces[depth],
                          expected[depth], prefix_check)


if __name__ == "__main__":
    main()
