# Making the relay run out of memory

Report II feedback asked for an experiment where memory is the bottleneck, beyond toy examples, and whether the relay can actually run out of memory with realistic specs. This experiment does that. Viewers that stop reading at different moments make the stock relay grow by 44–52 MiB each. With the relay limited to 2 GiB in a Linux container, stock was killed by the kernel in all three runs, about 230 s in with 46 viewers stalled, and its eight healthy viewers went from 30 fresh frames/s to nothing for the remaining two minutes. Our relay (patch 0006) served the same 64 stalled and 8 healthy viewers under the same limit at 80–82 MiB, kept the healthy viewers at 30 fresh frames/s, and returned every stalled viewer to live video on its original subscription within about 0.65 s.

The [results write-up](memory-experiment-writeup.md) collects every finding, figure and number for the paper and slides; the [EC2 handoff](ec2-handoff.md) repeats the comparison on four machines.

## Why stock grows: 128 subgroups per stalled subscription

In the pinned stock relay, each downstream subscription runs one forwarding task per subgroup, up to `MAX_CONCURRENT_SUBGROUPS = 128` (`moq-transport/src/session/subscribed.rs:26,559`). Each task holds a reader that keeps its subgroup's media alive until the task finishes sending it. When a viewer stops reading, QUIC flow control blocks those tasks, so up to 128 subgroups stay pinned. After that, the forwarder stops pulling, and `SubgroupsReader::next` (`serve/subgroup.rs:172`) later hands it only the newest subgroup. Stock therefore never builds an unbounded backlog for one viewer.

Two consequences decide the workload:

- **Viewers who stall at the same moment share memory.** They pin the same 128 subgroups, which is why the planned PACE memory cases, where four viewers pause together, would top out at tens of MiB.
- **Viewers who stall at different moments pin separate windows.** With one picture per subgroup at 30 frames/s, 128 subgroups span 4.3 s. Viewers stalling more than 4.3 s apart pin disjoint media, so memory grows with the number of stalled subscriptions.

At 4 Mbit/s a 128-picture window is 2.03 MiB of payload per track. We measured about 3.2 MiB of relay RSS per stalled track subscription on macOS; allocation around the received chunks adds the rest. A viewer watching 16 tracks therefore costs stock about 52 MiB. 1,024 stalled subscriptions — 64 viewers × 16 tracks — need about 3.3 GiB.

Our relay with `skip` (patches 0005 and 0006) resets a subgroup whose forwarding has taken longer than 145 ms and keeps the subscription, so a stalled viewer pins only the last few pictures per track. The 16 MiB global and per-session budgets bound the stored media it retains, though not every other allocation. 0005 also leaked while viewers were stalled; 0006 fixes that (see [below](#our-relay-leaked-while-viewers-were-stalled)).

## Workload

`--stall-stagger S` makes stalled client *k* (global ID) connect *k × S* seconds late. Each stalled viewer requests every track, reads for `--stall-after` seconds, stops reading for `--stall-for` seconds, then resumes on the same subscription. Healthy viewers watch track 0 throughout. Joining one at a time keeps the offered load low: only one stalled viewer receives its 16-track bundle at any moment. `--stall-for` exceeds the join span, so every stalled viewer is paused at once before the first resumes.

Both relays use the same client binary and settings: 16 tracks at 4 Mbit/s and 30 frames/s, one independently decodable JPEG per subgroup (`fixtures/live-frames.bin`), 150 ms delivery timeout, 256 KiB/64 KiB receive windows and 64 incoming streams. Ours adds DRR with the application rate far above demand, object admission with a 32 KiB subgroup maximum, 16 MiB session and global budgets, and `skip` at 145 ms.

## The relay running out of memory (Docker, 2 GiB limit)

We ran the PACE workload in Docker Desktop's Linux VM on the same Apple M2 Max (12 CPUs, 11.7 GiB, cgroup v2). One container per run starts all four worker roles from the PACE launcher. Only the relay worker and the relay it starts sit in a cgroup with `memory.max` set and `memory.swap.max` at 0, as the relay has its own node on PACE; the publisher and both viewer generators share an unlimited sibling. 64 stalled viewers each request all 16 tracks and join 5 s apart; 8 healthy viewers watch track 0 for 348 s. Both relays use the same image, client and workload as `submit_memory_pair.sh`; ours is 0006 with `skip`. Every process shares one clock, so freshness uses the 150 ms threshold.

**Calibration without a limit.** Stock peaked at 2,849 MiB, 44.2 MiB per stalled viewer. 0006 peaked at 82 MiB. Both completed, with 64/64 stalled viewers recovered and no client errors. The publisher peaked near 10 MiB and the viewer generators at 64–88 MiB. A 2 GiB limit therefore falls about 46 viewers into stock's schedule and sits 25 times above our relay's peak.

![Stock's memory climbs into the 2 GiB limit and the kernel kills it at 231 s; healthy viewers' fresh frames drop from 30/s to zero. Our relay stays near 80 MiB and keeps 30 fresh frames/s.](figures/relay-out-of-memory-docker.png)

| Three repeats, relay limited to 2 GiB | Stock | Ours (0006, `skip`) |
| --- | ---: | ---: |
| Outcome | **Killed by the kernel in 3/3 runs** (exit −9, one `oom_kill` each) | **Completed 3/3 runs** |
| When | 230.1–231.4 s, with 46 viewers stalled | — |
| Peak relay RSS | 2,033–2,039 MiB, at the limit | 80.3–82.1 MiB |
| Healthy viewers: fresh frames/s in the minute before stock died | 29.6–29.9 | 30.0 throughout |
| Healthy viewers: longest gap between fresh frames | 117–119 s, the rest of the run | 50–66 ms |
| Stalled viewers back to fresh media | 0/64 — the relay was gone before any resumed | 64/64; median 594–634 ms, slowest 605–642 ms |
| Client errors, ended subscriptions | — every viewer stopped receiving when the relay died, and the harness ended the run | 0, 0 |

The stalled viewers alone pushed stock out of memory, and the failure took down everyone: the eight viewers that never stopped reading lost their video at the same instant. Under the same limit our relay never came close.

A forced check with a 128 MiB limit and six stalled viewers produced the same contrast in seconds: stock was OOM-killed while 0006 served every viewer at a 23 MiB RSS peak. Building that check exposed a harness bug, now fixed: the worker hashed the 268 MB relay binary with a single read, so a tight limit killed the worker before the relay started. Hashes now stream.

**Recovery timing.** In Docker every stalled viewer on our relay recovered about 600 ms after resuming. Each recovery equalled the wait for the start of the next one-second media group plus 14–30 ms, and all viewers resumed at the same point in that cycle because their joins are exactly 5 s apart. On macOS the same relay recovered within the current group, in a median of 37 ms. Our relay therefore returns a viewer to live within about one group, here one second, but not always faster than stock: in Docker calibration stock recovered in a median of 290 ms, after first sending each viewer its pinned stale pictures. Resuming later within the same group, as the `latest` path already does, would remove that wait.

[Docker runs](../results/memory/2026-12-01/docker/) (the forced check, the calibration pair and all six comparison runs, including the failed stock runs) · reproduce from the repository root:

```bash
docker build -f docker/Dockerfile -t moqt-memory .          # stock, 0006 and the client for Linux
scripts/docker_memory_pair.sh calib 1 max                    # calibration, no limit
for r in 1 2 3; do scripts/docker_memory_pair.sh oom "$r" 2G; done
python3 scripts/memory_pressure.py results/docker/oom-r1-* --clocks-verified --save
```

Docker Desktop needs about 8 GiB or more of memory and 8 CPUs.

## Local results (Apple M2 Max, 32 GiB, no memory limit)

Forty stalled viewers each watched all 16 tracks and joined 5 s apart, so all 40 were paused together from 198 s until the first resumed at 213 s. Eight healthy viewers watched track 0 for 225 s. We ran two matrices on one host, each with three seeded, shuffled repeats per relay: stock against 0006, and earlier stock against 0005. Every run completed. The table gives the median and, in parentheses, the range across three runs.

![Stock relay memory rises by one 128-picture window per stalled viewer to 2.1 GiB; 0005 rises to about 230 MiB and 0006 stays near 68 MiB. Healthy viewers keep 30 fresh frames/s on all three.](figures/relay-out-of-memory-local.png)

| 40 stalled 16-track viewers, 8 healthy | Stock | Ours, 0006 (`skip`) | Ours, 0005 (`skip`), earlier matrix |
| --- | ---: | ---: | ---: |
| Relay RSS at start → peak | 24 → **2,112 MiB** (2,104–2,122) | 24 → **67.5 MiB** (67.0–67.6) | 25 → 231 MiB (227–231) |
| RSS growth per stalled viewer | 52.2 MiB (52.0–52.4) | 1.1 MiB (1.1–1.1) | 5.2 MiB (5.1–5.2) |
| Peak stored media (our counter; stock has none) | — | 1.3 MiB (1.3–1.4) | 1.5 MiB (1.3–1.5) |
| Healthy viewers: lowest fresh frames/s | 30.0 (29.4–30.0) | 30.0 (30.0–30.0) | 30.0 (30.0–30.0) |
| Healthy viewers: longest gap between fresh frames | 171 ms (144–2,201†) | 49 ms (44–50) | 49 ms (46–50) |
| Stalled viewers back to fresh media: median viewer | 344 ms (318–498) | 29 ms (27–37) | 32 ms (27–52) |
| Stalled viewers back to fresh media: slowest viewer | 381 ms (379–2,188) | 47 ms (33–54) | 51 ms (50–80) |
| Stalled viewers recovered, client errors, ended subscriptions | 40/40, 0, 0 in every run | 40/40, 0, 0 in every run | 40/40, 0, 0 in every run |

† One stock run had two host-wide stalls, at 142 s and 161 s: the runner's own sampling loop froze for 3.3 s and 2.1 s and the publisher's output paused at the same moments, so the 2.2 s gap all eight healthy viewers saw at 142 s was not the relay's doing. No other run in either matrix shows a sampler freeze. That run's 2.2 s slowest recovery is a relay result: it happened at 223 s, away from both stalls, while stock spent 2.2 s delivering 210-second-old pinned pictures before a fresh one. The first matrix's three stock runs peaked at 2,112–2,122 MiB with healthy gaps of 149–252 ms and slowest recoveries of 386–393 ms.

Stock's growth tracks the model: 640 stalled subscriptions × 128 pictures × 16,666 bytes is 1,302 MiB of pinned payload, and RSS grew about 2,090 MiB. Stock never returns the memory: RSS stays at its peak after every viewer resumes. Resuming costs healthy viewers too: in each of the first matrix's stock runs their longest gap fell at 218 s, the moment the second stalled viewer resumed and stock began sending it 2,048 pinned, stale pictures. Our relay showed no such spike. In the first matrix's stock runs the subscriber generator peaked at 106–112 MiB and the publisher at 29–31 MiB, so on PACE a per-node limit binds the relay, not the hosts generating load.

Smaller smoke runs with four stalled viewers ([archive](../results/memory/2026-12-01/exploratory/)) compared the two 0005 actions. `latest` held stored media to 0.3 MiB but gave each 16-track viewer only about 3 fresh frames/s per track while it was reading normally, because a session's one forwarding permit waits for each stream's acknowledgment. `skip` delivered 30 frames/s per track and recovered paused viewers in at most 35 ms, so the comparison uses `skip`.

### Our relay leaked while viewers were stalled

With 0005, stored media stayed at 0.25–0.76 MiB throughout, yet RSS rose about 5 MiB per stalled viewer and did not fall afterwards. A run with a 16 KiB stream window raised the growth to 6.3 MiB per viewer, so it was not QUIC send buffers filling their stream credit. To separate a working set from a leak, we held eight stalled 16-track viewers paused for 180 s at a constant count. RSS climbed linearly from 37 to 96 MiB, about 45 KiB/s per stalled viewer, while stored media stayed flat. Growth stopped when the viewers resumed. At that rate 64 stalled viewers would add 2 GiB in roughly 12 minutes, so our relay would eventually have run out of memory too.

**Cause.** Two macOS heap snapshots a minute apart showed 128 allocations — one per stalled subscription — doubling in place. Their allocation stacks ran through `Vec::push` in `moq_transport::watch::state::StateChanged::poll`, reached from `ObjectForwarder::closed()` in the subgroup forwarding loop. The watch state keeps a list of waiting tasks and deduplicates them with `Waker::will_wake`, which compares the waker's vtable address as well as its data pointer. The executor's waker and the clone stored in the list can carry two copies of the same generic vtable, so the comparison never matched and every poll appended an entry. The list drains only when the state changes. A healthy subscription changes it whenever it opens a stream. A stalled subscription under `skip` never opens one, yet its forwarder loop runs every time work expires, so the list grew without bound. Stock contains the same code but rarely triggers it: its forwarder goes quiet once 128 tasks are blocked.

**Fix.** Patch 0006 is 0005 plus a change to `watch/state.rs`: a non-null waker data pointer identifies the task, so a repeated registration replaces the old entry. Three new unit tests reproduce the unbounded growth (1,000 entries instead of 1) and fail without the change; the full upstream suite (432 `moq-transport` tests) and clippy pass. The same constant-stall probe on 0006 held RSS at 33.2–33.3 MiB for the whole 180 s, against 37–96 MiB on 0005, with the same healthy-viewer delivery and recovery. [Probe runs](../results/memory/2026-12-01/leak-probe/)

At the full 40-viewer scale, 0006 peaked at 67.0–67.6 MiB against 0005's 227–231 MiB, with the same delivery and recovery. After every stalled viewer had paused, 0006's RSS rose by under 1 MiB for the rest of the run, against about 40 MiB for 0005. The remaining 1.1 MiB per stalled viewer is state 0006 still holds while a viewer is paused; we have not broken it down by region.

[Stock vs 0006 matrix](../results/memory/2026-12-01/matrix-0006/) · [stock vs 0005 matrix](../results/memory/2026-12-01/matrix/) · [exploratory and smoke runs](../results/memory/2026-12-01/exploratory/) · reproduce with `scripts/run_memory_matrix.py --build-manifest BUILD_JSON --stock-relay STOCK_BINARY --repeats 3`, then archive with `scripts/archive_results.py MATRIX --out DEST`. Both matrices used client source `8ae3eb23caa01fb8` from this branch; our relay was the post-PR #1 0005 patch (`861b67025c8bb5da`) or 0006 (`87ba8c36d1d9b8f7`). Manifests record both executable hashes.

## Running it on PACE ICE

Build as in [the PACE guide](pace-ice.md#2-build-stock-our-0005-relay-and-the-shared-workload-binary) from this branch so the load client supports `--stall-stagger`, and also build 0006, the relay without the stalled-viewer leak:

```bash
python3 scripts/build_variant.py --patch patches/0006-bounded-watch-wakers.patch \
  --target-dir .local/ice-0006 --build-client | tee .local/ice-0006-build.log
sed -n '/^{$/,$p' .local/ice-0006-build.log > .local/ice-0006.json
```

`submit_memory_pair.sh` uses `.local/ice-0006.json` for our relay and its load client for both relays; set `MEM_OURS_MANIFEST=.local/ice-0005.json` to measure 0005 instead. Then:

**1. Confirm Slurm enforces `--mem`.** Inside one short allocation, allocate more than the limit and check that the step is killed:

```bash
srun --nodes=1 --ntasks=1 --mem=512M --time=00:05:00 \
  python3 -c "b = [bytearray(64 << 20) for _ in range(16)]; print('NOT ENFORCED')"
sacct -j "$SLURM_JOB_ID" --format=JobID,State,ExitCode,MaxRSS   # expect OUT_OF_MEMORY
srun --nodes=1 --ntasks=1 --mem=512M cat /proc/self/cgroup      # v2 shows "0::/..."
```

If the allocation prints `NOT ENFORCED`, `--mem` is only a scheduling request on that partition and the comparison below cannot show an out-of-memory kill. Report that and stop.

**2. Calibrate without a binding limit.** `scripts/submit_memory_pair.sh calib 1 32G` submits stock then ours (64 stalled 16-track viewers 5 s apart, 8 healthy viewers, about 11 minutes each). Record stock's peak relay RSS and check every role's `memory.jsonl`: the publisher and generators must stay far below the limit chosen next, because `--mem` applies to every node.

**3. Compare under a limit.** Pick a limit stock passes partway through the join schedule; with the local growth rate, 2 GiB is reached after about 39 stalled viewers. Run three pairs; repeat 2 submits ours first:

```bash
for r in 1 2 3; do scripts/submit_memory_pair.sh oom "$r" 2G; done
```

**4. Analyze every job, including failed ones.** `analyze_ice_isolation.py` refuses failed runs by design; use this instead:

```bash
python3 scripts/memory_pressure.py results/ice-STOCK_JOB results/ice-OURS_JOB --save
.local/venv-report/bin/python scripts/plot_memory_pressure.py results/ice-STOCK_JOB results/ice-OURS_JOB \
  --out docs/figures/relay-out-of-memory-pace.png --title "PACE: 2 GiB relay, viewers stall 5 s apart"
```

Each role writes `memory.jsonl` directly to shared storage once a second: process RSS plus the cgroup's effective limit, current and peak usage, `memory.events` (`oom_kill`) and `memory.pressure`. It survives a kill of the whole step. The relay worker also records the relay's exit code (`-9` for SIGKILL) as a `child_exit` event. Healthy viewers keep their planned observation window, so the silence after a relay dies counts against them. Without a measured cross-node clock bound the analyzer counts every newer picture and reports no ages; pass `--clocks-verified` only after recording one.

## What this shows and what it does not

- Shown: stock's memory grows with the number of distinct stalled subscriptions, at a measured rate, to GiB scale. Under a 2 GiB cgroup limit the kernel killed it in every run and all viewers, including healthy ones, lost service. Our relay (0006) completed every run under the same limit at about 1/25 of the limit, and returned stalled viewers to live media on their original subscriptions within about one media group.
- Not yet shown: the same comparison on separate hosts. Every result here shares one machine; PACE (`submit_memory_pair.sh`) or EC2 would separate the relay from load generation.
- Not supported: that our relay's total memory is bounded. Its budgets cover stored media only. 0005 leaked while viewers were stalled; 0006 removes that leak and held RSS flat in a 180 s probe, but connection, task and QUIC state still grow with the number of sessions.
- The limit is a cgroup memory limit, as a container platform or Slurm's `--mem` enforces, not the machine's physical RAM. The same arithmetic scales: at 2.76–3.26 MiB per stalled subscription, a 64 GiB stock relay is exhausted by roughly 20,000–24,000 stalled subscriptions.
- RSS includes allocator and QUIC state beyond media payload. Stock exposes no payload counter; our `moq_relay_stored_payload_bytes` covers our relay only.
- Viewers that stall together share pinned media, so the stagger matters. Real stalls arrive at independent times, which is the case modeled here.
- Each stalled viewer requests 16 tracks to reach GiB scale with 64 connections. A single-track audience would need 16 times as many stalled viewers for the same memory.
