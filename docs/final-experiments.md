# What sharing costs in our MoQT relay

Two subscribers watching the same group can read the same stored media. Two subscribers holding different groups keep different bytes alive. We wanted to know when that difference matters to viewers, and whether a relay can divide its outgoing bandwidth fairly while it protects its memory.

We tested these questions at two levels. A replay exercises the relay's actual subgroup and Object store with a fixed supply of memory. A separate publisher, relay and subscriber generator exchange real media over loopback QUIC. The replay lets us change only the available memory. The network runs tell us whether the controls still work when QUIC, stalled writes and the scheduler are involved. [Memory ownership diagram and source map](relay-memory.md)

## What changed in the relay

1. We kept byte-based deficit round robin (DRR) across sessions and the existing per-session forwarding allowances. The comparison scheduler, FIFO, shares the same application byte rate.
2. We added a global admission policy that reserves each Object's declared payload length before the relay reads its chunks. The original policy reserves the entire subgroup maximum up front. Both modes enforce the maximum size of each subgroup. The CLI selects the new policy with `--global-reservation object`.
3. We added gauges for current and peak payload bytes stored. If two readers hold the same Object, its received chunks enter the counter once. Declared bytes that have yet to arrive appear in the reservation counter. QUIC and kernel buffers have different owners.
4. A first multi-track network run uncovered a cancellation race. The relay ended one subscription with code 6. The media reset reached the receiver first, and closing an already-dropped media reader prevented the transport from reporting the control status. We fixed that case and added a regression test. In the six repeated tighter-cap runs, the other tracks could continue on the same connection. The failed pilot is kept outside the performance summaries. [Pilot diagnostics](../results/combined/2026-12-01/pilot.json)

## When memory alone limits delivery

We preallocated and touched either **64 or 128 MiB** in 64 KiB blocks. The Object store receives handles to those actual blocks. A block can be reused only after its last outstanding handle is released. In the backing-only control, there is no global reservation limit. Admission fails when the pool has too few free blocks for the incoming Object. The worker verifies that every block returns at the end.

The trace has 128 immediate and 128 delayed readers. Each pair follows one of 128 tracks for 24 publication rounds. Objects cycle through 64, 128, 256 and 64 KiB, with one Object per subgroup and a 512 KiB maximum. An immediate reader consumes the group as it arrives. A delayed reader holds it for eight rounds. We also ran the same readers against one shared track. Each cell ran three times in a fresh process, with randomized cell order. Counts below are identical across repeats. These are application reads. The replay has no sockets, compression or video decoder.

![Immediate and delayed reads completed with 64 and 128 MiB of real payload backing](figures/fixed-pool-delivery.png)

| Global admission and session policy | Available backing | Immediate reads | Delayed reads after drain | Why delivery stopped or continued |
| --- | ---: | ---: | ---: | --- |
| Backing only, unlimited session | 64 MiB | 1,536 / 3,072 | 1,536 / 3,072 | Occupied blocks prevented 1,536 admissions. |
| Backing only, unlimited session | 128 MiB | 3,072 / 3,072 | 3,072 / 3,072 | Doubling only the backing capacity removed every refusal. |
| Reserve per subgroup, unlimited session | 64 MiB | 384 / 3,072 | 384 / 3,072 | The reservation limit filled while stored payload peaked at 16 MiB. |
| Reserve per Object, unlimited session | 64 MiB | 1,536 / 3,072 | 1,536 / 3,072 | Admission used the whole 64 MiB and matched the physical control. |
| Reserve per Object, 2 MiB per session | 64 MiB | 3,072 / 3,072 | 0 / 3,072 | All 128 delayed subscriptions reached their allowance before their first scheduled read. Their queued readers were released. |

The session cap bought immediate readers another **1,536 completed reads**, at the cost of the delayed readers' service. With 128 MiB of backing, both cohorts already completed every read without session eviction. With a single shared track, unlimited readers completed every read with just **1 MiB of peak stored payload**. These controls show why subscriber count alone is a poor basis for predicting memory pressure.

The pool belongs to the benchmark. The production relay continues to use its normal allocator. The replay uses production admission and reader types. Its schedule and eviction response model subscription behavior. It establishes a finite payload-storage bottleneck without claiming that the host ran out of RAM. A companion 48-trial replay uses the regular heap and records process peak RSS alongside the store counters. RSS can exceed live payload substantially. [72 fixed-pool trials and per-round traces](../results/fixed-pool/2026-12-01/) · [48 heap trials](../results/storage/2026-12-01/)

## What changed over real QUIC

We ran on an Apple M2 Pro with 10 logical CPUs and 16 GiB RAM. The publisher produced four synthetic tracks at 30 Objects/s and roughly 4 Mbit/s per track. One connection subscribed to all four tracks. Three other connections subscribed to the first track, giving seven subscriptions and about **28 Mbit/s of requested payload**. All four clients read normally. At 12 Mbit/s, the relay had to choose which session to serve. Under a 32 Mbit/s limit it had enough bandwidth for everyone.

The table gives medians over three runs per cell. The 12 Mbit/s rows used the same binaries, 15-second runs, three-second warmup and workload. We changed the scheduler and the two caps. The 32 Mbit/s control used 12-second runs with the same three-second warmup. Within each budget setting, FIFO and DRR ran in seeded, shuffled order. Each number is measured across sessions. Timely goodput counts payload delivered within 150 ms of publication.

| Egress / session and global caps | Scheduler | Jain fairness | Total Mbit/s | Timely Mbit/s | Subscriptions ended per run |
| --- | --- | ---: | ---: | ---: | --- |
| 12 Mbit/s / 48 MiB each | FIFO | 0.6434 | 11.67 | 0 | 0, 0, 0 |
| 12 Mbit/s / 48 MiB each | DRR | 0.9996 | 11.67 | 0 | 0, 0, 0 |
| 12 Mbit/s / 16 MiB each | FIFO | 0.7053 | 11.71 | 0 | 1, 1, 1 |
| 12 Mbit/s / 16 MiB each | DRR | 0.9998 | 11.07 | 0 | 1, 2, 2 |
| 32 Mbit/s / 16 MiB each | FIFO | 0.6447 | 28.00 | 28.00 | 0, 0, 0 |
| 32 Mbit/s / 16 MiB each | DRR | 0.6447 | 27.98 | 27.98 | 0, 0, 0 |

**Bandwidth.** At 12 Mbit/s with room in memory, FIFO delivered about 6.67 Mbit/s to the four-track session and 1.67 Mbit/s to each one-track session. DRR delivered about 2.82–2.96 Mbit/s per session with the same median aggregate rate. At 32 Mbit/s the four-track subscriber got roughly four times as much because everyone could receive their full request. A lower fairness index there reflects unequal demand.

**Memory.** The 16 MiB cap filled in every overloaded run, with stored payload reaching 15.99 MiB. The relay recorded 7–24 global admission refusals per run. All session-level terminations affected tracks on the four-track connection. With 48 MiB caps, neither admission control refused work. Since both limits changed together, these network runs show what happens with the combined policy. The storage replay isolates the contributions of global admission and session eviction.

**Media timeliness.** Under sustained overload, DRR divided late bytes more evenly. Both schedulers delivered zero post-warmup goodput within 150 ms. The headroom control delivered about 28 Mbit/s within the deadline. Tight-cap DRR also had one run at 5.92 Mbit/s aggregate across the observation window, so a near-perfect fairness score can coexist with a poor delivery rate. We kept that run. The current project demonstrates resource isolation with a measurable service cost. The follow-up [live video experiments](live-under-overload.md) tested a different admission policy and measured per-track recovery during sustained overload.

[Matched 48 MiB raw runs](../results/combined/2026-12-01/matched/) · [Matched 16 MiB raw runs](../results/combined/2026-12-01/tight/) · [Headroom control](../results/combined/2026-12-01/headroom/) · [Earlier 12-second 48 MiB pilot matrix](../results/combined/2026-12-01/wide/)

## Reproducing the project

Use the repository's pinned Rust toolchain and submodule. Run these commands from the repository root. The build helper prints the manifest path for the matching client and relay.

```sh
git submodule update --init --recursive
python3 scripts/build_variant.py --patch patches/0004-measured-session-isolation.patch --build-client
variant=$(shasum -a 256 patches/0004-measured-session-isolation.patch | cut -c1-16)
source_dir=".local/relay-variants/$variant/source"
python3 scripts/run_storage_replay.py --source "$source_dir" --fixed-pool --out .local/my-fixed-pool
python3 scripts/run_storage_replay.py --source "$source_dir" --out .local/my-heap
```

For the network runs, set the three paths below from that same generated manifest. The two comparison commands use distinct output directories.

```sh
manifest=".local/relay-variants/$variant/clients/eb64932868054ba1/build.json"
relay=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["binary"])' "$manifest")
load=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["client_binary"])' "$manifest")
for cap in 16777216 50331648; do
  python3 scripts/isolation_experiment.py --suite combined --repeats 3 --duration 15 \
    --session-buffer-bytes "$cap" --global-buffer-bytes "$cap" \
    --relay-binary "$relay" --load-binary "$load" --variant-build-manifest "$manifest" \
    --out ".local/combined-$cap"
done
```

For the headroom control, use the 16 MiB caps, `--application-mbps 32 --duration 12` and a fresh output directory. Results include per-session bytes, P99 latency, timely goodput, publisher rate, sampled RSS and exported relay counters. Archived data also preserve the order and executable hashes. The earlier wide pilot predates the cancellation fix. The matched network matrices and heap trials use the fixed transport at commit `3937745`. Subsequent patch changes add the fixed-pool benchmark to the example executable. The fixed-pool environment file identifies its exact build.

### PACE ICE

The four worker roles are relay, publisher and two subscriber generators. Each generator owns a disjoint range of client IDs. Build both binaries on the cluster. Export absolute paths to their shared Linux build manifest and executables via `MOQT_BUILD_MANIFEST`, `MOQT_RELAY_BINARY` and `MOQT_LOAD_BINARY`. For the headroom control use `MOQT_CLIENTS=4`, `MOQT_STALL_CLIENTS=0`, `MOQT_TRACKS=4`, `MOQT_EXTRA_TRACK_CLIENTS=1`, `MOQT_SCHEDULER=drr`, `MOQT_APPLICATION_MBPS=32`, `MOQT_GLOBAL_RESERVATION=object`, `MOQT_MAX_GROUP_BYTES=524288`, and 16777216 for both `MOQT_SESSION_BUFFER_BYTES` and `MOQT_GLOBAL_BUFFER_BYTES`. Match the local receiver settings with `MOQT_RECEIVE_WINDOW=8388608`, `MOQT_STREAM_RECEIVE_WINDOW=2097152`, and `MOQT_MAX_UNI_STREAMS=64`. Use the site's allocation workflow and record clock synchronization before interpreting cross-machine latency. All four worker roles completed a nine-second local check using DRR, Object admission and four real QUIC sessions on the final build. The cluster allocation and cross-host clocks are unverified. [Saved four-worker check](../results/combined/2026-12-01/four-worker-local.json) [PACE setup and launcher](pace-ice.md)
