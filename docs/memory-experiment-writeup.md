# Stalled viewers can run a MoQT relay out of memory: results write-up

This is the source document for the final paper and slides on the relay memory experiment, prepared December 2, 2026. Every number below traces to an archived run listed in [`results/memory/2026-12-01/all-runs.csv`](../results/memory/2026-12-01/all-runs.csv) (one row per run, 30 runs). Ranges are across repeated runs; "median" is the median of per-run values. How to run everything is in [the experiment guide](relay-out-of-memory.md), and the multi-machine follow-up is in [the EC2 handoff](ec2-handoff.md).

## Key findings

1. **The stock relay runs out of memory when viewers stop reading at different times.** With the relay limited to 2 GiB, 64 viewers each stalling on 16 tracks, 5 s apart, drove stock into the limit. The kernel killed it in **3 of 3 runs**, at 230–231 s, with 46 viewers stalled.
2. **When stock dies, every viewer loses video, not only the stalled ones.** The eight healthy viewers received 29.6–29.9 fresh frames/s until the kill and nothing for the remaining 117–118 s.
3. **Our relay (patch 0006) survives the same workload under the same limit in 3 of 3 runs,** peaking at 80–82 MiB, about 1/25 of the limit. Healthy viewers kept 30 fresh frames/s, and all 64 stalled viewers returned to live video on their original subscriptions.
4. **The cause is per-subscription retention, not subscriber count.** Stock lets each subscription hold up to 128 subgroups in flight. Viewers that stall together share those subgroups; viewers that stall apart pin separate ones. Each stalled 16-track viewer cost stock 44–52 MiB.
5. **We found and fixed a memory leak in our own relay.** Patch 0005 grew about 45 KiB/s per stalled viewer outside its media budgets because of a waker-deduplication bug in the transport's watch state. Patch 0006 fixes it: a constant 3-minute stall held 33 MiB flat instead of climbing from 37 to 96 MiB.
6. **Trade-offs remain.** Our relay returns a stalled viewer to live within about one media group (1 s here), which is not always faster than stock. Its `latest` mode limits a 16-track viewer to about 3 frames/s per track, so the experiments use `skip`.

## The question

Report II feedback: *"I'd like to see experiments where memory actually becomes a bottleneck (beyond toy examples). Your report mentions that with 1000 clients memory consumption can go into the GBs. Can you create a setting where the relay runs out of memory (assuming its specs are realistic)?"*

The earlier PACE plan paused four viewers at the same moment. As explained below, simultaneous pauses share memory and plateau at tens of MiB, so that plan could not answer the question.

## Mechanism: why stock grows, and why the stagger matters

- **128 subgroups per subscription.** In the pinned stock relay (`3b2b584`), each downstream subscription runs one forwarding task per subgroup, up to `MAX_CONCURRENT_SUBGROUPS = 128` (`moq-transport/src/session/subscribed.rs`). Each task holds a reader that keeps its subgroup's media alive. When a viewer stops reading, QUIC flow control blocks the tasks and up to 128 subgroups stay pinned. After that the forwarder stops pulling; `SubgroupsReader::next` later returns only the newest subgroup, so one viewer's backlog is bounded.
- **Shared vs separate windows.** Viewers that stall at the same moment pin the same 128 subgroups, so memory is shared. Viewers that stall at different moments pin disjoint windows. With one picture per subgroup at 30 frames/s, a window spans 4.3 s, so viewers stalling ≥4.3 s apart add memory linearly.
- **Size of a window.** At 4 Mbit/s a picture is 16,666 bytes, so a window is 2.03 MiB of payload per track. Measured relay RSS per stalled track subscription was **3.26 MiB on macOS and 2.76 MiB on Linux**; allocation around received chunks adds the rest.
- **What our relay does instead.** With `skip`, a subgroup whose forwarding takes longer than 145 ms is reset and the subscription continues with newer media, so a stalled viewer pins only a few pictures per track. A 16 MiB global and 16 MiB per-session budget bound stored media.
- **Scaling.** 1,024 stalled subscriptions (64 viewers × 16 tracks) need about 2.8–3.3 GiB on stock. At 2.76–3.26 MiB per stalled subscription, a 64 GiB relay is exhausted by roughly 20,000–24,000 stalled subscriptions. Subscriber count alone does not predict memory; the number of distinct stalled windows does.

## Method

**Relays.** *Stock:* the pinned Cloudflare `moq-rs` draft-16 relay, unmodified. *Ours:* cumulative patch **0006** (`87ba8c36d1d9b8f7`) — patch 0005 (`861b67025c8bb5da`: DRR across sessions, Object-level global admission, per-session budgets, `skip`/`latest` subgroup expiry) plus the leak fix. Ours runs DRR with an application rate (2,048 Mbit/s) far above demand so bandwidth never binds, 16 MiB session and global budgets, object reservation with a 32 KiB subgroup maximum, and `skip` at 145 ms. One load client (source `8ae3eb23caa01fb8`) is used for both relays.

**Workload.** One publisher sends 16 tracks at 4 Mbit/s and 30 frames/s. Each picture is an independently decodable JPEG padded to 16,666 bytes, one picture per subgroup, 30 pictures per group. Viewers advertise 256 KiB connection and 64 KiB stream receive windows and 64 incoming streams, and request a 150 ms delivery timeout.

| | Docker (headline) | macOS matrices |
| --- | --- | --- |
| Stalled viewers (all 16 tracks) | 64, joining 5 s apart | 40, joining 5 s apart |
| Each stalled viewer | reads 3 s, stops reading 330 s, reads 15 s | reads 3 s, stops 210 s, reads 12 s |
| All stalled at once | 318–333 s | 198–213 s |
| Healthy viewers (track 0) | 8, watching 348 s | 8, watching 225 s |
| Relay memory limit | 2 GiB cgroup, no swap (and an unlimited calibration) | none |
| Repeats | 3 per relay, order alternated | 3 per relay, seeded shuffle |

A stalled viewer stops polling its MoQT session while QUIC keeps acknowledging and sending keep-alives, so flow control pushes back on the relay and the connection stays open.

**Environments.** *macOS:* Apple M2 Max, 12 CPUs, 32 GiB, macOS 26.6.2; all processes on one host. *Docker:* Docker Desktop 27.5.1 Linux VM (kernel 6.12.5) on the same Mac, 12 CPUs and 11.7 GiB. One container per run runs all four worker roles from the PACE launcher; only the relay worker and the relay sit in a cgroup with `memory.max` and `memory.swap.max = 0`. The publisher and viewer generators share an unlimited sibling and peaked at 10 MiB and 64–88 MiB.

**Measurements.**
- *Fresh frame:* a verified picture that advances its track's sequence and arrives within 150 ms of publication. All processes share one clock in both environments.
- *Longest gap:* the longest interval without a fresh frame for a viewer, including both edges of its planned observation window, so silence after a relay dies counts.
- *Recovery:* for a stalled viewer, the time from resuming to the first fresh frame published after resuming, taken as the slowest of its 16 tracks.
- *Relay memory:* sampled process RSS (1 s in the worker, 0.25 s locally), cgroup usage, `memory.events` (`oom_kill`) and `memory.pressure`. Our relay also exports stored media bytes (`moq_relay_stored_payload_bytes`); stock exposes no equivalent.

## Results

### R1. Under a 2 GiB limit the stock relay is killed; ours is not

![Stock's memory climbs into the 2 GiB limit and the kernel kills it at 231 s; healthy viewers' fresh frames drop from 30/s to zero. Our relay stays near 80 MiB and keeps 30 fresh frames/s.](figures/relay-out-of-memory-docker.png)

| Docker, relay limited to 2 GiB, 3 runs each | Stock | Ours (0006) |
| --- | ---: | ---: |
| Outcome | **OOM-killed 3/3** (exit −9, one `oom_kill` each) | **Completed 3/3** |
| Killed at | 231.2, 231.4, 230.1 s, with 46 viewers stalled each time | — |
| Peak relay RSS | 2,033–2,039 MiB | 80.3–82.1 MiB |
| Healthy viewers: fresh frames/s in the minute before stock died | 29.6–29.9 | 30.0 throughout |
| Healthy viewers: longest gap | 117–119 s (the rest of the run) | 50–66 ms |
| Stalled viewers back to fresh media | none (relay gone before any resumed) | 64/64; median 594–634 ms, slowest 605–642 ms |
| Client errors / ended subscriptions | — | 0 / 0 |

The calibration predicted the kill point: stock's measured growth reaches 2 GiB after about 46 stalled viewers, around 230 s. A forced check at 128 MiB gave the same contrast in seconds (stock killed at 15.5 s with 3 viewers stalled; ours completed at a 23 MiB peak), and the same check passed with each role in its own container on a Docker network.

### R2. Without a limit: stock needs 2.8 GiB, ours 82 MiB

Same Docker workload, no limit, one run each. **Stock peaked at 2,849 MiB (44.2 MiB per stalled viewer); ours at 81.8 MiB (1.0 MiB per stalled viewer).** Both completed with 64/64 stalled viewers recovered and healthy viewers at 30 fresh frames/s (longest gaps 166 and 54 ms).

### R3. GiB scale on macOS across three relays

![Stock rises by one 128-picture window per stalled viewer to 2.1 GiB; 0005 rises to about 230 MiB; 0006 stays near 68 MiB.](figures/relay-out-of-memory-local.png)

| 40 stalled 16-track viewers, 3 runs each, median (range) | Stock | Ours, 0005 | Ours, 0006 |
| --- | ---: | ---: | ---: |
| Peak relay RSS | 2,112 MiB (2,104–2,122) | 231 MiB (227–231) | **67.5 MiB (67.0–67.6)** |
| Growth per stalled viewer | 52.2 MiB | 5.2 MiB | 1.1 MiB |
| Peak stored media | — | 1.5 MiB | 1.3 MiB |
| Healthy viewers: lowest fresh frames/s | 30.0 | 30.0 | 30.0 |
| Healthy viewers: longest gap | 171 ms (144–2,201†) | 49 ms (46–50) | 49 ms (44–50) |
| Stalled viewers: median recovery | 344 ms | 32 ms | 29 ms |
| Stalled viewers: slowest recovery | 381 ms (379–2,188) | 51 ms (50–80) | 47 ms (33–54) |

Stock figures are from the stock-vs-0006 matrix; the stock-vs-0005 matrix's stock runs agree (2,112–2,122 MiB). † One stock run had two host-wide stalls at 142 s and 161 s — the runner's sampler froze for 3.3 s and 2.1 s and the publisher paused — which caused the 2.2 s healthy-viewer gap; the run is kept. Its 2.2 s slowest recovery is a relay result: at 223 s stock sent the resuming viewer 210-second-old pinned pictures for 2.2 s before a fresh one.

![Peak relay memory by condition: stock 2,038 MiB and OOM-killed under the 2 GiB limit, 2,849 MiB without a limit, 2,112 MiB on macOS; ours 68–82 MiB everywhere; 0005 231 MiB.](figures/memory-summary.png)

### R4. A leak in our relay, found and fixed

![During a constant 180 s stall of eight 16-track viewers, 0005's memory climbs from 37 to 96 MiB in steps while 0006 stays at 33 MiB.](figures/memory-leak-0005-vs-0006.png)

- **Symptom.** 0005 kept stored media under 2 MiB, yet its RSS grew about 5 MiB per stalled viewer and never fell. Holding eight stalled viewers constant for 180 s, RSS climbed linearly from 37 to 96 MiB (359 KiB/s, about 45 KiB/s per stalled viewer, roughly 96 bytes per expired picture per subscription) and stopped when they resumed. At that rate 64 stalled viewers would add 2 GiB in about 12 minutes, so our relay would eventually have run out of memory too.
- **Ruled out.** A 16 KiB stream window increased the growth (6.3 vs 3.2 MiB per viewer), so it was not QUIC send buffers.
- **Cause.** Heap snapshots a minute apart showed 128 allocations, one per stalled subscription, doubling in place (the steps in the figure). Their stacks ran through `Vec::push` in `moq_transport::watch::state::StateChanged::poll`, reached from the forwarder's `closed()` future. The watch state deduplicated waiting tasks with `Waker::will_wake`, which also compares vtable addresses; a generic waker vtable duplicated across codegen units made a stored clone never match the executor's waker, so every poll appended an entry. The list drains only on a state change, which a stalled subscription under `skip` never makes. Stock carries the same upstream code but rarely triggers it, because its forwarder goes quiet once 128 tasks are blocked.
- **Fix (patch 0006).** A non-null waker data pointer identifies the task. Three new unit tests reproduce the growth (1,000 entries instead of 1) and fail without the fix; all 432 `moq-transport` tests and clippy pass. 0006 held 33.2–33.3 MiB through the same stall and cut the 40-viewer peak from 231 to 67.5 MiB.

### R5. `latest` vs `skip`

In four-viewer smoke runs, 0005's `latest` mode held stored media to 0.3 MiB but gave each 16-track viewer only **2.9–3.2 fresh frames/s per track while it was reading normally**: a session's single forwarding permit waits for each stream's acknowledgment. `skip` delivered 30 frames/s per track. All results above use `skip`; this agrees with Sanat's independent observation.

### R6. Recovery timing is bounded by the media group

Our relay resumes a stalled viewer at a fresh media group. In Docker, every viewer's recovery equalled its wait for the next one-second group start plus 14–30 ms, and because joins were exactly 5 s apart, all viewers resumed at the same point in the cycle and took about 600 ms. On macOS the same relay recovered within the current group (median 37 ms). Stock does not wait for a group, but first sends the resuming viewer its pinned stale pictures: median 290 ms in Docker and 318–344 ms on macOS, once 2.2 s. **Claim: ours returns viewers to live within about one group; it is not uniformly faster than stock.** Allowing `skip` to resume at a later independent subgroup within the same group, as `latest` already does, would remove most of the wait.

### R7. Stock's resume burst disturbs healthy viewers

In every stock run of the stock-vs-0005 matrix, healthy viewers' longest gap fell at exactly 218 s, the moment the second stalled viewer resumed and stock began sending it 2,048 pinned, stale pictures. Our relay showed no such spike (longest healthy gaps 44–66 ms in every run).

## Problems found along the way

| Problem | Effect | Resolution |
| --- | --- | --- |
| Simultaneous pauses share memory | The planned PACE memory cases could not reach GiB scale | `--stall-stagger`: stalled viewer k joins k × S seconds late |
| Waker list growth in the transport (0005) | Our relay leaked ~45 KiB/s per stalled viewer | Patch 0006 with regression tests |
| Worker hashed the 268 MB relay binary in one read | Under a tight limit it killed the relay worker before the relay started; added a 270 MiB spike on limited relay nodes | Streaming hash in `ice_worker.py` |
| ICE analyzer rejects failed runs | A killed relay — the result we needed — could not be analyzed | `memory_pressure.py` keeps planned windows and counts silence |
| Node-local logs lost on an OOM kill | No evidence of the failure | `memory.jsonl` written straight to shared storage every second, plus the relay's exit code |
| One host stall in a stock run | A 2.2 s healthy gap unrelated to the relay | Detected from the runner's sampler and the publisher; run kept and annotated |

## Limitations

- **One machine.** In every run the relay shared CPU with the publisher and viewers; the Docker VM is a single host. The [EC2 handoff](ec2-handoff.md) separates them.
- **A cgroup limit, not physical RAM.** This matches how containerized relays are limited, but it is a configured limit. The EC2 handoff includes a small-instance option where the machine's RAM is the limit.
- **Synthetic but decodable video.** A repeating JPEG test pattern with one independent picture per subgroup. Inter-frame codecs would need larger subgroups (one per GOP), which change both the 128-subgroup window and `skip`'s join points.
- **Workload shape.** GiB scale with 64 connections comes from 16 tracks per stalled viewer; a single-track audience needs 16 times as many stalled viewers for the same memory. Stalls start at regular 5 s intervals; real stalls are irregular, which would spread recovery times.
- **Bounded media, not bounded memory.** Our budgets bound stored media. Connection, task and QUIC state still grow with sessions (about 1 MiB per stalled 16-track viewer for 0006).
- **Small repeat counts.** Three runs per condition establish consistency here, not statistical significance or generality.
- **Single-run calibration.** The unlimited Docker calibration ran once per relay; the macOS matrices repeat the unlimited case three times.

## Figures

| File | Caption | Use |
| --- | --- | --- |
| [`relay-out-of-memory-docker.png`](figures/relay-out-of-memory-docker.png) | Relay limited to 2 GiB: stock's memory climbs with the stalled-viewer count until the kernel kills it at 231 s and healthy viewers' fresh frames fall to zero; ours stays near 80 MiB at 30 frames/s. | Headline result |
| [`memory-summary.png`](figures/memory-summary.png) | Peak relay memory by condition (median of runs), with OOM outcomes. | Results overview |
| [`relay-out-of-memory-local.png`](figures/relay-out-of-memory-local.png) | No limit, 40 stalled viewers: stock 2.1 GiB, 0005 231 MiB, 0006 68 MiB. | Scaling and the leak at full size |
| [`memory-leak-0005-vs-0006.png`](figures/memory-leak-0005-vs-0006.png) | A constant stall: 0005 grows in steps as the waker list doubles; 0006 stays flat. Stored media is 0.25 MiB in both. | Debugging story |
| [`relay-ownership.svg`](figures/relay-ownership.svg), [`stock-vs-modified-relay.png`](figures/stock-vs-modified-relay.png) | Where the relay keeps media, and how ours differs. | Mechanism |

## Suggested slide outline

1. **The question.** The professor's request, and why simultaneous pauses could not answer it.
2. **How a stalled viewer pins memory.** 128 subgroups per subscription; shared vs staggered windows; 2.8–3.3 MiB per stalled track subscription. (Ownership diagram.)
3. **Setup.** Workload, schedule, the two relays, the 2 GiB cgroup limit on the relay alone.
4. **Headline.** The Docker figure and the R1 table: killed 3/3 vs completed 3/3, healthy viewers losing two minutes of video.
5. **Scale.** The summary figure: 2.1–2.8 GiB vs 68–82 MiB.
6. **We found a leak in our own relay.** Leak figure, root cause, the one-line class of fix, tests.
7. **Trade-offs.** Recovery within one group; `latest` vs `skip`; stock's resume burst.
8. **Limitations and next step.** One host; EC2 handoff ready.

## Mapping to the paper

- **Method:** Mechanism, Method (relays, workload table, environments, measurements).
- **Evaluation:** R1 (central result), R2–R3 (scale), R5–R7 (behaviour and trade-offs).
- **Implementation / discussion:** R4 (the leak and 0006), problems found along the way.
- **Limitations and future work:** Limitations; EC2; resuming `skip` within a group; per-session state beyond media budgets.

## Reproducing and data

- **Docker:** `docker build -f docker/Dockerfile -t moqt-memory .`, then `scripts/docker_memory_pair.sh calib 1 max` and `scripts/docker_memory_pair.sh oom R 2G` for R = 1, 2, 3.
- **macOS:** `scripts/run_memory_matrix.py --build-manifest BUILD_JSON --stock-relay STOCK_BINARY --repeats 3`.
- **Separate machines:** [EC2 handoff](ec2-handoff.md), using `scripts/multihost_memory_run.py`.
- **Analysis and figures:** `scripts/memory_pressure.py RUN... --clocks-verified`, `scripts/summarize_memory_results.py`, `scripts/plot_memory_pressure.py`, `scripts/plot_memory_summary.py`.

| Archive under `results/memory/2026-12-01/` | Runs | Contents |
| --- | ---: | --- |
| `docker/` | 10 | Forced 128 MiB check, calibration pair, three 2 GiB pairs (failed stock runs included) |
| `matrix-0006/` | 6 | macOS, stock vs 0006, 40 stalled viewers |
| `matrix/` | 6 | macOS, stock vs 0005, 40 stalled viewers |
| `leak-probe/` | 2 | Constant 180 s stall, 0005 vs 0006 |
| `exploratory/` | 6 | First stock/0005 smoke runs, `latest` vs `skip`, 16 KiB window, first 40-viewer pair |
| `all-runs.csv`, `all-runs.json` | 30 | One row per run: outcome, kill time, peak RSS, growth per stalled viewer, stored media, healthy-viewer frames and gaps, recovery |

Each run keeps its manifest or launcher record with binary hashes, per-frame viewer events, relay process and cgroup samples, Prometheus snapshots and logs. TLS private keys are never archived.
