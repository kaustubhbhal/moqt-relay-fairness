#!/usr/bin/env python3
"""Run one staggered-stall memory trial in a Linux container, with only the relay under a memory limit.

The four PACE worker roles run in one container. The relay worker and the relay it
starts share a cgroup whose memory.max is the relay's allowance, as the relay has its
own node on PACE; the publisher and viewer generators share an unlimited sibling.
Needs cgroup v2 and `docker run --privileged --cgroupns=private`. A relay killed at
its limit is an outcome: the trial is recorded, not retried.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
CGROUP = Path("/sys/fs/cgroup")
BUILD = Path("/opt/moqt")  # image build location (docker/Dockerfile)
UNITS = {"K": 2**10, "M": 2**20, "G": 2**30}


def parse_limit(text):
    """'2G' -> bytes; 'max' leaves the relay unlimited for calibration."""
    if text == "max":
        return "max"
    unit = UNITS.get(text[-1:].upper())
    value = float(text[:-1]) if unit else float(text)
    if not value > 0:
        raise ValueError("memory limit must be positive")
    return int(value * (unit or 1))


def workload(stalled, healthy, tracks, stagger, resume):
    """Identical to scripts/submit_memory_pair.sh so container and PACE runs compare."""
    stall_for = stagger * (stalled - 1) + 15
    return {
        "MOQT_CLIENTS": stalled + healthy, "MOQT_TRACKS": tracks, "MOQT_EXTRA_TRACK_CLIENTS": stalled,
        "MOQT_STALL_CLIENTS": stalled, "MOQT_STALL_STAGGER": stagger, "MOQT_STALL_AFTER": 3,
        "MOQT_STALL_FOR": stall_for, "MOQT_DURATION": 3 + stall_for + resume,
        "MOQT_BITRATE": 4_000_000, "MOQT_FPS": 30, "MOQT_GROUP_FRAMES": 30, "MOQT_FRAME_SUBGROUPS": 1,
        "MOQT_DELIVERY_TIMEOUT_MS": 150, "MOQT_ALLOW_POLICY_TERMINATION": 1,
        "MOQT_RECEIVE_WINDOW": 262144, "MOQT_STREAM_RECEIVE_WINDOW": 65536, "MOQT_MAX_UNI_STREAMS": 64,
    }


OURS_POLICY = {
    # Offered media peaks near 16 Mbit/s healthy plus a few 64 Mbit/s bundles;
    # the DRR rate stays far above it so bandwidth never binds.
    "MOQT_SCHEDULER": "drr", "MOQT_APPLICATION_MBPS": 2048,
    "MOQT_SESSION_BUFFER_BYTES": 16777216, "MOQT_GLOBAL_BUFFER_BYTES": 16777216,
    "MOQT_GLOBAL_RESERVATION": "object", "MOQT_MAX_GROUP_BYTES": 32768,
    "MOQT_MAX_SUBGROUP_AGE_MS": 145,
}


def setup_cgroups(limit):
    if not (CGROUP / "cgroup.controllers").exists():
        raise SystemExit("needs cgroup v2: docker run --privileged --cgroupns=private ...")
    # cgroup v2 forbids processes in a cgroup that hands controllers to children,
    # so first move everything out of this namespace's root.
    launcher = CGROUP / "launcher"
    launcher.mkdir(exist_ok=True)
    for pid in (CGROUP / "cgroup.procs").read_text().split():
        try:
            (launcher / "cgroup.procs").write_text(pid)
        except OSError:
            pass  # exited, or a kernel thread
    (CGROUP / "cgroup.subtree_control").write_text("+memory")
    relay, load = CGROUP / "relay", CGROUP / "load"
    for group in (relay, load):
        group.mkdir(exist_ok=True)
    (relay / "memory.max").write_text(str(limit))
    # Otherwise the relay pages out to the VM's swap instead of reaching its limit.
    (relay / "memory.swap.max").write_text("0")
    return relay, load


def join(group):
    def move():
        (group / "cgroup.procs").write_text(str(os.getpid()))
    return move


def read_events(group):
    try:
        return {k: int(v) for k, v in (line.split() for line in (group / "memory.events").read_text().splitlines())}
    except OSError:
        return {}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--relay", choices=["stock", "ours"], required=True)
    p.add_argument("--relay-memory", default="2G", help="relay cgroup memory.max, e.g. 2G, or max")
    p.add_argument("--action", choices=["skip", "latest"], default="skip", help="our subgroup timeout action")
    p.add_argument("--stalled", type=int, default=64)
    p.add_argument("--healthy", type=int, default=8)
    p.add_argument("--tracks", type=int, default=16)
    p.add_argument("--stagger", type=float, default=5)
    p.add_argument("--resume", type=float, default=15)
    p.add_argument("--label", required=True)
    p.add_argument("--out", type=Path, default=ROOT / "results/docker")
    args = p.parse_args()
    limit = parse_limit(args.relay_memory)
    ours = json.loads((BUILD / ".local/ours.json").read_text())
    stock_binary = BUILD / ".local/stock/moq-relay-ietf"
    relay_group, load_group = setup_cgroups(limit)

    tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run = (args.out / f"{args.label}-{args.relay}-{tag}").resolve()
    run.mkdir(parents=True)
    # Four labels satisfy the worker's four-role contract; all roles share this container.
    (run / "nodes.txt").write_text("127.0.0.1\nlocal-publisher\nlocal-generator-a\nlocal-generator-b\n")
    subprocess.run([sys.executable, str(ROOT / "scripts/make_cert.py"), "--out", str(run / "certs"),
                    "--host", "127.0.0.1"], check=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("MOQT_")}
    env.update({k: str(v) for k, v in workload(args.stalled, args.healthy, args.tracks,
                                               args.stagger, args.resume).items()})
    env.update(MOQT_RUN_DIR=str(run), MOQT_LOAD_BINARY=ours["client_binary"],
               MOQT_FRAME_FILE=str(ROOT / "fixtures/live-frames.bin"), SLURM_JOB_ID=f"docker-{tag}")
    if args.relay == "stock":
        env["MOQT_RELAY_BINARY"] = str(stock_binary)
    else:
        env.update({k: str(v) for k, v in OURS_POLICY.items()})
        env.update(MOQT_RELAY_BINARY=ours["binary"], MOQT_BUILD_MANIFEST=ours["manifest_path"],
                   MOQT_SUBGROUP_TIMEOUT_ACTION=args.action)
    record = {
        "relay": args.relay, "relay_memory_max": limit, "action": args.action if args.relay == "ours" else None,
        "patch_sha256": ours.get("patch_sha256") if args.relay == "ours" else None,
        "workload": {k: env[k] for k in sorted(env) if k.startswith("MOQT_") and k not in ("MOQT_RUN_DIR",)},
        "host_cpus": os.cpu_count(),
        "host_memory_bytes": os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE"),
        "kernel": os.uname().release,
        "git_commit": subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                                     capture_output=True, text=True).stdout.strip(),
        "git_status": subprocess.run(["git", "-C", str(ROOT), "status", "--short"],
                                     capture_output=True, text=True).stdout,
    }
    (run / "launcher.json").write_text(json.dumps(record, indent=2) + "\n")

    processes, logs = [], []
    for rank in range(4):
        log = (run / f"rank-{rank}.log").open("w")
        logs.append(log)
        processes.append(subprocess.Popen(
            [sys.executable, str(ROOT / "scripts/ice_worker.py")], cwd=ROOT,
            env={**env, "SLURM_PROCID": str(rank)}, stdout=log, stderr=log,
            preexec_fn=join(relay_group if rank == 0 else load_group)))
    deadline = float(env["MOQT_DURATION"]) + args.stagger * (args.stalled - 1) + 400
    codes = []
    for proc in processes:
        try:
            codes.append(proc.wait(timeout=deadline))
        except subprocess.TimeoutExpired:
            proc.kill()
            codes.append(proc.wait())
    for log in logs:
        log.close()
    record.update(worker_exit_codes=codes, relay_cgroup_events=read_events(relay_group),
                  relay_cgroup_peak_bytes=int((relay_group / "memory.peak").read_text())
                  if (relay_group / "memory.peak").exists() else None,
                  load_cgroup_peak_bytes=int((load_group / "memory.peak").read_text())
                  if (load_group / "memory.peak").exists() else None)
    (run / "launcher.json").write_text(json.dumps(record, indent=2) + "\n")
    print(json.dumps({"run": str(run), "worker_exit_codes": codes,
                      "relay_oom_kills": record["relay_cgroup_events"].get("oom_kill"),
                      "relay_cgroup_peak_mib": (record["relay_cgroup_peak_bytes"] or 0) / 2**20}, indent=1))


if __name__ == "__main__":
    main()
