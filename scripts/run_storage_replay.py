#!/usr/bin/env python3
"""Run the finite subgroup-store workload in fresh processes and retain each result."""
import argparse
import csv
import hashlib
import itertools
import json
import os
import platform
import random
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "patches/0004-measured-session-isolation.patch"


def run_case(binary, case):
    # wait4 attributes peak RSS to exactly one worker, including its runtime.
    with tempfile.TemporaryFile() as output, subprocess.Popen(
        [str(binary), *case], stdout=output
    ) as process:
        _, status, usage = os.wait4(process.pid, 0)
        process.returncode = os.waitstatus_to_exitcode(status)
        if process.returncode:
            raise RuntimeError(f"storage replay {case} exited {process.returncode}")
        output.seek(0)
        result = json.load(output)
    result["process_peak_rss_bytes"] = int(usage.ru_maxrss) * (1 if sys.platform == "darwin" else 1024)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixed-pool", action="store_true", help="use preallocated, finite payload backing and include a backing-only control")
    parser.add_argument("--source", type=Path, required=True, help="built variant's patched source checkout")
    parser.add_argument("--target-dir", type=Path, help="optional shared Cargo build cache")
    parser.add_argument("--out", type=Path, required=True, help="new results directory")
    args = parser.parse_args()
    if sys.platform not in ("darwin", "linux"):
        parser.error("RSS units are specified for Linux and macOS")
    source = args.source.resolve()
    patch = PATCH.read_bytes()
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=source, text=True).strip()
    if base != "3b2b584b47e4a18f3a6bf48dc9a665c736743443" or subprocess.check_output(
        ["git", "diff", "--binary", "HEAD"], cwd=source
    ) != patch:
        parser.error("source must match the pinned base and cumulative 0004 patch")
    target = args.target_dir.resolve() if args.target_dir else source / "target"
    command = ["cargo", "+1.90.0", "build", "--release", "--locked", "-p", "moq-transport", "--example", "storage_replay", "--target-dir", str(target)]
    subprocess.run(command, cwd=source, check=True)
    binary = target / "release/examples/storage_replay"
    args.out.mkdir(parents=True, exist_ok=False)
    metadata = {"base":base, "patch_sha256":hashlib.sha256(patch).hexdigest(),
                "binary_sha256":hashlib.sha256(binary.read_bytes()).hexdigest(),
                "platform":platform.platform(), "machine":platform.machine(), "logical_cpus":os.cpu_count(),
                "release_debug_override":os.environ.get("CARGO_PROFILE_RELEASE_DEBUG"),
                "rustc":subprocess.check_output(["rustc", "+1.90.0", "--version"], text=True).strip(),
                "repetitions":3, "shuffle_seed":4251, "fixed_pool":args.fixed_pool}
    (args.out / "environment.json").write_text(json.dumps(metadata, indent=2) + "\n")
    modes = ("backing", "group", "object") if args.fixed_pool else ("group", "object")
    cases = list(itertools.product(modes, ("64", "128"), ("shared", "distinct"), ("unlimited", "bounded")))
    rng = random.Random(metadata["shuffle_seed"])
    with (args.out / "trials.jsonl").open("x") as raw, (args.out / "trials.csv").open("x", newline="") as table:
        writer = None
        for rep in range(1, metadata["repetitions"] + 1):
            rng.shuffle(cases)
            for case in cases:
                arguments = (*case, "fixed-pool") if args.fixed_pool else case
                result = run_case(binary, arguments)
                result["repeat"] = rep
                raw.write(json.dumps(result, separators=(",", ":")) + "\n")
                raw.flush()
                row = {k:v for k,v in result.items() if k != "timeline"}
                if writer is None:
                    writer = csv.DictWriter(table, fieldnames=row)
                    writer.writeheader()
                writer.writerow(row)


if __name__ == "__main__":
    main()
