#!/bin/sh
# Run a fresh trial and keep the submitted measurements available for comparison.
set -eu
cd "$(dirname "$0")"
python_bin="${PYTHON:-python3}"
work_dir="${WORK_DIR:-.work}"
compare_depths=false
if [ "${1:-}" = "--compare-depths" ]; then
    compare_depths=true
    shift
fi
if [ "$#" -gt 1 ]; then
    echo "Usage: sh reproduce.sh [--compare-depths] [new-output-directory]" >&2
    exit 1
fi
out_dir="${1:-reruns/$(date +%Y%m%d-%H%M%S)-$$}"
if [ -e "$out_dir" ]; then
    echo "Please choose a new output directory: $out_dir" >&2
    exit 1
fi
"$python_bin" prepare.py --work "$work_dir"
if [ "$compare_depths" = true ]; then
    "$python_bin" bench.py --work "$work_dir" --out "$out_dir" --compare-depths
    "$python_bin" summarize.py "$out_dir/full"
    "$python_bin" summarize.py "$out_dir/recent20"
    "$python_bin" compare_depths.py "$out_dir"
else
    "$python_bin" bench.py --work "$work_dir" --out "$out_dir"
    "$python_bin" summarize.py "$out_dir"
fi
cp "$work_dir/preparation.json" "$out_dir/preparation.json"
