#!/usr/bin/env python3
"""Validate the paired full/recent20 records and recalculate comparison.csv."""

import argparse
import csv
import json
from pathlib import Path
import tempfile

from bench import CONFIGS, REVISION, TAG
from summarize import CONDITIONS, read_rows, summarize


DEPTHS = ("full", "recent20")


def load_json(directory, name):
    return json.loads((directory / name).read_text(encoding="utf-8"))


def validate_design(directories):
    common_fields = ("tag", "commit", "rounds", "round_orders", "paths", "workers", "git", "host",
                     "timer", "path_order_seed_plus_round", "warmup_batches_per_condition",
                     "paired_round_orders", "paired_warmup_order", "batch_arrival",
                     "service_ms", "response_ms", "cpu_ms", "slot_definition")
    runs = [load_json(directory, "run.json") for directory in directories]
    for depth, run, cap in zip(DEPTHS, runs, (None, 20)):
        if (run["query_depth"], run["max_count"]) != (depth, cap):
            raise ValueError(f"Query semantics disagree with {depth}")
        if (run["tag"], run["commit"]) != (TAG, REVISION):
            raise ValueError(f"Unexpected tagged revision in {depth}")
    for key in common_fields:
        if runs[0][key] != runs[1][key]:
            raise ValueError(f"Paired run settings differ for {key}")
    run = runs[0]
    rounds, orders = run["rounds"], run["paired_round_orders"]
    cells = {f"{depth}/{name}" for depth in DEPTHS for name in CONDITIONS}
    if not rounds or rounds % len(cells) or len(orders) != rounds:
        raise ValueError("Expected complete eight-round blocks with recorded measurement slots")
    for order in [run["paired_warmup_order"], *orders]:
        if len(order) != len(cells) or set(order) != cells:
            raise ValueError("Depth and configuration combinations missing or repeated")
        for first, second in zip(order[::2], order[1::2]):
            if first.split("/")[1] != second.split("/")[1]:
                raise ValueError("Paired depths must be adjacent for the same configuration")
    for block in range(0, rounds, len(cells)):
        for column in zip(*orders[block:block + len(cells)]):
            if set(column) != cells:
                raise ValueError("Physical measurement slots are unbalanced")

    sequences = {}
    for depth, directory in zip(DEPTHS, directories):
        batches = read_rows(directory / "batches.csv")
        expected = {}
        for number, order in enumerate(orders, 1):
            names = [cell.split("/")[1] for cell in order if cell.startswith(depth + "/")]
            for slot, name in enumerate(names, 1):
                workers, bloom = CONFIGS[name]
                expected[number, name] = (slot, workers, int(bloom))
        actual = {
            (int(r["round"]), r["condition"]): (int(r["slot"]), int(r["workers"]), int(r["bloom"]))
            for r in batches
        }
        if actual != expected or len(batches) != len(expected):
            raise ValueError(f"Batch slots or configuration differ from the paired design in {depth}")
        for row in read_rows(directory / "requests.csv"):
            key = (int(row["round"]), int(row["sequence"]))
            if not 1 <= key[1] <= run["paths"]:
                raise ValueError(f"Sequence outside request batch at {key} in {depth}")
            if sequences.setdefault(key, row["path"]) != row["path"]:
                raise ValueError(f"Different path order at round/sequence {key} in {depth}")


def validate_prefixes(directories):
    full, recent = [load_json(directory, "verification.json") for directory in directories]
    full_paths, recent_paths = full["paths"], recent["paths"]
    if full_paths.keys() != recent_paths.keys():
        raise ValueError("Different full and recent20 path sets")
    prefix = full["prefix_check"]
    if prefix != recent["prefix_check"]:
        raise ValueError("Paired runs record different prefix checks")
    if (prefix["limit"], prefix["checked_paths"], prefix["mismatches"]) != (20, len(full_paths), 0):
        raise ValueError("Cross-depth prefix verification is missing or inconsistent")
    if prefix["sha256"].keys() != full_paths.keys():
        raise ValueError("Missing or unexpected paths in reference prefix hashes")
    for path, complete in full_paths.items():
        limited = recent_paths[path]
        if limited["commits"] != min(20, complete["commits"]):
            raise ValueError(f"Recent20 count differs for {path}")
        if limited["sha256"] != prefix["sha256"][path]:
            raise ValueError(f"Recent20 ordered prefix hash differs for {path}")
        if complete["commits"] <= 20 and complete["sha256"] != limited["sha256"]:
            raise ValueError(f"Full short history should equal recent20 for {path}")


def compare(directory):
    directories = [directory / depth for depth in DEPTHS]
    validate_design(directories)
    validate_prefixes(directories)
    full, recent = [summarize(path) for path in directories]
    rows = []
    for left, right in zip(full, recent):
        rows.append({
            "condition": left["condition"],
            "full_qps_median": left["qps_median"],
            "recent20_qps_median": right["qps_median"],
            "recent20_over_full_qps": right["qps_median"] / left["qps_median"],
            "full_response_p95_ms": left["response_p95_ms"],
            "recent20_response_p95_ms": right["response_p95_ms"],
            "recent20_over_full_response_p95": right["response_p95_ms"] / left["response_p95_ms"],
            "full_throughput_vs_serial": left["throughput_vs_serial"],
            "recent20_throughput_vs_serial": right["throughput_vs_serial"],
        })
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Directory containing full/ and recent20/")
    directory = parser.parse_args().directory
    rows = compare(directory)
    with tempfile.TemporaryDirectory(dir=directory) as temp:
        output = Path(temp) / "comparison.csv"
        with output.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
            writer.writeheader()
            for row in rows:
                writer.writerow({k: f"{v:.6f}" if isinstance(v, float) else v for k, v in row.items()})
        output.replace(directory / output.name)
    print(f"Validated paired depths and wrote {directory / 'comparison.csv'}")


if __name__ == "__main__":
    main()
