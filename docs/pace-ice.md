# Running the testbed on PACE ICE

Use four ICE compute nodes to run the same live-media workload through the stock relay and our 0005 relay. Sections 1–3 cover checkout, build, submission and checking the first pair. The [full matrix instructions](#run-the-rest-of-the-matrix) give the remaining commands and the controls needed on ICE. The cluster run is pending.

## What a batch job means

You submit a small script to Slurm, the cluster's scheduler. Slurm waits until the requested computers are available, reserves them, and runs the script. `sbatch` returning a job number means the request was accepted; it does not mean the experiment finished or succeeded. Use `squeue` to see whether it is waiting or running, and inspect its logs and `sacct` status after it finishes.

The script requests four nodes, one process per node, eight allocated CPUs per process, 32 GiB of memory per node, and 30 minutes. The processes start native QUIC applications; there is no Docker or privileged network configuration.

| Slurm rank | Role | Work |
| --- | --- | --- |
| 0 | Relay | Selected stock or patched relay, TLS, policy settings, and metrics snapshots |
| 1 | Publisher | Synthetic source; configurable track count, bitrate, object rate, and priority |
| 2 | Client generator | First half of the independent subscriber connections |
| 3 | Client generator | Remaining subscriber connections |

An allocated CPU is a scheduler resource; eight requested CPUs do not establish the server's complete physical CPU model. The worker records `lscpu`, memory, kernel, interfaces, routes, and Slurm settings on each node. Check these records before describing the hardware in the report. The allocation does not request GPUs or guarantee exclusive access to entire physical nodes.

## 1. Get onto ICE and choose a working directory

Use the ICE access method provided by your course. The usual SSH endpoint is:

```bash
ssh YOUR_GT_USERNAME@login-ice.pace.gatech.edu
```

Follow the current GT VPN and sign-in instructions if required. An interactive web terminal is also available through [ICE Open OnDemand](https://ondemand-ice.pace.gatech.edu/). Do not put passwords or private SSH keys in this repository.

Use a shared directory that all allocated nodes can read. If your account provides the usual `~/scratch` directory, it is a convenient place for this checkout and generated outputs:

```bash
pace-quota
test -d "$HOME/scratch"
cd "$HOME/scratch"
```

If that directory is absent, use your course's assigned project/scratch location. Do not assume that `scratch` has a particular quota, backup policy, or lifetime. Check [ICE storage guidance, KB0042094](https://gatech.service-now.com/home?id=kb_article_view&sysparm_article=KB0042094) and preserve important results outside temporary storage. Transfer or clone this repository into the chosen directory, including its pinned submodule:

```bash
git clone --branch codex/local-testbed https://github.com/kaustubhbhal/moqt-relay-fairness.git
cd moqt-relay-fairness
git submodule update --init --recursive
mkdir -p logs results
```

For an existing checkout, use `git switch codex/local-testbed` and `git pull --ff-only` in place of cloning, then update the submodule and create the log directories as above. The scripts must be submitted from the repository root. Slurm does not copy the checkout to the compute nodes automatically.

## 2. Build stock, our 0005 relay and the shared workload binary

Start from the repo root on shared storage. In Bash, request one compute node for the build. Load any course-required compiler or Rust modules on the compute node. The build helper calls the Rust 1.90.0 toolchain through rustup.

```bash
salloc --nodes=1 --ntasks=1 --cpus-per-task=8 --mem=32G --time=01:00:00
srun --pty bash
```

Inside the compute-node shell, run this block. It builds the stock relay from the pinned submodule and applies the cumulative 0005 patch in a separate checkout. Both runs will use the **same** 0005-built `moqt-load` executable for the publisher and subscribers. That executable supports the delivery-timeout and frame-subgroup options used below.

```bash
(
  set -euo pipefail
  cd "$(git rev-parse --show-toplevel)"
  rustc +1.90.0 --version
  python3 --version
  openssl version
  test "$(git -C vendor/moq-rs rev-parse HEAD)" = 3b2b584b47e4a18f3a6bf48dc9a665c736743443
  git -C vendor/moq-rs diff --quiet HEAD --
  mkdir -p .local logs results
  cargo +1.90.0 build --manifest-path vendor/moq-rs/Cargo.toml \
    --release --locked -p moq-relay-ietf --features metrics-prometheus \
    --target-dir "$PWD/.local/ice-stock"
  python3 scripts/build_variant.py --patch patches/0005-live-group-admission.patch \
    --target-dir .local/ice-0005 --build-client | tee .local/ice-0005-build.log
  # Cargo test writes progress before the helper prints its final JSON manifest.
  sed -n '/^{$/,$p' .local/ice-0005-build.log > .local/ice-0005.json
  python3 -m json.tool .local/ice-0005.json
)
```

The build should finish with a manifest containing `binary`, `client_binary` and `manifest_path`. The stock binary is at `.local/ice-stock/release/moq-relay-ietf`. After a successful build, type `exit` to leave the compute-node shell and `exit` again if you are still in the allocation shell. Return to the same shared repo root on the login node.

## 3. Run the first stock vs. ours test

Start with **Shared track / everyone watches** from the [test matrix](pace-test-cases.md). Eight viewers watch the same 4 Mbps track for 60 seconds. Nobody pauses. This gives us a baseline for viewer throughput and relay memory and checks that both relays deliver the frame fixture. It works before the team sets up external bandwidth shaping. Our DRR scheduler needs an application rate, so we set it to 128 Mbps against 32 Mbps of requested media. Leave the network path open for both jobs.

### Submit one run per relay

Run the whole block in Bash from the shared repo root. It defines a reusable submission function and starts the first pair. Each pair gets its own directory with both job IDs. The second job starts after the first one finishes. If your course requires a Slurm account or partition, add the same options to both submissions. Separate jobs can receive different nodes. Each run saves its node list.

```bash
submit_pair() {
  # Arguments: case ID, repeat, viewers, tracks, all-track viewers, paused viewers,
  # our application rate (Mbps), and optionally the site's configured job script.
  local case_id=$1 repeat=$2 viewers=$3 tracks=$4 multi=$5 paused=$6 rate=$7
  case "$case_id" in
    B*|G-*) if [[ -z "${8:-}" ]]; then
              echo "Set the site job script for this controlled case first." >&2
              return 1
            fi ;;
  esac
  local job_script=${8:-scripts/ice.slurm}
  case "$repeat" in 1|2|3) ;; *) echo "Repeat must be 1, 2 or 3" >&2; return 1 ;; esac
  test -r "$job_script" || { echo "Missing job script: $job_script" >&2; return 1; }
  pair_dir=$(mktemp -d "$PWD/results/${case_id}-r${repeat}.XXXXXX") || return 1
  echo "Pair directory: $pair_dir"
  (
    set -euo pipefail
    for key in ${!MOQT_@}; do unset "$key"; done
    manifest_value() {
      python3 -c 'import json, sys; print(json.load(open(".local/ice-0005.json"))[sys.argv[1]])' "$1"
    }
    export MOQT_LOAD_BINARY
    MOQT_LOAD_BINARY=$(manifest_value client_binary)
    export MOQT_FRAME_FILE="$PWD/fixtures/live-frames.bin"
    export MOQT_CLIENTS="$viewers" MOQT_TRACKS="$tracks" MOQT_EXTRA_TRACK_CLIENTS="$multi"
    export MOQT_DURATION=60 MOQT_STALL_CLIENTS="$paused" MOQT_STALL_AFTER=20 MOQT_STALL_FOR=10
    export MOQT_BITRATE=4000000 MOQT_FPS=30 MOQT_GROUP_FRAMES=30 MOQT_FRAME_SUBGROUPS=1
    export MOQT_DELIVERY_TIMEOUT_MS=150 MOQT_ALLOW_POLICY_TERMINATION=1
    export MOQT_RECEIVE_WINDOW=262144 MOQT_STREAM_RECEIVE_WINDOW=65536 MOQT_MAX_UNI_STREAMS=64
    stock_binary="$PWD/.local/ice-stock/release/moq-relay-ietf"
    ours_binary=$(manifest_value binary)
    manifest=$(manifest_value manifest_path)
    test -x "$MOQT_LOAD_BINARY" && test -x "$stock_binary" && test -x "$ours_binary" || exit 1
    test -r "$MOQT_FRAME_FILE" && test -r "$manifest" || exit 1

    order=(stock ours)
    if [[ "$repeat" == 2 ]]; then order=(ours stock); fi
    if [[ "$case_id" == sizing-* ]]; then order=(stock); fi
    dependency=()
    for relay in "${order[@]}"; do
      # Isolate each submission's environment, including when stock runs second.
      job=$(
        if [[ "$relay" == stock ]]; then
          export MOQT_RELAY_BINARY="$stock_binary"
        else
          export MOQT_RELAY_BINARY="$ours_binary" MOQT_BUILD_MANIFEST="$manifest"
          export MOQT_SCHEDULER=drr MOQT_APPLICATION_MBPS="$rate"
          export MOQT_SESSION_BUFFER_BYTES=16777216 MOQT_GLOBAL_BUFFER_BYTES=16777216
          export MOQT_GLOBAL_RESERVATION=object MOQT_MAX_GROUP_BYTES=32768
          export MOQT_MAX_SUBGROUP_AGE_MS=145 MOQT_SUBGROUP_TIMEOUT_ACTION=latest
        fi
        sbatch --parsable --export=ALL --job-name="moqt-$relay" \
          ${dependency[@]+"${dependency[@]}"} "$job_script"
      )
      job=${job%%;*}
      echo "$job" > "$pair_dir/$relay.id"
      echo "$relay job: $job"
      dependency=("--dependency=afterany:$job")
    done
  )
}

submit_pair M1-0 1 8 1 0 0 128
```

Keep the printed pair directory. If you reconnect, set `pair_dir` to that directory in the repo. Check the queue and job exit codes:

```bash
stock=$(cat "$pair_dir/stock.id")
ours=$(cat "$pair_dir/ours.id")
squeue -j "$stock,$ours"
sacct -j "$stock,$ours" --format=JobID,JobName,State,ExitCode,Elapsed,NodeList
```

### Check what each viewer received

After both jobs finish, run this from the repo root. It discards the first five seconds, merges both subscriber generators, checks that both runs used the same load executable and video, and prints each viewer's received frame count and payload Mbps. It also prints each relay's peak sampled resident memory (RSS). A useful first run has eight viewers receiving frames for each relay with zero subscription terminations.

```bash
(
  set -eu
  stock=$(cat "$pair_dir/stock.id")
  ours=$(cat "$pair_dir/ours.id")
  for id in "$stock" "$ours"; do
    python3 scripts/analyze_ice_isolation.py "results/ice-$id" --warmup 5 > /dev/null
  done
  python3 - "$stock" "$ours" <<'PY'
import json
import sys
from pathlib import Path

runs = [json.loads(Path(f"results/ice-{job}/isolation-summary.json").read_text())
        for job in sys.argv[1:]]
stock, ours = runs
assert stock["binary_sha256"]["relay"] != ours["binary_sha256"]["relay"], "same relay binary"
assert stock["binary_sha256"]["load"] == ours["binary_sha256"]["load"], "different load binary"
assert stock["configuration"]["frame_sha256"] == ours["configuration"]["frame_sha256"], "different video"
ok = True
for label, run in zip(("stock", "ours"), runs):
    rss = run["peak_relay_rss_bytes"]
    print(label, "peak relay RSS (MiB):", round(rss / 2**20, 2) if rss is not None else "unavailable")
    print("viewer  frames  payload Mbps  terminations")
    for c in run["clients"]:
        print(f'{c["client"]:6} {c["objects"]:7} {c["throughput_mbps"]:13.2f} {c["terminated_subscriptions"]:13}')
    ok &= len(run["clients"]) == 8 and all(c["objects"] > 0 and c["terminated_subscriptions"] == 0
                                           for c in run["clients"])
if not ok:
    sys.exit("At least one viewer missed the baseline. Keep the run and inspect its logs.")
PY
)
```

For a failed job, inspect `logs/ice-JOBID.out`, the `*.failed.json` marker and each role's `stderr.log` in `results/ice-JOBID/`. Keep failures with the successful attempts. For each completed run, enter its metrics and job ID in the [workbook](pace-testing-matrix.xlsx). Clock verification is required before interpreting frame ages. This first pair checks ordinary delivery. To measure the effect of pausing, the next matched case is **Shared track / four viewers pause**, with `MOQT_STALL_CLIENTS=4`, `MOQT_STALL_AFTER=20` and `MOQT_STALL_FOR=10` on both relays. Use three pairs per case for the report and alternate which relay goes first.

## Run the rest of the matrix

Use the `submit_pair` function from section 3 in the same Bash shell. Each call submits **one stock job and one 0005 job**. The first argument matches the short ID in the workbook's Run log. Set `r=1` for the first pair, then use `r=2` and `r=3` for the repeats. The function automatically runs ours first on repeat 2. If the first pair above completed with the intended settings, count it as repeat 1 of M1-0. Save every pair directory, including failed attempts.

| Workbook case | Command for one repeat | Control to verify |
| --- | --- | --- |
| Shared track / everyone watches | `submit_pair M1-0 "$r" 8 1 0 0 128` | Open link |
| Shared track / four viewers pause | `submit_pair M1-4 "$r" 8 1 0 4 128` | Open link |
| Four tracks / everyone watches | `submit_pair M4-0 "$r" 8 4 4 0 128` | Open link |
| Four tracks / four viewers pause | `submit_pair M4-4 "$r" 8 4 4 4 128` | Open link |
| 32 Mbps / one track each | `submit_pair B32-0 "$r" 4 4 0 0 32 "$bw32_job"` | Shared 32 Mbps egress |
| 32 Mbps / one four-track viewer | `submit_pair B32-1 "$r" 4 4 1 0 32 "$bw32_job"` | Shared 32 Mbps egress |
| 12 Mbps / one track each | `submit_pair B12-0 "$r" 4 4 0 0 12 "$bw12_job"` | Shared 12 Mbps egress |
| 12 Mbps / one four-track viewer | `submit_pair B12-1 "$r" 4 4 1 0 12 "$bw12_job"` | Shared 12 Mbps egress |
| Roomy memory / everyone watches | `submit_pair G-R-C "$r" 8 "$tracks" 4 0 "$open_rate" "$roomy_job"` | Chosen roomy relay limit |
| Roomy memory / half pause | `submit_pair G-R-P "$r" 8 "$tracks" 4 4 "$open_rate" "$roomy_job"` | Same roomy limit |
| Tight memory / everyone watches | `submit_pair G-T-C "$r" 8 "$tracks" 4 0 "$open_rate" "$tight_job"` | Chosen tight relay limit |
| Tight memory / half pause | `submit_pair G-T-P "$r" 8 "$tracks" 4 4 "$open_rate" "$tight_job"` | Same tight limit |

**Open-link cases.** The existing four-node launcher can submit the first four rows as written. For example, after the first baseline pair, run `r=1` and then `submit_pair M1-4 "$r" 8 1 0 4 128`. The lowest four viewer IDs pause from second 20 to 30. Compare IDs 4–7 over that same interval on both relays. For the four-track cases, confirm the continuous workload sustains the offered rate (80 Mbps across all eight viewers) and record generator CPU and link headroom.

**Bandwidth cases.** The setup team still needs to provide the two job scripts referenced by `bw32_job` and `bw12_job`. Each must apply a single aggregate external limit to the relay's outgoing viewer traffic for either binary, keep the original four-worker layout and result paths, and record the effective limit and measured wire rate. Set the variables to those script paths once verified. Four independent 12 Mbps viewer links would allow 48 Mbps in total. Setting only `MOQT_APPLICATION_MBPS` would limit ours alone. Leave these rows pending until the same external limit is available for stock.

**Choosing the memory workload.** Reuse the roomy, paused stock result from M4-4. Use the workbook's sizing section and the [case guide](pace-test-cases.md#choose-the-workload-for-the-larger-memory-test) for the optional 8- and 16-track comparisons. If needed and feasible, run `submit_pair sizing-8 1 8 8 4 4 0`, followed by `submit_pair sizing-16 1 8 16 4 4 0`. The sizing calls submit only stock. The rate argument is unused for stock. Record the measured peak and log path even if the run levels off below 1 GiB. Set `tracks` to the *selected* count (4, 8 or 16). For G, use `open_rate=$((2 * 4 * (4 * tracks + 4)))` in Mbps. This puts our application rate at twice the requested media rate with four multi-track viewers and four single-track viewers. Verify the continuous control can sustain the workload.

**Roomy and tight cases.** The setup team still needs to supply `roomy_job` and `tight_job`, two job scripts that apply the chosen memory allowance to the relay alone and preserve the worker output. Set both variables to verified paths. For each job save the actual limit, peak usage and stall or reclaim counters from the relay's own resource group, plus its exit or out-of-memory status. Keep publisher and generator allocations identical. The existing `--mem=32G` request applies to each node, while the two 16 MiB application budgets cover only part of our relay's memory. Neither setting implements this comparison. A GiB-scale RSS peak establishes process size. Evidence of a memory bottleneck also needs pressure measurements and delivery results from the matched roomy run.

### Put the results in the workbook

Open the pair directory printed by each call and use its `stock.id` and `ours.id` to locate the two result directories. Run the analyzer for **each completed job** with `--warmup 5`. Section 3's eight-viewer check applies to M1-0. Bandwidth cases have four viewers, and a termination in an overload case is an experimental outcome.

| Workbook field | Where to get it |
| --- | --- |
| Run ID, relay, repeat, limits and outcome | Pair directory, job IDs, `sacct`, role metadata and site control logs. Record all failed attempts. |
| Payload Mbps, fairness, subscription terminations, peak relay RSS | `isolation-summary.json`: `clients[].throughput_mbps`, `jain_session_throughput`, `terminated_subscriptions` and `peak_relay_rss_bytes`. Divide bytes by 1,073,741,824 for GiB. Use subscriber and worker errors for disconnects and failed runs. |
| Unique retained media | Where exposed, use `metric_maxima.moq_relay_peak_stored_payload_bytes`. Leave the stock field blank when unavailable. |
| Wire Mbps, enforced memory limit, peak cgroup use, stall time, reclaim and OOM count | Collect these on the allocated relay through the site job script. The default worker samples process RSS and Prometheus counters. |
| Timely Mbps and P99 frame age | After recording cross-node clock uncertainty, rerun the analyzer with `--clocks-verified`. Use `clients[].timely_mbps` and `clients[].p99_latency_ms` for session totals and ages. |
| Per-track fresh frames/s, longest gap, recovery and phase comparisons | For multi-track workloads the clock-verified summary includes `live_tracks`. Single-track rows and separate before/during/after windows require analysis of `merged-subscribers.jsonl`. Group by viewer and track, use each viewer's own ready time and the recorded pause/resume boundaries, and apply the 150 ms freshness definition in the [case guide](pace-test-cases.md#numbers-to-bring-back). For always-watching controls use the corresponding 20–30 s window. |

Across the three repeats, report the individual stock/ours pairs and the median paired difference. Keep the never-paused viewers visible. Align memory stalls with their frame gaps before attributing a loss of service to memory.

## 4. TLS, startup, and cleanup

The first job script reads the allocated node list, then invokes:

```bash
python3 scripts/make_cert.py --out RESULTS_DIRECTORY/certs --host RELAY_HOSTNAME
```

This creates `cert.pem` and `key.pem` for the allocated relay hostname. All clients verify the certificate using that run's certificate file as their TLS root. The job creates private result directories and uses a new certificate for each run; it does not disable TLS verification. A hostname mismatch is a configuration error to fix, not a reason to silently turn verification off.

The relay CLI requires a numeric bind address, so the worker resolves the allocated relay hostname to IPv4 for `--bind`. Clients use the original DNS name in `moqt://HOST:4443`. If ICE's selected interface cannot carry these connections, inspect the recorded addresses/routes and test the permitted node-to-node path. An advertised InfiniBand speed is not evidence of the actual QUIC path or its throughput.

The workers wait for relay metrics, then for the publisher's own accepted-track `ready` event, before starting subscribers. A publisher-count metric alone is not used as evidence that publishing was accepted. Readiness waits time out after 90 seconds. A fresh per-job coordinator file avoids interference from another relay's `/tmp` state. Each generator must exit successfully and provide `ready` and `complete` events for exactly its assigned client IDs before it is marked done. When both generators finish, the publisher and relay stop. Slurm terminates the other workers if one fails. Workers handle termination by stopping their child process and copying logs from node-local temporary storage into the shared results directory. An abrupt node failure or forced kill may prevent that final copy; absence of logs is not a successful run.

## 5. Find the output and check success

For job `12345`, inspect `logs/ice-12345.out` and `results/ice-12345/`:

```bash
sacct -j 12345 --format=JobID,State,Elapsed,ExitCode,MaxRSS
```

Replace `12345` with the real job ID. Use `scancel 12345` only when you intend to stop that job.

Each role writes:

- `metadata.json`: hardware/software/allocation information and workload parameters.
- `worker.jsonl`: orchestration events and exact child commands.
- `process.jsonl`: approximately one-second samples of the child process's resident memory and cumulative CPU seconds, using the same sampler as the local runner.
- `stdout.jsonl`: the load program's original JSONL output; the relay may leave this empty.
- `stderr.log`: diagnostic messages, including the stock relay's text logs.

The relay also writes `metrics.jsonl`, containing timestamped Prometheus snapshots. Top-level files record commits, dirty-checkout status, allocated nodes, allocation details, and readiness/completion markers. A `*.failed.json` file explains a worker failure. Check received Objects as well as readiness/completion and Slurm's exit code: a successfully running process is not sufficient evidence that useful media was delivered. Slurm's `MaxRSS` is a coarse job-step metric. The one-second process samples can also miss short peaks; neither measure isolates Object-cache memory.

Export the raw outputs before analysis and retain the exact configuration used. Keep `certs/key.pem` private and exclude it from shared report artifacts. Cross-node latency needs clock-offset checks; `chronyc tracking` is recorded where available, but a successful command alone does not establish sufficiently synchronized clocks. Do not subtract timestamps from unrelated monotonic clocks on different machines.

### Combine the two subscriber generators

After all four workers finish, run:

```bash
python3 scripts/analyze_ice_isolation.py results/ice-12345 --warmup 3
```

This checks worker completion, matching workloads and binary hashes, complete global client-ID coverage, and each client's observation duration. It writes `merged-subscribers.jsonl` and `isolation-summary.json`. Per-session throughput sums every track on that client's original connection; terminated and zero-delivery sessions remain in the denominator. Original role logs are preserved.

By default, the summary reports throughput, fairness, RSS, and relay counters but leaves latency and timely-goodput fields unset. Receiver-local timestamps are enough for throughput; publisher-to-receiver latency requires cross-node clock validation. Only after recording sufficiently small clock-offset uncertainty should you rerun with `--clocks-verified`. That flag is an operator assertion, not an automatic synchronization check. Negative measured latency still fails validation when the assertion is supplied.

## What this experiment can claim

The first pair establishes delivery and process-memory baselines under light load. The 0005 relay enables DRR, object-level shared-memory admission, per-session limits and latest-subgroup forwarding. The application budgets cover media managed by the relay. RSS also includes transport buffers and allocator overhead.

For the 12 and 32 Mbps bandwidth comparisons, verify a shared external outgoing limit for both binaries. Only the patched relay accepts `MOQT_APPLICATION_MBPS`. For memory-pressure comparisons, verify a relay-only enforced memory limit and collect memory stalls alongside delivery. The launcher's default 32 GiB request applies to each node. See the [test cases](pace-test-cases.md) for the controls and repeat schedule.

## Sources and verification status

We checked the first pair locally with the four worker processes on one Mac, using the same workload and five-second warmup. All eight viewers received video for both relays and every subscription stayed connected. Stock delivered 4.00 Mbps per viewer and peaked at 22.91 MiB sampled RSS. Our 0005 relay delivered 3.35–3.40 Mbps per viewer and peaked at 66.66 MiB. This is one no-pause pair. Record ICE's own measurements for the workbook.

The worker integration check can be repeated on a development computer with `python3 tests/ice_local_smoke.py` after building both binaries. It also accepts `--relay-binary`, `--load-binary`, `--build-manifest`, and the workload/policy settings to check the patched path. It uses four local processes and a mock allocation environment, with a real relay and TLS connections. It checks readiness, client completion, process samples, and cleanup. It does not invoke `sbatch` or `srun`, reserve cluster machines, or validate ICE networking.

Reviewed November 10, 2026. The [GT teaching page](https://sites.gatech.edu/higheducation2024/tutorial/) links to the ICE job and storage articles above. Both ServiceNow article URLs were inaccessible through the documentation-fetch tool, so their current contents and account-specific limits were **not** independently verified. Open them through your normal GT sign-in if necessary.

The launch structure follows the [official Slurm sbatch documentation](https://slurm.schedmd.com/sbatch.html), [srun documentation](https://slurm.schedmd.com/srun.html), and [Slurm environment-variable reference](https://slurm.schedmd.com/pdfs/summary.pdf). Relay flags and the metrics feature were checked against the pinned source in `vendor/moq-rs/moq-relay-ietf/src/bin/moq-relay-ietf/main.rs` and `vendor/moq-rs/moq-native-ietf/src/tls.rs`.
