#!/usr/bin/env python3
"""Copy a completed matrix's public measurement files, excluding TLS keys."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import shutil


def gzip_copy(source, dest):
    with source.open("rb") as src, dest.open("wb") as out:
        with gzip.GzipFile(filename="", fileobj=out, mode="wb", mtime=0) as compressed:
            shutil.copyfileobj(src, compressed)


def is_worker_layout(run):
    """ice_worker.py runs (PACE, the local smoke test, Docker) keep one folder per role."""
    return (run / "relay").is_dir()


def archive_worker_run(source, dest):
    # Small JSON files stay readable as-is; logs and event streams are compressed.
    # certs/ holds the run's private TLS key and is never copied.
    for file in sorted(source.iterdir()):
        if file.is_file() and file.suffix in (".json", ".txt"):
            shutil.copy2(file, dest)
        elif file.is_file() and file.suffix == ".log":
            gzip_copy(file, dest / (file.name + ".gz"))
    for role in ("relay", "publisher", "subscribers-0", "subscribers-1"):
        if not (source / role).is_dir():
            continue  # a role killed before it created its folder
        (dest / role).mkdir()
        for file in sorted((source / role).iterdir()):
            if file.name == "metadata.json":
                shutil.copy2(file, dest / role)
            elif file.suffix in (".jsonl", ".log"):
                gzip_copy(file, dest / role / (file.name + ".gz"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matrix", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--include-failed", action="store_true",
                        help="archive finished failures with original status and diagnostics")
    args = parser.parse_args()
    schedule = json.loads((args.matrix / "schedule.json").read_text())
    # Original matrices store directory records. Isolation matrices store
    # (repetition, policy) pairs and use a fixed directory naming convention.
    runs = [entry["directory"] if isinstance(entry, dict) else f"{entry[1]}-r{entry[0]}"
            for entry in schedule["runs"]]
    if not runs or len(set(runs)) != len(runs):
        raise ValueError("empty or duplicate scheduled runs")
    # Validate every run before creating an archive that could look complete.
    for run in runs:
        if is_worker_layout(args.matrix / run):
            failed = list((args.matrix / run).glob("*.failed.json"))
            if (failed or not (args.matrix / run / "stop.json").exists()) and not args.include_failed:
                raise ValueError(f"unfinished/failed run: {run}")
            continue
        manifest = json.loads((args.matrix / run / "manifest.json").read_text())
        if manifest["status"] != "complete" and not (args.include_failed and manifest["status"] == "failed"):
            raise ValueError(f"unfinished/failed run: {run}")
    args.out.mkdir(parents=True, exist_ok=False)
    shutil.copy2(args.matrix / "schedule.json", args.out)
    if (args.matrix / "summary.json").is_file():
        shutil.copy2(args.matrix / "summary.json", args.out)
    for run in runs:
        source = args.matrix / run
        dest = args.out / run
        dest.mkdir()
        if is_worker_layout(source):
            archive_worker_run(source, dest)
            continue
        shutil.copy2(source / "manifest.json", dest)
        for name in ("publisher.jsonl", "subscribers.jsonl", "process.jsonl", "metrics.jsonl",
                     "relay.stderr", "publisher.stderr", "subscribers.stderr"):
            with (source / name).open("rb") as src, (dest / (name + ".gz")).open("wb") as out:
                with gzip.GzipFile(filename="", fileobj=out, mode="wb", mtime=0) as compressed:
                    shutil.copyfileobj(src, compressed)
    lines = []
    for file in sorted(args.out.rglob("*")):
        if file.is_file():
            lines.append(f"{hashlib.sha256(file.read_bytes()).hexdigest()}  {file.relative_to(args.out)}")
    (args.out / "SHA256SUMS").write_text("\n".join(lines) + "\n")
    print(args.out)


if __name__ == "__main__":
    main()
