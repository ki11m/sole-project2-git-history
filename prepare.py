#!/usr/bin/env python3
"""Fetch curl's pinned release history and measure two clean commit-graph builds."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time


URL = "https://github.com/curl/curl.git"
TAG = "curl-8_10_1"
TAG_OID = "3f4e2f161b3cd6fccfac6a73c14a862f130a48f4"
COMMIT = "7eb8c048470ed2cc14dca75be9c1cdae7ac8498b"
REF = "refs/tags/" + TAG
GRAPH = Path("objects/info/commit-graph")
DEFAULT_WORK = Path(__file__).resolve().parent / ".work"


def git(repo, *args, trace=False, check=True):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(LC_ALL="C", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    if trace:
        env["GIT_TRACE2_EVENT"] = "1"
    cmd = ["git", "-c", "gc.auto=0", "-c", "maintenance.auto=false",
           "-c", "fetch.writeCommitGraph=false", "-c", "fetch.unpackLimit=1"]
    if repo:
        cmd.extend(["-C", str(repo)])
    result = subprocess.run([*cmd, *args], env=env, capture_output=True, text=True)
    if check and result.returncode:
        raise RuntimeError(result.stderr.strip() or "Git command failed")
    return result


def init_bare(repo):
    git(None, "init", "--bare", "--quiet", "--template=", "--initial-branch=main", str(repo))


def fetch_history(repo):
    if not repo.exists():
        init_bare(repo)
    if git(repo, "rev-parse", "--is-bare-repository").stdout.strip() != "true":
        raise ValueError("Expected a bare repository named curl.git")
    existing = git(repo, "show-ref", "--verify", "--quiet", REF, check=False)
    if existing.returncode == 1:
        print("Fetching full ancestry from " + URL, flush=True)
        git(repo, "fetch", "--no-auto-maintenance", "--no-tags", URL, f"{REF}:{REF}")
    elif existing.returncode:
        raise RuntimeError("Could not inspect existing tag")
    if git(repo, "rev-parse", REF).stdout.strip() != TAG_OID:
        raise ValueError("Release tag does not match the pinned tag object")
    if git(repo, "rev-parse", REF + "^{commit}").stdout.strip() != COMMIT:
        raise ValueError("Release does not resolve to the pinned commit")
    if git(repo, "rev-parse", "--is-shallow-repository").stdout.strip() != "false":
        raise ValueError("A shallow repository cannot supply the full history")
    git(repo, "fsck", "--connectivity-only", "--no-dangling", REF)


def measure_build(repo, bloom):
    flag = "--changed-paths" if bloom else "--no-changed-paths"
    start = time.perf_counter()
    git(repo, "commit-graph", "write", "--reachable", "--no-progress", flag)
    seconds = time.perf_counter() - start
    graph = (repo / GRAPH).read_bytes()
    if graph[:4] != b"CGPH" or graph[4] != 1:
        raise ValueError("Unrecognized commit-graph format")
    chunks = [graph[pos:pos + 4].decode("ascii") for pos in range(8, 8 + 12 * graph[6], 12)]
    if ("BIDX" in chunks) != bloom or ("BDAT" in chunks) != bloom:
        raise ValueError("Unexpected changed-path Bloom chunks in commit-graph")
    git(repo, "commit-graph", "verify", "--no-progress")
    return {"bytes": len(graph), "build_seconds": round(seconds, 6), "chunks": chunks,
            "sha256": hashlib.sha256(graph).hexdigest()}


def verify_switch(repo):
    path = "lib/mqtt.c"
    stats = {}
    histories = []
    for setting in ["false", "true"]:
        result = git(repo, "-c", "core.commitGraph=true", "-c",
                     "commitGraph.readChangedPaths=" + setting, "log", "--format=%H",
                     COMMIT, "--", path, trace=True)
        histories.append(result.stdout)
        stats[setting] = None
        for line in result.stderr.splitlines():
            if not line.startswith("{"):
                continue
            event = json.loads(line)
            if event.get("category") == "bloom" and event.get("key") == "statistics":
                stats[setting] = event["value"]
    if histories[0] != histories[1] or not histories[0]:
        raise ValueError("Switch changed the nonempty commit history")
    if (stats["false"] or {}).get("definitely_not", 0) or not (stats["true"] or {}).get("definitely_not", 0):
        raise ValueError("Git Trace2 did not confirm commitGraph.readChangedPaths on/off")
    return {"path": path, "matches": len(histories[0].splitlines()), "trace2_bloom": stats}


def prepare(work):
    repo = work / "curl.git"
    fetch_history(repo)
    commit_count = int(git(repo, "rev-list", "--count", COMMIT).stdout)
    print(f"Verified {commit_count:,} reachable commits. Building both indexes.", flush=True)
    with tempfile.TemporaryDirectory(dir=work) as temp:
        stage = Path(temp) / "index.git"
        init_bare(stage)
        # Share only immutable pack files. A previous graph can never seed either build.
        for src in (repo / "objects/pack").iterdir():
            if src.suffix in {".pack", ".idx", ".rev", ".bitmap"}:
                dst = stage / "objects/pack" / src.name
                try:
                    os.link(src, dst)
                except OSError:
                    shutil.copyfile(src, dst)
        git(stage, "update-ref", REF, TAG_OID)
        plain = measure_build(stage, bloom=False)
        (stage / GRAPH).unlink()
        bloom = measure_build(stage, bloom=True)
        switch = verify_switch(stage)
        metadata = {
            "source": URL, "tag": TAG, "tag_object": TAG_OID, "commit": COMMIT,
            "commit_count": commit_count, "shallow": False,
            "git": git(None, "--version").stdout.strip(),
            "plain_graph": plain, "bloom_graph": bloom, "switch_check": switch,
        }
        metadata_tmp = Path(temp) / "preparation.json"
        metadata_tmp.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
        os.replace(stage / GRAPH, repo / GRAPH)
        os.replace(metadata_tmp, work / "preparation.json")
    print("Verified Git Trace2 on/off behavior. Wrote curl.git and preparation.json.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, default=DEFAULT_WORK, help="data and build directory")
    work = parser.parse_args().work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    with (work / ".prepare.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prepare(work)


if __name__ == "__main__":
    main()
