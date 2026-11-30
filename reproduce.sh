#!/bin/sh
# Run a fresh trial and keep the submitted measurements available for comparison.
set -eu
cd "$(dirname "$0")"
python_bin="${PYTHON:-python3}"
work_dir="${WORK_DIR:-.work}"
out_dir="${1:-reruns/$(date +%Y%m%d-%H%M%S)-$$}"
if [ -e "$out_dir" ]; then
    echo "Please choose a new output directory: $out_dir" >&2
    exit 1
fi
"$python_bin" prepare.py --work "$work_dir"
"$python_bin" bench.py --work "$work_dir" --out "$out_dir"
cp "$work_dir/preparation.json" "$out_dir/preparation.json"
"$python_bin" summarize.py "$out_dir"
