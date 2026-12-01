# Making the relay run out of memory

Report II feedback asked for an experiment where memory is the bottleneck, beyond toy examples, and whether the relay can actually run out of memory with realistic specs. This experiment does that. Viewers that stop reading at different moments make the stock relay grow by about 52 MiB each. Locally, 40 of them took stock to 2.1 GiB; under a 2 GiB limit on PACE that is the point where it should be killed, taking every viewer with it. Our relay served the same 40 viewers at 227 MiB with under 2 MiB of stored media, and returned each stalled viewer to live video within 82 ms.

## Why stock grows: 128 subgroups per stalled subscription

In the pinned stock relay, each downstream subscription runs one forwarding task per subgroup, up to `MAX_CONCURRENT_SUBGROUPS = 128` (`moq-transport/src/session/subscribed.rs:26,559`). Each task holds a reader that keeps its subgroup's media alive until the task finishes sending it. When a viewer stops reading, QUIC flow control blocks those tasks, so up to 128 subgroups stay pinned. After that, the forwarder stops pulling, and `SubgroupsReader::next` (`serve/subgroup.rs:172`) later hands it only the newest subgroup. Stock therefore never builds an unbounded backlog for one viewer.

Two consequences decide the workload:

- **Viewers who stall at the same moment share memory.** They pin the same 128 subgroups, which is why the planned PACE memory cases, where four viewers pause together, would top out at tens of MiB.
- **Viewers who stall at different moments pin separate windows.** With one picture per subgroup at 30 frames/s, 128 subgroups span 4.3 s. Viewers stalling more than 4.3 s apart pin disjoint media, so memory grows with the number of stalled subscriptions.

At 4 Mbit/s a 128-picture window is 2.03 MiB of payload per track. We measured about 3.2 MiB of relay RSS per stalled track subscription on macOS; allocation around the received chunks adds the rest. A viewer watching 16 tracks therefore costs stock about 52 MiB. 1,024 stalled subscriptions — 64 viewers × 16 tracks — need about 3.3 GiB.

Our relay with `skip` (patch 0005) resets a subgroup whose forwarding has taken longer than 145 ms and keeps the subscription, so a stalled viewer pins only the last few pictures per track. The 16 MiB global and per-session budgets bound the stored media it retains, though not every other allocation (see the results).

## Workload

`--stall-stagger S` makes stalled client *k* (global ID) connect *k × S* seconds late. Each stalled viewer requests every track, reads for `--stall-after` seconds, stops reading for `--stall-for` seconds, then resumes on the same subscription. Healthy viewers watch track 0 throughout. Joining one at a time keeps the offered load low: only one stalled viewer receives its 16-track bundle at any moment. `--stall-for` exceeds the join span, so every stalled viewer is paused at once before the first resumes.

Both relays use the same client binary and settings: 16 tracks at 4 Mbit/s and 30 frames/s, one independently decodable JPEG per subgroup (`fixtures/live-frames.bin`), 150 ms delivery timeout, 256 KiB/64 KiB receive windows and 64 incoming streams. Ours adds DRR with the application rate far above demand, object admission with a 32 KiB subgroup maximum, 16 MiB session and global budgets, and `skip` at 145 ms.

## Local results (Apple M2 Max, 32 GiB, no memory limit)

Forty stalled viewers each watched all 16 tracks and joined 5 s apart, so all 40 were paused together from 198 s until the first resumed at 203 s. Eight healthy viewers watched track 0 for the first 215 s. These are single exploratory runs executed in sequence on one host, not a randomized repeated matrix.

![Stock relay memory rises by one 128-picture window per stalled viewer to 2.1 GiB; ours rises to 227 MiB. Healthy viewers keep 30 fresh frames/s on both.](figures/relay-out-of-memory-local.png)

| 40 stalled 16-track viewers, 8 healthy | Stock | Ours (`skip`) |
| --- | ---: | ---: |
| Relay RSS at start → peak | 24 → **2,099 MiB** | 24 → **227 MiB** |
| RSS growth per stalled viewer | 51.9 MiB | 5.1 MiB |
| Peak stored media (our counter; stock has none) | — | 1.5 MiB |
| Healthy viewers: lowest fresh frames/s, longest gap | 30.0, 165 ms | 30.0, 48 ms |
| Stalled viewers back to fresh media after resuming | 40/40, median 339 ms, worst 421 ms | 40/40, median 42 ms, worst 82 ms |
| Client errors, ended subscriptions | 0, 0 | 0, 0 |

Stock's growth tracks the model: 640 stalled subscriptions × 128 pictures × 16,666 bytes is 1,302 MiB of pinned payload, and RSS grew 2,075 MiB. Stock never returns the memory: RSS stays at its peak after every viewer resumes. The subscriber generator peaked at 103 MiB, so on PACE a per-node limit binds the relay, not the viewers' host.

Smaller smoke runs with four stalled viewers ([archive](../results/memory/2026-12-01/exploratory/)) compared the two 0005 actions. `latest` held stored media to 0.3 MiB but gave each 16-track viewer only about 3 fresh frames/s per track while it was reading normally, because a session's one forwarding permit waits for each stream's acknowledgment. `skip` delivered 30 frames/s per track and recovered paused viewers in at most 35 ms, so the comparison uses `skip`.

**Our relay's memory is not fully bounded.** Its stored media stayed at 0.25–0.76 MiB throughout, yet RSS rose about 4 MiB per stalled viewer while viewers were paused and did not fall afterwards. A run with a 16 KiB stream window raised the growth to 6.3 MiB per viewer, so it is not simply QUIC send buffers filling their stream credit. RSS kept rising for about 100 s after the stalled count peaked, which points to per-expired-subgroup transport state or allocator retention outside the media budgets. A heap profile is needed to name it. At 5 MiB per stalled 16-track viewer, ours would reach a 2 GiB limit after roughly 400 such viewers, against about 39 for stock.

[Raw runs](../results/memory/2026-12-01/exploratory/) · reproduce with `scripts/run_memory_matrix.py --build-manifest BUILD_JSON --stock-relay STOCK_BINARY`, which repeats this workload in shuffled order and archives with `scripts/archive_results.py`.

## Running it on PACE ICE

Build as in [the PACE guide](pace-ice.md#2-build-stock-our-0005-relay-and-the-shared-workload-binary) from this branch so the load client supports `--stall-stagger`. Then:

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

- Supported locally: stock's memory grows with the number of distinct stalled subscriptions, at a measured rate, to GiB scale. Our relay bounds stored media and grows about a tenth as fast, while returning stalled viewers to live media on their original subscriptions.
- Pending PACE: that a configured relay limit kills stock and every viewer loses service, while ours stays under the same limit.
- Not supported: that our relay's total memory is bounded. Its budgets cover stored media only; the residual growth above is unexplained.
- The limit is a Slurm per-node allocation, not the machine's physical RAM. The same arithmetic scales: a 64 GiB relay holds about 20,000 stalled subscriptions on stock.
- RSS includes allocator and QUIC state beyond media payload. Stock exposes no payload counter; our `moq_relay_stored_payload_bytes` covers our relay only.
- Viewers that stall together share pinned media, so the stagger matters. Real stalls arrive at independent times, which is the case modeled here.
- Each stalled viewer requests 16 tracks to reach GiB scale with 64 connections. A single-track audience would need 16 times as many stalled viewers for the same memory.
