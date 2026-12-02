#!/usr/bin/env python3
"""Run one staggered-stall memory trial with each worker role in its own container on its own host.

Roles, in --hosts order: relay, publisher, viewer generator A, viewer generator B.
Every role runs the moqt-memory image (docker/Dockerfile) with the repository at
/work and a shared run directory at /shared; the four workers coordinate through
that directory exactly as on PACE. Only the relay's container gets the memory
limit (docker --memory, with --memory-swap equal so it cannot swap).

  --mode ssh             EC2 or any hosts: `ssh HOST docker ...`, host networking.
                         Run on the relay host; --shared must be an NFS directory
                         mounted at the same path on all four hosts.
  --mode docker-network  Local test: four containers on one user-defined Docker
                         network, so each role has its own network stack.

A relay killed at its limit is an outcome: the run is kept, never retried.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import shlex
import subprocess
import sys

from docker_memory_run import OURS_POLICY, parse_limit, workload

ROOT = Path(__file__).resolve().parents[1]
ROLES = ["relay", "publisher", "subscribers-0", "subscribers-1"]
IMAGE_BUILD = "/opt/moqt"  # where docker/Dockerfile builds the binaries inside the image


def docker_command(args, rank, host, name, env, limit):
    command = ["docker", "run", "-d", "--name", name, "-w", "/work"]
    if args.mode == "ssh":
        command += ["--network", "host", "-v", f"{args.remote_repo}:/work", "-v", f"{args.shared}:/shared"]
        if args.user:
            command += ["--user", args.user]
    else:
        # Docker DNS resolves aliases, not --hostname: other roles reach the relay by name.
        command += ["--network", args.network, "--hostname", host, "--network-alias", host,
                    "-v", f"{ROOT}:/work", "-v", f"{Path(args.shared).resolve()}:/shared"]
    if rank == 0 and limit != "max":
        command += ["--memory", str(limit), "--memory-swap", str(limit)]
    for key, value in sorted({**env, "SLURM_PROCID": str(rank)}.items()):
        command += ["-e", f"{key}={value}"]
    return command + [args.image, "python3", "scripts/ice_worker.py"]


def on_host(args, host, command, check=True):
    """Run a command on a role's host (local for docker-network mode)."""
    if args.mode == "ssh":
        target = f"{args.ssh_user}@{host}" if args.ssh_user else host
        command = ["ssh", "-o", "BatchMode=yes", target, shlex.join(command)]
    return subprocess.run(command, capture_output=True, text=True, check=check)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--relay", choices=["stock", "ours"], required=True)
    p.add_argument("--relay-memory", default="2G", help="relay container memory limit, e.g. 2G, or max")
    p.add_argument("--action", choices=["skip", "latest"], default="skip")
    p.add_argument("--label", required=True)
    p.add_argument("--hosts", nargs=4, required=True, metavar=("RELAY", "PUBLISHER", "GEN_A", "GEN_B"))
    p.add_argument("--mode", choices=["ssh", "docker-network"], required=True)
    p.add_argument("--shared", required=True, help="shared run directory (same path on every host in ssh mode)")
    p.add_argument("--remote-repo", default="/home/ubuntu/moqt-relay-fairness", help="ssh mode: checkout on each host")
    p.add_argument("--ssh-user", default=None)
    p.add_argument("--user", default=None, help="ssh mode: uid:gid for containers, so NFS files stay writable")
    p.add_argument("--image", default="moqt-memory")
    p.add_argument("--network", default="moqt-net", help="docker-network mode: network name")
    p.add_argument("--stalled", type=int, default=64)
    p.add_argument("--healthy", type=int, default=8)
    p.add_argument("--tracks", type=int, default=16)
    p.add_argument("--stagger", type=float, default=5)
    p.add_argument("--resume", type=float, default=15)
    args = p.parse_args()
    if len(set(args.hosts)) != 4:
        p.error("the four roles need four distinct host names")
    limit = parse_limit(args.relay_memory)
    if args.mode == "docker-network":
        subprocess.run(["docker", "network", "create", args.network], capture_output=True)

    tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"{args.label}-{args.relay}-{tag}"
    run = Path(args.shared) / name  # this machine's view of the shared directory
    run.mkdir(parents=True)
    (run / "nodes.txt").write_text("".join(h + "\n" for h in args.hosts))
    subprocess.run([sys.executable, str(ROOT / "scripts/make_cert.py"), "--out", str(run / "certs"),
                    "--host", args.hosts[0]], check=True)
    ours = json.loads(on_host(args, args.hosts[0], ["docker", "run", "--rm", args.image, "cat",
                                                    f"{IMAGE_BUILD}/.local/ours.json"]).stdout)
    env = {k: str(v) for k, v in workload(args.stalled, args.healthy, args.tracks, args.stagger, args.resume).items()}
    env.update(MOQT_RUN_DIR=f"/shared/{name}", MOQT_LOAD_BINARY=ours["client_binary"],
               MOQT_FRAME_FILE="/work/fixtures/live-frames.bin", SLURM_JOB_ID=f"multihost-{tag}")
    if args.relay == "stock":
        env["MOQT_RELAY_BINARY"] = f"{IMAGE_BUILD}/.local/stock/moq-relay-ietf"
    else:
        env.update({k: str(v) for k, v in OURS_POLICY.items()})
        env.update(MOQT_RELAY_BINARY=ours["binary"], MOQT_BUILD_MANIFEST=ours["manifest_path"],
                   MOQT_SUBGROUP_TIMEOUT_ACTION=args.action)
    record = {"relay": args.relay, "relay_memory_max": limit, "mode": args.mode, "hosts": dict(zip(ROLES, args.hosts)),
              "action": args.action if args.relay == "ours" else None,
              "patch_sha256": ours.get("patch_sha256") if args.relay == "ours" else None,
              "workload": {k: v for k, v in sorted(env.items()) if k.startswith("MOQT_") and k != "MOQT_RUN_DIR"},
              "git_commit": subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                                           capture_output=True, text=True).stdout.strip()}
    if args.mode == "ssh":  # cross-host freshness needs a measured clock bound
        record["clock_before"] = {role: on_host(args, host, ["chronyc", "tracking"], check=False).stdout
                                  for role, host in zip(ROLES, args.hosts)}
    (run / "launcher.json").write_text(json.dumps(record, indent=2) + "\n")

    names = [f"moqt-{name}-{role}" for role in ROLES]
    for rank, (host, container) in enumerate(zip(args.hosts, names)):
        on_host(args, host, docker_command(args, rank, host, container, env, limit))
        print(f"started {ROLES[rank]} on {host}", flush=True)

    def finish(rank):
        host, container = args.hosts[rank], names[rank]
        code = on_host(args, host, ["docker", "wait", container], check=False).stdout.strip()
        state = on_host(args, host, ["docker", "inspect", container, "--format", "{{json .State}}"], check=False).stdout
        (run / f"{ROLES[rank]}.container.log").write_text(
            on_host(args, host, ["docker", "logs", container], check=False).stdout)
        on_host(args, host, ["docker", "rm", container], check=False)
        return int(code) if code.lstrip("-").isdigit() else None, json.loads(state or "{}")

    with ThreadPoolExecutor(4) as pool:
        outcomes = list(pool.map(finish, range(4)))
    record.update(worker_exit_codes=[c for c, _ in outcomes],
                  relay_container_oom_killed=outcomes[0][1].get("OOMKilled"))
    if args.mode == "ssh":
        record["clock_after"] = {role: on_host(args, host, ["chronyc", "tracking"], check=False).stdout
                                 for role, host in zip(ROLES, args.hosts)}
    (run / "launcher.json").write_text(json.dumps(record, indent=2) + "\n")
    print(json.dumps({"run": str(run), "worker_exit_codes": record["worker_exit_codes"],
                      "relay_container_oom_killed": record["relay_container_oom_killed"]}, indent=1))


if __name__ == "__main__":
    main()
