#!/usr/bin/env python3
"""Recalculate the report's metrics from individual requests and batches."""
import argparse
import csv
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

CONDITIONS = ("serial", "bloom", "parallel", "combined")


def read_rows(path):
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def nearest_rank(values, quantile):
    return sorted(values)[math.ceil(len(values) * quantile) - 1]


def summarize(directory):
    requests = read_rows(directory / "requests.csv")
    batches = read_rows(directory / "batches.csv")
    verification = json.loads((directory / "verification.json").read_text(encoding="utf-8"))
    run = json.loads((directory / "run.json").read_text(encoding="utf-8"))
    expected_paths = verification["paths"]
    if verification["mismatches"] or len(requests) != verification["measured_request_outputs_compared"]:
        raise ValueError("Request count or correctness check disagrees with recorded verification")
    by_batch = defaultdict(list)
    for row in requests:
        reference = expected_paths[row["path"]]
        if row["sha256"] != reference["sha256"] or int(row["commits"]) != reference["commits"]:
            raise ValueError(f"Request disagrees with reference history for {row['path']}")
        by_batch[row["round"], row["condition"]].append(row)

    groups = defaultdict(list)
    keys = set()
    for batch in batches:
        condition = batch["condition"]
        key = (batch["round"], condition)
        if key in keys or condition not in CONDITIONS:
            raise ValueError(f"Unexpected batch {key}")
        keys.add(key)
        sample = by_batch[key]
        paths = [request["path"] for request in sample]
        if not paths or len(set(paths)) != len(paths):
            raise ValueError(f"Missing or repeated paths in {key}")
        if set(paths) != set(expected_paths):
            raise ValueError(f"Inconsistent path set in {key}")
        wall = float(batch["elapsed_ms"])
        qps = 1000 * len(paths) / wall
        if not math.isclose(qps, float(batch["qps"]), rel_tol=0.001):
            raise ValueError(f"Throughput and elapsed time disagree in {key}")
        cpu_ms = float(batch["user_cpu_ms"]) + float(batch["sys_cpu_ms"])
        service = [float(row["service_ms"]) for row in sample]
        response = [float(row["response_ms"]) for row in sample]
        if any(r + 0.001 < s for s, r in zip(service, response)):
            raise ValueError(f"Service time exceeds response time in {key}")
        groups[condition].append((qps, wall, cpu_ms, service, response))
    if set(by_batch) != keys:
        raise ValueError("Request rows without a matching batch")
    rounds = Counter(r for r, _ in keys)
    if len(rounds) != run["rounds"] or len(expected_paths) != run["paths"]:
        raise ValueError("Round count or path count differs from recorded run configuration")
    if not keys or any(n != len(CONDITIONS) for n in rounds.values()):
        raise ValueError("Every round must contain all four conditions")

    result = []
    for condition in CONDITIONS:
        group = groups[condition]
        qps = [v[0] for v in group]
        response = [t for v in group for t in v[4]]
        service = [t for v in group for t in v[3]]
        result.append(dict(
            condition=condition, rounds=len(group), requests=len(response),
            qps_median=median(qps), qps_min=min(qps), qps_max=max(qps),
            batch_ms_median=median(v[1] for v in group),
            response_p50_ms=nearest_rank(response, .5),
            response_p95_ms=nearest_rank(response, .95),
            service_p50_ms=nearest_rank(service, .5),
            service_p95_ms=nearest_rank(service, .95),
            child_cpu_ms_per_request=sum(v[2] for v in group) / len(response),
            child_cpu_cores=sum(v[2] for v in group) / sum(v[1] for v in group),
        ))
    baseline_qps = result[0]["qps_median"]
    for row in result:
        row["throughput_vs_serial"] = row["qps_median"] / baseline_qps
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Directory containing raw CSVs")
    directory = parser.parse_args().directory
    summary = summarize(directory)
    with (directory / "summary.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(summary[0]), lineterminator="\n")
        writer.writeheader()
        for row in summary:
            writer.writerow({k: f"{v:.6f}" if isinstance(v, float) else v
                             for k, v in row.items()})
            print(f"{row['condition']:>8}  {row['qps_median']:7.2f} queries/s"
                  f"   response P95 {row['response_p95_ms']:.1f} ms"
                  f"   {row['throughput_vs_serial']:.2f}x")


if __name__ == "__main__":
    main()
