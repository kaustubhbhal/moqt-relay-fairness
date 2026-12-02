# MoQT relay fairness team handoff

> **Update, December 2, 2026 (Rudra).** The Report II memory request now has a result: with the relay limited to 2 GiB, staggered stalled viewers got the stock relay OOM-killed in 3/3 runs while ours (new patch 0006) held 80 MiB. See the [results write-up](memory-experiment-writeup.md), the [experiment guide](relay-out-of-memory.md) and the [EC2 handoff](ec2-handoff.md) for repeating it on separate machines. Patch 0006 also fixes a memory leak in 0005 that affected stalled viewers under `skip`. Sections 10–11 below predate these results.

Prepared December 1, 2026 for a Group 16 teammate taking over implementation, experiments, or the final write-up. The project state described here is commit `a9bd92bf2531e6db4a06abb4fe1d7a68dff3ebca` on `codex/local-testbed`, which was also the remote branch head when this handoff was prepared. The measurements were collected November 10, 2026, with some UTC timestamps extending into November 11. No new performance experiments were run for this handoff.

We have working first versions of **per-session DRR bandwidth scheduling** and **fixed retained-payload budgets**, with separate local experiments supporting each. We do not yet have an evaluated combined policy that both isolates resources and keeps overloaded or temporarily stalled subscribers receiving useful live media. That is the central unfinished part of the project.

The new Report II feedback makes two deliverables the immediate priority: an actual relay memory/queue ownership diagram and an experiment where memory becomes a measured bottleneck. Section 10 turns that feedback into a concrete plan and corrects the misleading interpretation of the 1,000-client reservation calculation.

The most useful starting point is the [20-run isolation dataset](../results/isolation/2026-11-10/README.md). The earlier baseline, timeout, and recovery experiments explain why we made particular choices, but they are different experiments and should not be mixed into the current comparison.

### Reading guide

- [Goal and status](#1-what-we-originally-set-out-to-do), [code map](#3-where-the-code-lives-and-how-versions-work), and [experiment history](#5-the-experiments-we-completed-and-why)
- [DRR internals](#6-how-the-drr-implementation-works) and [memory ownership and bounds](#7-how-memory-ownership-and-enforcement-actually-work)
- [Current numerical results](#8-the-current-results-and-their-interpretation) and [measurement definitions](#9-how-to-read-the-measurements-without-overstating-them)
- [Instructor feedback and the memory-pressure plan](#10-report-ii-feedback-changes-the-next-milestone), followed by [remaining weaknesses](#11-remaining-weaknesses-beyond-the-instructors-two-priorities)
- [Local reproduction](#12-reproducing-the-current-local-results), [PACE procedure](#13-pace-ice-preparation-and-what-has-not-been-verified), [tests](#14-tests-and-implementation-checks), and [development workflow](#15-how-to-make-changes-without-losing-reproducibility)
- [First-day checklist](#16-suggested-first-day-for-the-next-teammate), [claim boundaries](#17-claims-we-can-and-cannot-make), and [documentation corrections](#18-documentation-cleanup-to-carry-into-the-final-report)

## 1. What we originally set out to do

A MoQT relay receives media from publishers and forwards it to many subscribers. Each subscriber has a separate QUIC connection, but those connections share the relay's CPU, memory, and outgoing bandwidth. A connection's own flow control does not decide how all connections should divide those shared resources.

Report I focused on two problems:

1. A subscriber requesting many tracks can get more opportunities to send than a subscriber requesting one track. We wanted fair bandwidth allocation across **sessions**, with track priorities operating inside each session's share.
2. A slow subscriber can keep old media alive after healthy subscribers have finished with it. We wanted per-session buffering limits and a global application-memory limit, without unnecessarily disrupting unrelated subscribers or losing the benefits of shared media.

The proposed design was DRR across sessions, fixed byte and lag limits first, and eventually dynamic limits based on recent acknowledged delivery. We also proposed checking upstream subscription sharing and moving the experiments to PACE ICE.

Our reports used three closely related research threads: PicNIC as motivation for managing multiple shared resources, the DRR paper as the source of our scheduling approach, and the initial MoQ testing paper as background for experimental media transport. We have not reproduced PicNIC or implemented its receiver-driven congestion-control system. The paper links and discussion remain in PR1/PR2; our contribution is the scoped relay integration and its evaluation.

Our scope is resource isolation across subscriber sessions. We have not implemented fairness across authenticated users, protection against one user opening many sessions, CPU isolation, a complete denial-of-service defense, or a video player.

The instructor's feedback added two concrete requirements: explain the hardware and load-generation setup, and show which memory is shared versus per connection. The memory figure also needed to explain the magnitude of the problem, so that the number of clients in the experiment had a reason behind it. Those requirements led to the ownership audit, reservation counters, memory diagram, and explicit PACE launch configuration.

Relevant project documents:

- [Progress Report I](https://docs.google.com/document/d/1Qqx01bRFWf-3pCwxhA11TfAG4rYBFYtLI2R6RfSmKmo/edit)
- [Live Progress Report II](https://docs.google.com/document/d/18JegpLUJLY1khw4YcSTofFiQswS9sJ7d1gzddcGOKhc/edit)
- [Repository PR2 snapshot](progress-report-2.md) and [PDF snapshot](../output/pdf/progress-report-2-group-16.pdf)
- [Implemented isolation controls](session-isolation.md)
- [Original memory ownership audit](memory-isolation-audit.md), whose older sections describe the pre-budget relay

The live Google Doc can contain teammates' edits newer than the repository snapshot. Do not replace it wholesale from Markdown without checking those edits.

## 2. The current status in one table

| Item | What exists | What remains missing |
| --- | --- | --- |
| Real transport testbed | Rust publisher and subscribers using native QUIC/TLS and the actual relay | Distributed cluster measurements and realistic network impairment |
| Shared downstream media | One published track can feed multiple downstream subscriptions | Measured upstream SUBSCRIBE deduplication across relay hops |
| Multi-track workload | Several tracks on one actual QUIC session; analysis sums tracks per session | Broader track counts, variable-size bursts, mixed priorities |
| DRR | Relay-owned byte scheduling, shared per-session credits, blocked-write handling | Evaluation with memory limits enabled, scale and CPU-overhead analysis |
| Fixed session memory control | Conservative payload reservations shared across all subscriptions on a session | Exact allocated-byte accounting, total connection-memory limits, gentle recovery |
| Global payload control | Shared subgroup admission reservations and rejection | A real-QUIC global-exhaustion experiment and analysis of its impact on healthy clients |
| Subscription eviction | TOO_FAR_BEHIND on forwarding admission failure | Avoiding unnecessary termination during temporary stalls |
| Timeout and skip policies | Earlier experiments can drop stale subgroup work and retain a subscription | Integration with DRR and byte-budget enforcement |
| Dynamic budgets | Proposed only | ACK-derived delivery estimator, update rule, implementation, evaluation |
| Live-edge lag threshold | Proposed only | Explicit lag measurement and lag-based policy; the old forwarding timer is different |
| PACE | Four-node scripts, policy configuration, binary verification, merged analysis, local worker check | Actual ICE allocation, Linux build and execution, measured hardware/network/clocks |
| Media realism | Timestamped synthetic Objects with verifiable contents | Encoded-video replay, keyframe/dependency handling, playback quality |

## 3. Where the code lives and how versions work

Repository: [kaustubhbhal/moqt-relay-fairness](https://github.com/kaustubhbhal/moqt-relay-fairness/tree/codex/local-testbed). Use the `codex/local-testbed` branch. The folder on the original machine is `/Users/kaustubhbhal/cs4251/moqt-relay-fairness`; teammates do not need that path.

The upstream relay is pinned as the `vendor/moq-rs` submodule at:

```text
3b2b584b47e4a18f3a6bf48dc9a665c736743443
```

This is the draft-16 implementation used in our experiments. Do not update to a newer upstream commit and compare the result with our old baseline as if only our policy changed.

Our relay modifications are **cumulative patches**, not edits committed inside the vendor checkout:

| Patch | Purpose |
| --- | --- |
| [0001](../patches/0001-egress-cap-and-subgroup-timeout.patch) | Shared UDP egress cap and optional subgroup forwarding timeout that terminates a subscription |
| [0002](../patches/0002-same-subscription-recovery.patch) | Includes 0001 plus same-subscription skip/recovery and typed receiver reset handling |
| [0003](../patches/0003-session-isolation.patch) | Includes the earlier work plus session DRR, application-byte limiting, and fixed payload budgets |

**Apply exactly one patch to a clean checkout of the pinned upstream commit. Do not apply 0001, then 0002, then 0003.** For current work, select 0003 explicitly. `build_variant.py` still defaults to 0001 if `--patch` is omitted.

[`scripts/build_variant.py`](../scripts/build_variant.py) creates a separate source tree under `.local/relay-variants/<patch-hash-prefix>/source`, checks that its Git diff exactly matches the selected patch, and builds a release relay. With `--build-client`, it also creates a matching load-client source tree linked against the patched transport. It records source and executable hashes in `build.json`.

The `live-resync` Cargo feature is intended for that generated patched client. Building the root client with this feature against the unchanged vendor library is not supported. The helper runs the matching client tests and builds it for you.

The recorded isolation patch hash is:

```text
86c3e297565ee155b05bc8b02b2799806b07c3b75b61377089c8ac6eefdc1da1
```

The [archived build manifest](../results/isolation/2026-11-10/build.json) also records the relay and client executable hashes. A new Linux build will have different executable hashes from the original Mac build. Compare runs built together on the same platform using their new manifest; do not try to force Linux binaries to match a Mac executable hash.

### Source map

Paths beginning with `moq-relay-ietf/` or `moq-transport/` below refer to files inside the patched upstream source tree. Their changes are stored in 0003, not as ordinary root-repository source files.

| File | Responsibility |
| --- | --- |
| [`src/main.rs`](../src/main.rs) | Synthetic publisher, independent client sessions, multiple tracks, pause behavior, payload verification, measurement events |
| `moq-relay-ietf/src/scheduler.rs` | Shared application token bucket, FIFO/DRR selection, credits, write readiness, scheduler tests |
| `moq-relay-ietf/src/resources.rs` | Policy configuration, one budget/policy per session, global budget, metrics observers |
| `moq-relay-ietf/src/producer.rs` | Attach resources to a downstream session, reserve subscription cache slots, reject unsupported request paths |
| `moq-relay-ietf/src/relay.rs` | Wire resource controls into relay connections and enforce standalone scope |
| `moq-relay-ietf/src/bin/moq-relay-ietf/main.rs` | CLI flags, validation, rate conversion, relay setup |
| `moq-transport/src/session/write_policy.rs` | Generic transport write-policy interface; no relay-specific scheduling algorithm |
| `moq-transport/src/session/writer.rs` | Apply that interface to actual subgroup stream writes |
| `moq-transport/src/session/subscribed.rs` | Forwarding task lifetime, priority attachment, session group reservations, timeout/skip integration |
| `moq-transport/src/serve/budget.rs` | Atomic byte reservation, rejection, high-water counters, automatic release |
| `moq-transport/src/serve/subgroup.rs` | Subgroup size enforcement and global reservation lifetime through Object readers |
| `moq-transport/src/session/subscriber.rs` | Configure inbound payload bounds and preserve reset/error distinctions |
| `moq-relay-ietf/src/egress.rs` | Earlier UDP cap; distinct from the new application scheduler |
| [`scripts/run_local.py`](../scripts/run_local.py) | Process orchestration, TLS, configuration, readiness, sampling, failure checks |
| [`scripts/isolation_experiment.py`](../scripts/isolation_experiment.py) | Current repeated comparisons and per-session analysis |
| [`scripts/analyze.py`](../scripts/analyze.py), [`scripts/analyze_recovery.py`](../scripts/analyze_recovery.py) | Earlier phase/cohort and sustained-recovery analysis |
| [`scripts/ice.slurm`](../scripts/ice.slurm), [`scripts/ice_worker.py`](../scripts/ice_worker.py) | PACE allocation and four worker roles |
| [`scripts/analyze_ice_isolation.py`](../scripts/analyze_ice_isolation.py) | Merge two subscriber generators, validate identities/configuration, gate latency on clock verification |

## 4. How the testbed works

The local setup uses three application processes on one Mac: a publisher, the relay, and one subscriber generator. The generator opens independent QUIC connections; four subscribers means four connections, not four physical machines. The PACE setup splits subscriber generation over two machines while preserving unique global client IDs.

The local hardware was an Apple M2 Pro with 10 reported logical CPUs, 16 GiB RAM, and macOS 15.3.1 ARM64. Each application process used four Tokio runtime worker threads. Traffic traveled over loopback. The relay process's RSS excludes publisher and generator heaps, although all processes still compete for the same host resources.

### The source

The publisher uses direct `PUBLISH`. A track normally emits 30 Objects/s, each with 16,666 payload bytes. Integer sizing produces an actual target rate of:

```text
16,666 bytes × 30/s × 8 = 3,999,840 bits/s
```

Every Object includes a sequence number, a generation timestamp, and content that the receiver verifies. Every 30 Objects starts a new group. There is one subgroup stream per group in this workload. The multi-track source repeats this pattern on each track.

These are synthetic transport workloads. We have not implemented keyframe bursts, variable-bitrate video traces, an encoder, a decoder, or Big Buck Bunny replay. The publisher skips missed timer ticks instead of creating artificial catch-up bursts, so actual source timing must be checked in the logs.

Direct `PUBLISH` proves that multiple downstream readers can share published media. It does not prove that multiple downstream subscriptions aggregate into a single upstream pull subscription. That needs a different experiment.

### What a paused subscriber actually does

The harness temporarily stops polling that client's MoQT session-processing future. Quinn continues transport processing, including acknowledgments and keepalives. The pause stops MoQT media reads and control-message processing, not the whole generator process and not all network activity.

We chose this because merely delaying the application's final reader lets the client library keep draining QUIC into its own cache. That would not reliably make the relay's write path block. Small receive windows let the paused session's available receive credit fill and propagate backpressure to the relay.

The memory and earlier recovery experiments use a 64 KiB connection receive window, 32 KiB stream receive window, and one incoming unidirectional stream. The current bandwidth experiment instead uses 8 MiB, 2 MiB, and 64 streams. Those settings are intentional experimental choices, not claims about typical deployed clients.

During initial setup, overlapping subgroup arrivals caused paused clients to fail on resume with `ServeError::Cancel`. Source inspection pointed to receiver-cache ownership: a later subgroup could replace an older reader while its writer was still live. Limiting incoming streams to one avoided the observed failure. We did not establish a general fix for overlapping-group pause recovery. The 64-stream bandwidth runs show normal multi-stream delivery works in that no-pause workload; they do not close the paused-receiver issue.

The current cumulative 0005 patch fixes the receiver-cache cancellation path: abandoning an old subgroup no longer removes the subscription. Rebuild the matching client to pick it up; the one-stream controls and archived runs are unchanged. The cache regression tests do not replace a paused multi-stream measurement on ICE/PACE.

## 5. The experiments we completed and why

There are **135 accepted runs across four separate studies**: 20 unchanged-relay baseline runs, 20 capped-timeout runs, 75 recovery runs, and 20 isolation runs. This total describes work completed, not 135 repetitions of one hypothesis. Each study has different policies, windows, or load settings.

### Stage A: Establish the unchanged relay's behavior

[Dataset and full analysis](../results/preliminary/2026-11-10/README.md).

We used 16 or 64 subscribers, either all healthy or half paused, with five repetitions of each condition. Runs lasted 30 seconds: five seconds before a 15-second pause, followed by ten seconds after resume. There was no imposed bandwidth cap.

Healthy clients stayed near the 4 Mbit/s source rate. We did not find consistent healthy-client degradation or a pause-period RSS increase. That is a useful null result: a pause alone on an uncongested loopback setup did not demonstrate the interference we were trying to solve.

Previously paused clients received about 10 Mbit/s while catching up to a 4 Mbit/s source. Their P99 Object latency was around 14.8 seconds. Their high throughput therefore included old backlog. With 64 clients, recovery-period relay RSS and CPU increased, motivating a test where catch-up traffic had to compete for limited bandwidth.

### Stage B: Force contention and test termination

[Dataset](../results/policy/2026-11-10/README.md) and [implementation guide](capped-relay-experiments.md).

We added an 80 Mbit/s aggregate outgoing **UDP-payload** cap and compared the same patched relay with its forwarding timeout off versus set to three seconds. Sixteen clients requested about 64 Mbit/s of media before overhead; eight paused for 15 seconds in mixed runs. Catch-up traffic then drove sustained contention.

During recovery, the median healthy-client P99 fell from 189.62 to 10.93 ms with termination. Median peak relay RSS fell from 36.92 to 23.70 MiB. However, the policy terminated all 40 paused-subscription observations across the five mixed runs. It protected healthy clients by stopping service to the stalled clients; it did not recover those clients or implement DRR.

The three-second timer begins when the downstream forwarder observes the subgroup and includes waiting to open its stream, writing, and waiting for FIN acknowledgment. It is not a measured distance from the source live edge, and it is not a strict byte bound.

### Stage C: Explore recovery without ending the subscription

[Dataset](../results/recovery/2026-11-10/README.md) and [implementation guide](live-recovery-experiments.md).

We added a `skip` action that resets pending media work and waits for a fresh group while keeping the original subscription. The receiver distinguishes intentional stream resets from malformed or truncated data. We compared baseline, terminate, and skip with pauses of 0.25, 1, 2, and 4 seconds, five repetitions each, plus healthy controls: 75 runs total.

The clearest benefit was with four-second pauses. Skip recovered all 40 paused-client observations, versus 30/40 for baseline. Healthy-client recovery P99 fell from 174 to 48 ms, and median recovery-period peak RSS fell from 26.98 to 23.81 MiB. No paused subscription ended with skip in that condition.

Recovery is not the first fresh Object. The analyzer requires a fully observed one-second window after resume with at least 80% of expected Objects, every received Object within 150 ms, and no delivery or right-edge gap longer than three frame intervals. It reports the start of that window, confirmed using the following second. Clients that fail this criterion within ten seconds remain unrecovered; their times are not silently averaged as zero.

The reported 24 ms median recovery time needs context. It is the median of five per-run client medians, and those run medians ranged from about 5 ms to 2.104 seconds. The slowest individual took 2.398 seconds. Baseline's 8.443-second conditional median excludes ten clients that did not recover within the observation period.

Shorter pauses did not activate the policy. With a two-second pause, clients still spent about four seconds catching up. A fixed forwarding timer therefore did not consistently solve temporary lag.

This stage taught us about stale work and reset handling. It also became too central to the project narrative: successful recovery alone did not implement the promised cross-session scheduler or byte budgets. We corrected that direction in Stage D. Keep this work as supporting evidence and a possible future integration component, not as a substitute for the isolation mechanisms.

### Stage D: Implement and directly test the original two controls

[Current dataset](../results/isolation/2026-11-10/README.md).

We implemented DRR, per-session payload budgets, and global shared-group admission. We also added a client that requests several tracks on one connection, because four independent single-track connections would not test session-level fairness against a multi-track subscriber.

The current comparisons leave timeout/skip behavior disabled. This lets us attribute changes to the scheduler or session budget rather than to a combination of several moving parts.

### Invalid development runs are separate

[Excluded-run diagnostics](../results/diagnostics/2026-11-10-policy/README.md) preserve representative failures. One nominal 30-second run took about 218 wall-clock seconds; another took about 84 seconds. These gaps are consistent with host suspension or a clock discontinuity, but the logs do not prove the operating-system cause. We should not state that closing the laptop was definitively the cause.

We excluded affected attempted matrices, added a ready-to-complete wall-clock duration guard with 0.5-second tolerance, and used temporary sleep prevention for accepted runs. The latest 20-run isolation matrix completed with no exclusions. Diagnostics must never be pooled with accepted results simply because an old manifest says `complete`.

## 6. How the DRR implementation works

The scheduler lives in the relay crate. The transport crate exposes a generic write-policy hook so it can ask permission to write without depending on a relay-specific algorithm. `Resources` creates a policy keyed by the actual downstream session ID. Cloning a producer for more subscriptions keeps that session's shared policy and budget.

There are two levels of choice:

1. Across ready sessions, DRR gives each session a **16 KiB quantum**. A session's tracks spend the same deficit balance.
2. Inside the selected session, ready stream requests are ordered by subscriber priority, then publisher priority, then arrival sequence. Lower combined priority values are selected first.

Each write attempt offers at most **8 KiB** to QUIC. Credits and global rate tokens are charged for the actual number of bytes accepted, including media-stream framing. Partial writes charge only the accepted portion. A QUIC write returning pending spends nothing; another ready request can proceed. The transport's wakeup marks the blocked request eligible again.

The implementation carries bounded residual credit across temporary header/payload await gaps. It does not repeatedly add credits while a session has no ready writes. Dropping a stream policy removes its scheduler registration; when its session has no registered requests left, its scheduler flow is removed.

A development bug worth remembering: a transport wake can happen synchronously during a write attempt. Reacquiring the scheduler mutex from that wake would deadlock. The current waker updates an atomic readiness flag and wakes the task without taking that mutex. Keep the synchronous-wake regression test.

### The FIFO comparison and byte boundary

The FIFO policy uses the same application token bucket and 16 KiB burst allowance as DRR. It selects ready write requests by sequence; it does not allocate session shares. This baseline isolates the effect of session scheduling. It is not an unmodified relay and is not a single payload FIFO containing copies of all Objects.

The new `--application-mbps` limit applies before subgroup stream bytes are handed to QUIC. Control messages are exempt. Retransmissions occur below this layer, so this is not physical-wire bandwidth fairness.

The older `--egress-mbps` limit wraps outgoing UDP payload and includes QUIC/control overhead and retransmissions, with a 64 KiB burst allowance in those experiments. **Do not compare 80 Mbit/s UDP-capped recovery results with 12 Mbit/s application-capped DRR results as if the only difference were scheduling.** They change the accounting boundary, workload, client count, and receive settings.

### What this scheduler does not establish

The main DRR experiment uses equal Object sizes and priorities. Unit tests cover differing write sizes, priority selection, blocking, and partial writes, but we have not published a variable-size or mixed-priority performance matrix. Existing QUIC stream prioritization is retained; full protocol priority conformance is not established.

The code also does not inherit the original DRR paper's constant-time implementation claim. Our prototype uses a shared mutex, maps, and scans of registered requests when selecting work. This is a source-level scalability concern, not a measured CPU bottleneck yet. Profile it as concurrency and streams per session increase. Scheduler metrics labeled by session also need a lifecycle/cardinality review before long-running churn tests; no bounded metrics-memory claim has been established.

## 7. How memory ownership and enforcement actually work

This is the part that needs the most care in the final report. A logical backlog, a reservation, unique payload bytes, and RSS are four different quantities.

- **Logical backlog:** data a subscriber still needs. Multiple subscribers can need the same bytes.
- **Reservation:** capacity charged before retaining or admitting data. Our fixed-size slots deliberately overestimate payload.
- **Unique retained payload:** physical application payload held by all live owners, counting shared data once. We do not yet expose a complete exact allocation census for this quantity.
- **RSS:** resident pages of the relay process, including payload, transport/runtime state, allocator effects, and other allocations.

### Actual regions in and around the relay

| Region | What it contains | Sharing and ownership | Covered by the new caps? |
| --- | --- | --- | --- |
| Publisher process | Generated Object contents before transmission | Outside relay process; no original video file is loaded into the relay | No; outside relay RSS |
| Relay ingress QUIC state | Publisher-connection receive/reassembly buffers and protocol state | Per upstream connection, not per downstream subscriber | No |
| Shared track/subgroup/Object store | Subgroup state, Object reader vectors, and reference-counted `Bytes` payload chunks | The same Object payload can be referenced by several downstream subscriptions | Global reservation covers admitted subgroup payload, not all metadata |
| Per-subscription cache reference | Track reader retaining the latest group | Each subscription owns a reference; referents may be shared | One maximum-sized subgroup slot charged to its session |
| Active forwarding tasks | Source subgroup/Object readers, write futures, stream/header state | Per subscription; readers can keep old shared payload alive | Another subgroup slot per active task, charged to the same session |
| Scheduler state | Ready-write records, priorities, remaining byte counts, wakers, deficits, rate tokens | One relay scheduler with per-session and per-stream entries | No payload copies are queued here by the scheduler; its metadata is outside payload caps |
| FIN acknowledgment waiters | Completed-output/stream state waiting for final acknowledgment | Per subscription; no longer retain the complete source subgroup reader | Not charged as retained source payload; transport state remains separate |
| Downstream QUIC buffers | Stream bytes accepted by QUIC but unsent or not yet reclaimable, plus protocol/packet state | Per downstream connection; slice-based writes copy payload into transport-owned storage | No; separate transport accounting |
| Runtime and allocation overhead | Tasks, maps, vectors, TLS, headers, allocator fragmentation or retained pages | Mixture of shared and per-connection allocations | No |
| Kernel socket buffers | OS send/receive buffering | Socket/kernel-owned; ownership does not necessarily match one subscriber | No; not part of the application's heap accounting |

The pinned implementation uses reference-counted state. A stalled forwarder may keep a whole subgroup's payload alive even after every healthy reader has moved on. Releasing that reference frees payload only when no other owner still retains it. FIN acknowledgment waits and active payload-reading tasks are different states; treating both as full cached payload copies would overcount.

The older patched forwarder also has count guards of 128 active subgroup jobs and 1,024 FIN acknowledgment waiters per subscription. Those are not byte caps and do not establish total connection-memory bounds. With our roughly 0.5 MB groups, 128 full groups would refer to about 64 MB, but that is a conditional calculation, not an observed allocation peak.

### Fixed session reservations

Let `G` be the configured maximum subgroup payload and `B` be the session budget.

Before a subscription acquires a track reader or waits for acceptance while retaining it, it reserves `G` bytes for the track's latest-cache reference. Every active subgroup forwarding task reserves another `G` bytes. All subscriptions on the same session use the same `ByteBudget`.

For admitted cache/forwarding references, the conservative charge is:

```text
session charge = G × (reserved cache slots + active forwarding slots) ≤ B
```

The same subgroup can be charged through more than one reference. That is intentional: overcounting makes it easier to enforce a safe payload bound without tracking every sharing relationship in each session.

If an active subscription cannot reserve another forwarding slot, it ends with `TOO_FAR_BEHIND` and releases its forwarding/cache references. If even its initial cache slot cannot be admitted, the request is rejected before acceptance with `Uninterested`; that is a different lifecycle event from ending an accepted subscription. The session budget does not automatically disconnect the whole QUIC connection or terminate unrelated subscriptions, but a load process may subsequently finish once its work is done.

The initial settings are `G = 512 KiB` and `B = 2 MiB`. A one-track session can reserve one cache slot and three forwarding slots. That does not promise continuous delivery through any specific stall duration.

**Do not blindly reuse 2 MiB for the four-track combined experiment.** Four cache slots alone consume 2 MiB. To simultaneously accommodate one cache slot and one active forwarding slot for each of four tracks requires at least `2 × 4 × 512 KiB = 4 MiB`, before extra backlog headroom. Admission order can therefore reject or terminate tracks with the old 2 MiB setting. This follows from the accounting model; it is not a completed combined-policy result.

### Global reservations and subgroup size enforcement

Before storing the first Object of an incoming subgroup, the relay reserves `G` bytes from a shared global budget. Each subgroup is charged once globally, independent of the number of downstream readers. The reservation is reference-counted through subgroup and Object state so it stays alive while retained Object readers still need payload. Destruction releases the payload state before its reservation guard.

For the configured 8 MiB global cap and 512 KiB subgroup slots, at most sixteen such subgroup reservations fit. This does not imply sixteen clients: many clients can share one subgroup, and one client can retain many subgroups.

The code checks the sum of declared Object payload sizes before admitting each Object and rejects sizes that would exceed `G`. Checked arithmetic prevents overflow. Without this size ceiling, a cap expressed as a number of group slots would not imply a byte bound.

Our one-second group contains `16,666 × 30 = 499,980` payload bytes, which fits in 524,288 bytes. There is only 24,308 bytes of headroom. Increasing bitrate, group duration, or burst size without raising the maximum can cause deliberate rejection rather than a scheduler regression. A one-second 8 Mbit/s track needs roughly 1 MB per group, so the 512 KiB ceiling is unsuitable.

Global exhaustion refuses new subgroup admission. It does not select a fair victim or evict the oldest retained group. It can affect all clients sharing the source. A global cap protects one payload pool; it is not by itself isolation between healthy and slow subscribers.

### Limits of the bound

The reservations bound admitted payload references in the supported relay path. They do not bound metadata, number of tiny Objects, scheduler/metrics state, QUIC buffers, or total RSS. The underlying library can return raw `Bytes` to callers; the current relay forwarding path keeps the relevant Object reader alive while writing, but another embedder retaining bare bytes would need its own ownership audit. Do not generalize the guarantee to all uses of the transport library.

The pinned Quinn configuration uses a 10,000,000-byte outstanding-stream send window per connection. This is transport accounting, not a maximum physical allocation. It excludes other state, and acknowledgment/accounting progress need not reclaim every allocation immediately. **We cannot claim a total 12 MiB connection limit by adding this window to the 2 MiB session reservation.**

A limit value of zero disables budget enforcement, but counters remain available when a maximum subgroup size is configured. The comparison can therefore observe reservation growth in its baseline without imposing the session cap.

### Supported paths

The resource mode is scoped to standalone relays serving explicit live `SUBSCRIBE` requests over subgroup streams. It rejects downstream `FETCH`, `SUBSCRIBE_NAMESPACE`, remote relay lookup, and datagram delivery on controlled paths; relay announcement is also rejected in resource mode. These restrictions prevent unaccounted paths from silently bypassing the prototype's controls. They are functional limitations, not evidence that the complete MoQT relay architecture is covered.

## 8. The current results and their interpretation

All current conditions use the same 0003 relay and matching client build. Each run lasts 15 seconds. Throughput is calculated over seconds 3–15 for each subscriber. Main comparisons have three repetitions per policy; healthy/spare-bandwidth controls have two. Policy order is shuffled within each repetition with seed 4254.

### Bandwidth contention

One client requests four 4 Mbit/s tracks on one session; three clients each request one track. Requested payload is approximately 28 Mbit/s against a 12 Mbit/s application cap. Session and global budget enforcement are off, but subgroup size enforcement and reservation observation remain configured.

| Metric | FIFO | DRR |
| --- | --- | --- |
| Four-track client's median aggregate payload | 6.6775 Mbit/s | 2.8332 Mbit/s |
| Each single-track client's median payload | 1.6777 Mbit/s | 2.9777 Mbit/s |
| Median Jain fairness across four sessions | 0.646477 | 0.999568 |
| Median total delivered payload | 11.7106 Mbit/s | 11.7551 Mbit/s |
| Median full-run peak relay RSS | 56.7969 MiB | 57.9688 MiB |
| Timely payload within 150 ms during the measurement window | 0 | 0 |

![Per-session throughput and fairness in the four-client local test](figures/isolation-bandwidth.png)

The improvement is **allocation fairness**: opening extra tracks no longer buys approximately four shares. Total delivery stays similar. It is not lower total bandwidth consumption, lower process memory, or acceptable live latency. Demand remains above capacity, and neither condition has an active backlog policy. The queues can grow while byte allocation is fair.

The separate medians in the table need not sum to the median aggregate value; each statistic is computed across runs independently. Small finite-run differences also explain why the four-track DRR client is slightly below the other sessions rather than exactly equal.

In the 64 Mbit/s spare-capacity controls, both policies delivered approximately 16 Mbit/s to the four-track client and 4 Mbit/s to each other client. Jain fairness is then about 0.645, which is not a policy failure: clients have different demands and all demands are met. Equal sharing is relevant when sessions are backlogged and competing, not when capacity would otherwise sit unused.

### Stalled-client memory comparison

All four subscribers request the same 4 Mbit/s track. One pauses from second 3 to second 9. The application cap is 64 Mbit/s, so bandwidth is not deliberately congested. Both conditions use the same 512 KiB subgroup ceiling and 8 MiB global cap. The treatment changes only the session budget from disabled to 2 MiB; both use FIFO.

| Metric | No session cap | 2 MiB session cap |
| --- | --- | --- |
| Largest lifetime session reservation peak, every run | 4 MiB | 2 MiB |
| Global reservation peak, every run | 3.5 MiB | 2 MiB |
| Median sampled peak relay RSS | 26.8594 MiB | 21.9063 MiB |
| RSS peak range across runs | 26.7813–26.8906 MiB | 21.0469–23.5781 MiB |
| Healthy-client payload | Approximately 4 Mbit/s each | Approximately 4 Mbit/s each |
| Stalled subscriptions terminated across three runs | 0/3 | 3/3 |
| Median total payload across all four clients | 15.9994 Mbit/s | 11.9995 Mbit/s |
| Median Jain index across all four clients | 1.0 | 0.75 |

![Reservation histories, process memory, and healthy delivery in the small local test](figures/isolation-memory-results.png)

Median peak RSS is 18.44% lower in this workload. Healthy clients' P99 latencies across both policies range from 9.067 to 11.635 ms. The fixed budget is enforced, and releasing the stalled subscription's references reduces retained shared groups.

The cost is explicit: the treatment ends the stalled subscription. Baseline lets it resume and catch up. Equal whole-window throughput in baseline does not mean it stayed live during the pause, just as the treatment's lower aggregate traffic is not a free bandwidth efficiency gain. The missing traffic belongs to the terminated client.

Neither condition reaches the 8 MiB global cap. These runs therefore test the session cap, not global overload handling. The 18% process-memory result is a small local observation, not evidence that memory was the limiting resource. In healthy-only controls no subscription ends and all clients receive about 4 Mbit/s; the two-run median RSS is actually higher with the fixed policy (25.1641 versus 23.6953 MiB). Do not claim uniform RSS savings.

## 9. How to read the measurements without overstating them

- **Jain fairness:** `(sum of session rates)^2 / (N × sum of squared session rates)`. Sum all tracks on each actual connection first. Keep zero-delivery clients in the denominator. All-zero delivery is undefined, not perfect fairness.
- **Latency:** Object generation to complete application read. It includes sender, transport, receiver, and scheduling effects. It is not relay-only latency or video playback delay. P99 is nearest-rank within the analyzed run/window.
- **Timely goodput:** payload received with latency at most 150 ms divided by the full observation duration. The 150 ms target is our experimental setting, not a protocol guarantee.
- **Late fraction:** fraction of received Objects that are late. Missing Objects do not enter that fraction, so it is not a source-wide deadline-miss rate.
- **Termination:** an explicit outcome, not permission to remove the client from throughput statistics. A terminated client has zero subsequent delivery through the planned end.
- **Reservation peak:** a retained high-water counter can capture a short peak between snapshots. Current-value time plots can miss that peak.
- **RSS peak:** maximum sampled resident memory over the full run in the current isolation analysis. It is neither cache occupancy nor an instantaneous guaranteed maximum. Earlier studies sometimes report only recovery-period peaks; do not silently compare those windows.
- **CPU percentage:** process CPU time divided by elapsed time; 100% corresponds to one fully used core, not the whole multicore machine.
- **Repetitions:** report run-level medians and individual points/ranges. Three main repetitions and two controls do not establish statistical significance or broad generality. Objects within a run are not independent experiments.

**Sampling correction:** `run_local.py` targets a 0.25-second process-sampling interval and a one-second Prometheus interval. The checked memory baseline run has a median relay process interval of 0.259039 s and a median metrics interval of 1.017723 s. Existing PR2/session-isolation prose describing local RSS sampling as approximately one second is inaccurate. The PACE worker separately targets approximately one-second process samples. Correct this distinction in the final write-up; the archived peak values do not change.

The analysis verifies complete client IDs, duration, unchanged connection/subscription identities, no unexpected client errors, valid latencies, and no duplicate Objects within a track. Same sequence numbers across different tracks are valid. Publisher rates were manually checked near 30 Objects/s per track for the accepted current matrix. The script computes publisher rates but does not automatically enforce that acceptance threshold; check them explicitly in new runs.

## 10. Report II feedback changes the next milestone

The instructor said Figure 1 still reads like a flow chart and asked for an actual relay architecture diagram showing queues, distinct memory regions, and shared memory regions. They also asked for experiments where memory becomes a real bottleneck, beyond the small examples, referring to the report's discussion of 1,000 clients and GB-scale memory.

Treat these as two **unfinished deliverables for the final report and presentation**. The existing figure and four-client memory experiment do not satisfy them. We should not just enlarge the old figure or run more copies of the same four-client case.

### First correct the GB-scale interpretation

The calculation `1,000 × 2 MiB = 2,000 MiB ≈ 1.95 GiB` is summed session reservation capacity. It is not a prediction of physical payload allocation, not a measured result, and not evidence of a server bottleneck.

Clients referring to the same payload share its application storage. Moreover, with the current global 8 MiB cap enabled, admitted shared subgroup payload reservations cannot grow to 1.95 GiB at all. Other regions, including QUIC and metadata, can still consume memory, but their growth must be measured separately.

For a simplified capacity model, if `K` independent tracks each retain `T` seconds at `R` bits/s, the distinct payload is approximately `K × R × T / 8`, **provided those distinct groups are actually retained and no other cap prevents it**. Subscriber count is not the right multiplier when subscribers retain the same history. For illustration, sixteen independent 4 Mbit/s tracks retaining 120 seconds would represent about 960 MB of payload before overhead; that is sizing arithmetic, not a completed workload or a guarantee that the present harness will retain it.

Use the final report to replace the speculative client-count argument with measured curves showing how each region changes with clients, distinct tracks, and retained history.

### Architecture figure acceptance criteria

The next figure should look like an ownership/memory layout, with concrete contents and boundaries. A publisher → relay → subscribers arrow is only the setting, not the explanation the instructor requested.

Include the following in a source-checked figure:

1. A large relay-process boundary defining what RSS includes, with publisher/client processes and OS socket buffers outside it.
2. A shared media region containing named example payloads, such as track A/group 40/Object 1 and track A/group 41/Object 1. Draw each shared payload once.
3. At least two subscriber-session regions. Show their subscription/cache references and active forwarding tasks pointing to the same shared payloads. Add a third reference to an older group to show how one stalled subscriber prevents reclamation after healthy clients advance.
4. The scheduler's ready-request records and per-session deficit counters as metadata. Do not invent a separate full-payload queue there: the current scheduler holds readiness/selection records while source readers retain payload.
5. Per-connection QUIC send-buffer regions containing copied bytes that are unsent or awaiting acknowledgment/reclamation. Show these as separate storage from shared application payload, with protocol/packet bookkeeping identified separately.
6. FIN acknowledgment waiters distinguished from tasks that still retain source readers. Also show upstream QUIC receive/reassembly memory, which is outside our new payload caps.
7. A legend distinguishing payload storage, references, copied bytes, and scheduling order. Reference arrows should indicate ownership, not imply that a payload moves out of shared memory into a session queue.
8. Limit labels on the exact regions they govern: `G` per subgroup, `B` session reference reservations, global subgroup reservation cap, and the separate Quinn send-window accounting. Label total connection allocation and metadata as not bounded by the new caps.
9. An annotation or second panel with **measured** region occupancy from a real run, plus configured capacity separately. Never substitute a configuration number for a measured physical maximum.

The [memory ownership table above](#7-how-memory-ownership-and-enforcement-actually-work) is the specification for that diagram. The current `draw_isolation_memory.py` figure is a historical PR2 artifact; it should not be presented as the completed response to this feedback. A useful second panel would show one Object's lifetime: healthy reader releases it, stalled reader still holds it, last reference drops, application payload is freed, and QUIC/allocator memory may remain. That explains why a release does not imply an immediate equal drop in RSS.

### What would count as a real memory bottleneck

We need a measured capacity limit and an observed consequence of approaching or exceeding it. A 2 MiB admission rejection proves that the policy fired. A lower RSS point proves a footprint difference in that run. Neither alone shows that memory limited service.

A defensible memory-pressure comparison should establish all of the following:

- Unique retained payload and/or other identified memory regions grow with the offered retention workload.
- The relay approaches a measured available-memory or enforced process/job-memory limit. Record the actual boundary and whether it applies to the relay alone or several processes; do not assume `--mem` has a particular enforcement behavior on ICE.
- The uncontrolled condition experiences a measurable consequence: allocation/admission failures, memory-pressure/reclaim behavior, loss of supported client capacity, process termination at an enforced limit, or degradation tied to that pressure.
- A matched controlled condition reduces that pressure or raises sustainable capacity, while reporting healthy-client delivery and the number of sacrificed subscriptions.
- Publisher/generator CPU, relay CPU, source timing, and network capacity are checked so the apparent limit is not primarily another bottleneck.

We do not need to exhaust an entire shared ICE server. A disclosed, meaningful relay allocation or permitted enforced memory limit can define the resource budget. Verify the site's allocation/enforcement mechanism first, use bounded runs, and report the actual observed memory boundary. A small artificial payload cap is a policy parameter, not evidence that the server was memory-constrained.

### A practical experiment sequence

**Step 1: Measure ownership before scaling.** Add separate counters for unique application payload retained, session reference reservations, group/Object counts, active forwarding tasks, and FIN waiters. Retain whole-process RSS and, where available, transport occupancy and OS/job memory-pressure metrics. Define whether a counter measures logical payload length or backing allocation capacity; do not label one as the other. Test that several readers of one Object count its shared payload once and that the last owner's release changes the counter correctly.

**Step 2: Calibrate the workload on an isolated relay node.** Measure no-subscriber/healthy baselines, then add stalled sessions while sweeping retained history and independent tracks. Compare many subscribers waiting on the same groups with subscribers retaining different groups or tracks. Plot measured incremental RSS and unique retained payload. This tells us whether increasing the client count actually increases the memory region we intend to stress.

**Step 3: Extend the harness where necessary.** The current publisher supports at most sixteen tracks, and subscriber selection is limited to either the first track or all tracks. It does not expose arbitrary per-client track subsets or a per-client staggered pause schedule. Those are likely needed to control sharing overlap. Multiple publisher processes/namespaces would also need orchestration work; the current runner launches one publisher. Do not describe a 1,000-client independent-content workload as ready to run with the existing two flags.

**Step 4: Choose the scale from calibration.** Increase clients, independent payload, and/or retention duration until the target memory region meaningfully approaches the chosen resource budget. Check the existing 128 active-task guard, subgroup-size ceiling, global cap, client receive buffers, and generator capacity; any can stop growth before the intended memory bottleneck. Higher rates need a larger valid subgroup maximum. Preserve identical workload/capacity settings across baseline and treatment.

**Step 5: Separate the controls.** To test session isolation, hold the global cap nonbinding and compare disabled versus fixed session budgets. To test global protection, explicitly compare global enforcement off versus on under a workload that reaches it. Holding an 8 MiB cap in both conditions and never reaching it cannot answer whether global protection works under pressure. Use the same subgroup ceiling in both conditions so malformed/oversized input handling is not the treatment.

**Step 6: Evaluate combined service.** After memory pressure is established, compare FIFO/no session budget, DRR/no session budget, FIFO/fixed budget, and DRR/fixed budget under matched settings. Choose a session budget that can admit the requested healthy tracks before interpreting terminations as overload behavior. Then vary the threshold to measure the memory-versus-delivery tradeoff. A later skip/lag policy can be added as a separate treatment if preserving temporary stalls remains a goal.

**Step 7: Repeat and retain the evidence.** Keep failed capacity runs, report their failure reason and time to failure, and do not remove terminated clients from service metrics. Use repeated whole runs and matched controls; randomize order. Preserve raw region counters and process observations, not only plots.

### Figures the final report should contain

| Figure | Question it answers |
| --- | --- |
| Relay ownership/layout diagram | Where are the bytes, which are shared, who retains them, and which limit applies? |
| RSS and unique retained payload versus client count or retained-content load | Does memory actually scale as expected, and how much does sharing change the slope? |
| Memory-over-time traces approaching the measured limit | When does pressure begin, and does the policy contain it? |
| Healthy latency/throughput and termination rate at the same loads | What service is protected, and what does protection cost? |
| Sustainable load or time-to-failure comparison | Does resource control improve operation when memory is genuinely scarce? |

Do not fabricate a stacked RSS breakdown by subtracting reservation counters from RSS. Their units are both bytes, but their accounting meanings differ. Regions that remain uninstrumented should be labeled unknown or reported as an explicitly defined residual only if the measured categories actually support that subtraction.

## 11. Remaining weaknesses beyond the instructor's two priorities

1. **The mechanisms are evaluated separately.** We have no accepted experiment demonstrating DRR plus fixed budgets, much less DRR plus adaptive budgets or skip. Both controls being configurable in one binary is not an integration result.
2. **Fairness does not solve freshness.** In the overloaded bandwidth comparison, both policies have zero timely goodput in the measurement window. We need an explicit strategy for service whose offered media rate exceeds its fair share: admission, bitrate reduction, dependency-aware dropping, subscription termination, or some combination.
3. **The fixed policy is harsh on recoverable stalls.** All three paused subscriptions in the current memory treatment end. No automatic re-subscription or graceful return-to-live behavior is demonstrated for this budget-triggered path.
4. **Reservation accounting is coarse.** Empty or partly filled groups consume whole slots; multi-track sessions consume cache slots even before forwarding backlog grows. We have not measured how much capacity this conservatism wastes.
5. **Global pressure is not isolated per client.** Ingress rejection can disrupt healthy subscribers using the same source. We need real-QUIC global-exhaustion tests, including error propagation and whether the publisher/track can continue.
6. **Scope is restricted.** Unsupported request/delivery paths are rejected, and relay hierarchies are not evaluated. Upstream sharing preservation remains unproven.
7. **No total-memory defense.** Metadata, many small Objects, QUIC buffering, metrics state, and other allocations are outside the payload caps. We have not tested an adversarial publisher or unlimited subscription churn.
8. **Limited realism and scale.** All accepted performance results are short loopback runs on one Mac. We have no real loss, RTT, asymmetric-link, delayed-ACK, sustained multi-minute pressure, or encoded-video experiment.
9. **Paused receive concurrency is constrained.** 0005 now handles stale receive subgroups without ending the subscription; measure paused multi-stream behavior on ICE/PACE before treating that case as validated.
10. **Efficiency is not established at high concurrency.** The shared scheduler mutex and request scans may matter; no large-client CPU-overhead curve exists. BBR and loopback transport behavior are also part of the experimental context.
11. **No general policy tuning result.** We have not selected an optimal quantum, subgroup ceiling, session budget, or global limit. The current values make controlled experiments possible; they are not deployment recommendations.
12. **The diagrams and memory-pressure evidence need substantial work.** This is explicitly required by the new instructor feedback, not an optional polish task.

## 12. Reproducing the current local results

These commands reproduce the existing small comparisons. They do not implement the memory-pressure experiment described above. Use a fresh result directory for every attempt.

### Build a clean checkout

Prerequisites are Git, the Rust 1.90.0 toolchain through rustup, Python 3, OpenSSL, and a working native compiler/linker. Plotting additionally needs the packages in `requirements-report.txt`. Keep builds and high-volume logs outside a slow cloud-synced directory.

```bash
git clone --branch codex/local-testbed --recurse-submodules \
  https://github.com/kaustubhbhal/moqt-relay-fairness.git
cd moqt-relay-fairness
rustup toolchain install 1.90.0
python3 scripts/build_variant.py \
  --patch patches/0003-session-isolation.patch \
  --target-dir .local/isolation-target --build-client
```

Use the **client-specific** `manifest_path` printed at the end, containing both `binary` and `client_binary`. Build/test output precedes the final JSON, so the complete stdout stream is not a single JSON file. Do not feed the whole build log to a JSON parser.

Set the manifest path printed by your own build, then read its executable paths:

```bash
export MOQT_BUILD_MANIFEST='/absolute/path/printed/by/build_variant/build.json'
export MOQT_RELAY_BINARY="$(python3 -c \
  'import json,os; print(json.load(open(os.environ["MOQT_BUILD_MANIFEST"]))["binary"])')"
export MOQT_LOAD_BINARY="$(python3 -c \
  'import json,os; print(json.load(open(os.environ["MOQT_BUILD_MANIFEST"]))["client_binary"])')"
```

The manifest assignment is the one path you must replace. Do not use `/private/tmp/moqt-authoring-20261110/...` from archived manifests: it was the original build location and is not portable. Temporary development source trees from that session are no longer present on the original machine as of this handoff; the committed patches and results are the durable artifacts.

### Run the four matched suites

```bash
python3 scripts/isolation_experiment.py --suite bandwidth --repeats 3 \
  --relay-binary "$MOQT_RELAY_BINARY" --load-binary "$MOQT_LOAD_BINARY" \
  --variant-build-manifest "$MOQT_BUILD_MANIFEST" \
  --out results/local-handoff-bandwidth

python3 scripts/isolation_experiment.py --suite memory --repeats 3 \
  --relay-binary "$MOQT_RELAY_BINARY" --load-binary "$MOQT_LOAD_BINARY" \
  --variant-build-manifest "$MOQT_BUILD_MANIFEST" \
  --out results/local-handoff-memory

python3 scripts/isolation_experiment.py --suite bandwidth --repeats 2 \
  --application-mbps 64 \
  --relay-binary "$MOQT_RELAY_BINARY" --load-binary "$MOQT_LOAD_BINARY" \
  --variant-build-manifest "$MOQT_BUILD_MANIFEST" \
  --out results/local-handoff-bandwidth-control

python3 scripts/isolation_experiment.py --suite memory --repeats 2 \
  --stall-clients 0 \
  --relay-binary "$MOQT_RELAY_BINARY" --load-binary "$MOQT_LOAD_BINARY" \
  --variant-build-manifest "$MOQT_BUILD_MANIFEST" \
  --out results/local-handoff-memory-control
```

Run these sequentially. Do not compile Rust or run another load test concurrently with measurements. On a Mac, keep the machine awake; the original accepted run used `caffeinate -dims` around its experiment process. Still check duration and publisher gaps, because sleep prevention alone does not prove valid timing.

The runner creates TLS certificates and free loopback ports, checks readiness, starts the publisher and subscribers, validates completion, and cleans up its child processes. `--allow-policy-termination` is passed by the comparison script so expected TOO_FAR_BEHIND outcomes are retained; unexpected errors still fail the run. Small-duration direct `run_local.py` tests must set compatible `--stall-after` and `--stall-for` values even when no clients stall, because its interval validation is unconditional.

### Reanalyze archived data without changing it

`isolation_experiment.py --analyze` writes an `isolation-summary.json` into each input directory. Copy an archive first if you want to keep the checked-in version unchanged:

```bash
mkdir -p .local
cp -R results/isolation/2026-11-10 .local/isolation-reanalysis
python3 scripts/isolation_experiment.py --analyze \
  .local/isolation-reanalysis/memory/baseline-r1 \
  .local/isolation-reanalysis/memory/bounded-r1
```

The analyzer reads plain or gzip-compressed JSONL. It does not require the original absolute executable paths to exist for offline analysis. Look at raw `ready`, `complete`, `stall_start`, `stall_end`, `object`, `track_ready`, and `subscription_terminated` events when a summary is surprising.

The current plotting script is pinned to `results/isolation/2026-11-10`; it does not automatically plot a newly named experiment directory:

```bash
python3 -m venv .venv-report
. .venv-report/bin/activate
python3 -m pip install -r requirements-report.txt
python3 scripts/plot_isolation_results.py
```

For a new dataset, deliberately update or parameterize the plot input path and label the new workload. Do not overwrite old figures with new data while retaining their old captions. The simple report PDF builder is designed for PR2's Markdown subset; it is not a general renderer for this command-heavy handoff.

## 13. PACE ICE preparation and what has not been verified

The [PACE guide](pace-ice.md) and worker scripts are prepared, but no actual ICE experiment is recorded. The final four-worker local check used one Mac, real QUIC/TLS, DRR, and multiple tracks with a mocked allocation environment. It did not invoke Slurm, reserve nodes, validate Linux binaries, or test ICE networking.

Slurm is the cluster scheduler. A batch script asks it to reserve machines and run commands when resources are available. `sbatch` returning a job ID means the request was accepted, not that the experiment succeeded.

The prepared allocation requests four nodes for 30 minutes, one worker process per node, eight allocated CPUs and 32 GiB memory per node:

| Rank | Role |
| --- | --- |
| 0 | Relay and relay telemetry |
| 1 | Publisher |
| 2 | First half of subscriber IDs |
| 3 | Second half of subscriber IDs |

These are allocation requests, not measured server specifications. The job does not establish a physical CPU model, NIC speed, exclusive whole-node access, or a particular memory-enforcement mechanism. Record those from the actual allocation. The scripts leave account, partition, and QOS to the course's valid ICE settings.

### First cluster steps

1. Follow the course's current ICE access instructions and choose shared storage readable from all allocated nodes.
2. Clone the correct branch with its pinned submodule.
3. Obtain a compute allocation and build the Linux relay/client there. Do not copy the Mac executable or run load generation on a login node.
4. Use the Linux build manifest to set `MOQT_BUILD_MANIFEST`, `MOQT_RELAY_BINARY`, and `MOQT_LOAD_BINARY` as in the local instructions. Their paths must be shared, absolute paths visible on all four nodes.
5. Check the four worker roles locally within an allocation, then submit a short distributed run. Verify completion and outputs before increasing load.

The guide includes `salloc`/`srun` examples and links to ICE job/storage documentation. The GT ServiceNow articles were inaccessible to the documentation-fetch tool during the original setup, so their account-specific contents were not independently verified. Treat the guide's site assumptions as items to check through your GT account, not a substitute for current course access instructions.

### Reproduce the patched worker smoke check

With the build environment variables set:

```bash
python3 tests/ice_local_smoke.py \
  --relay-binary "$MOQT_RELAY_BINARY" --load-binary "$MOQT_LOAD_BINARY" \
  --build-manifest "$MOQT_BUILD_MANIFEST" \
  --clients 4 --duration 10 --stall-clients 0 \
  --tracks 4 --extra-track-clients 1 \
  --application-mbps 12 --scheduler drr --max-group-bytes 524288 \
  --receive-window 8388608 --stream-receive-window 2097152 --max-uni-streams 64
```

This still runs four processes on one host. It is an orchestration test, not a PACE performance result. Ports 4443 and 9090 must be free.

### Prepared distributed comparison examples

These examples test the same small configurations before a larger memory-pressure study. They are commands to run later, not evidence of completed jobs. Ensure all three executable/manifest variables above refer to the Linux build. Avoid carrying unrelated `MOQT_*` overrides from earlier experiments.

```bash
mkdir -p logs results

# Bandwidth baseline. Repeat with MOQT_SCHEDULER=drr, otherwise unchanged.
MOQT_CLIENTS=4 MOQT_TRACKS=4 MOQT_EXTRA_TRACK_CLIENTS=1 \
MOQT_DURATION=15 MOQT_STALL_CLIENTS=0 \
MOQT_APPLICATION_MBPS=12 MOQT_SCHEDULER=fifo \
MOQT_SESSION_BUFFER_BYTES=0 MOQT_GLOBAL_BUFFER_BYTES=0 \
MOQT_MAX_GROUP_BYTES=524288 MOQT_RECEIVE_WINDOW=8388608 \
MOQT_STREAM_RECEIVE_WINDOW=2097152 MOQT_MAX_UNI_STREAMS=64 \
  sbatch scripts/ice.slurm

# Memory baseline. Repeat with MOQT_SESSION_BUFFER_BYTES=2097152.
MOQT_CLIENTS=4 MOQT_TRACKS=1 MOQT_EXTRA_TRACK_CLIENTS=0 \
MOQT_DURATION=15 MOQT_STALL_CLIENTS=1 MOQT_STALL_AFTER=3 MOQT_STALL_FOR=6 \
MOQT_APPLICATION_MBPS=64 MOQT_SCHEDULER=fifo \
MOQT_SESSION_BUFFER_BYTES=0 MOQT_GLOBAL_BUFFER_BYTES=8388608 \
MOQT_MAX_GROUP_BYTES=524288 MOQT_RECEIVE_WINDOW=65536 \
MOQT_STREAM_RECEIVE_WINDOW=32768 MOQT_MAX_UNI_STREAMS=1 \
MOQT_ALLOW_POLICY_TERMINATION=1 \
  sbatch scripts/ice.slurm
```

Inspect `squeue`, then `sacct`, the worker logs, and the result directory. A successful Slurm exit is necessary but not sufficient: check every client, actual source timing, binary/configuration equality, and delivery outcomes.

The workers verify executable hashes, create a certificate for the allocated relay hostname, wait for actual publisher readiness, and ensure each generator covers its assigned IDs. The first configured client IDs are the ones that stall or request all tracks. Stalled clients may therefore all land on one generator; record placement and avoid confusing a generator issue with a cohort effect.

The relay metrics endpoint uses localhost on its own node. The actual QUIC hostname/interface path needs to work between nodes. An advertised high-speed fabric does not prove that our UDP traffic uses that path or achieves that capacity.

### Distributed analysis and clocks

For a completed job directory:

```bash
python3 scripts/analyze_ice_isolation.py results/ice-JOB_ID --warmup 3
```

Replace `JOB_ID`. The analyzer checks worker completion, matching configurations/build hashes, unique combined client IDs, and observation durations. It merges both generators and sums tracks within a session. By default, it reports throughput/fairness and leaves cross-host latency and timely-goodput fields unset.

Use `--clocks-verified` only after measuring and recording sufficiently small publisher/receiver clock-offset uncertainty. The flag records an operator assertion; it does not synchronize clocks or verify them automatically. A successful `chronyc` command alone is not an error bound. Do not subtract unrelated monotonic clocks across machines.

The archived [`pace-local-check`](../results/isolation/2026-11-10/pace-local-check) contains the generated summary and selected worker/process logs, but it omits `relay/metrics.jsonl`, which the distributed analyzer needs to run again. Treat it as evidence of the recorded smoke outcome, not a complete reanalysis archive. A fresh smoke run produces the full directory. Future archives should include the metrics file and all analysis inputs while excluding `certs/key.pem`.

## 14. Tests and implementation checks

The November isolation milestone recorded these checks:

| Check | Recorded outcome |
| --- | --- |
| Upstream default workspace unit/integration/doc tests | 744 passed, 2 ignored, 0 failed |
| Relay tests with `metrics-prometheus` | 280 passed, 1 ignored, 0 failed |
| Upstream Clippy, formatting, unused-dependency check | Passed |
| Matching patched root-client release tests | 3 passed |
| Root client Clippy with warnings denied | Passed |
| Python experiment/analysis tests | 30 passed |
| Shell syntax and Python compilation | Passed |
| Four-worker patched local integration check | Passed; no actual ICE execution |

The suites overlap; do not add their counts and claim that many independent policy tests. Many upstream tests cover unrelated existing functionality. On December 1, handoff preparation reran the 30 Python tests and checked the Slurm script's Bash syntax; it did not rerun Rust builds or performance experiments.

Useful regression coverage includes partial writes, blocked writes charging zero, synchronous transport wakeups, cancellation/release, shared budgets across subscriptions, independent budgets across sessions, global admission rejection, integer overflow, retained Object readers, and typed reset/error handling. A source-error propagation regression was found and fixed during development: ordinary source failures must retain their old behavior when no timeout is enabled.

Before committing further Rust changes, read the upstream `AGENTS.md` in the patched source tree and run its required workspace checks:

```bash
cargo test --verbose
cargo clippy --no-deps
cargo fmt --check
cargo machete
```

Also test the metrics feature used by experiments:

```bash
cargo test -p moq-relay-ietf --features metrics-prometheus
```

At the project root, use the existing client/Python checks:

```bash
cargo test --release --locked
cargo clippy --release --locked --all-targets -- -D warnings
cargo fmt --check
python3 -m unittest discover -s tests -v
bash -n scripts/ice.slurm
python3 -m compileall -q scripts tests
```

Root tests use the stock vendor transport unless built through the patched-client helper. Run the matching patched-client tests too when changing the feature-dependent client path. Passing tests establishes regression coverage; it does not replace the missing scale, pressure, and combined-policy experiments.

## 15. How to make changes without losing reproducibility

Use a separate development checkout of the pinned upstream source and apply 0003 there. Do not edit the unchanged vendor tree or mutate a preserved `.local/relay-variants/<hash>/source` directory and then bypass the builder's diff check.

For the next behavioral change, make a **new cumulative patch** against the same pinned base, rather than changing the historical 0003 file that identifies the archived measurements. Include new files in the generated diff using Git's intent-to-add mechanism. A teammate should be able to take a clean pinned checkout, apply the new patch once, and reproduce the exact source. Review the generated diff for unrelated formatting churn.

Build a fresh variant and matching client. Run the required checks, a focused smoke test, and then the intended comparison. Keep binaries/manifests matched across all conditions. Archive configuration, source hashes, executable hashes, source timing, client events, metrics, process samples, and failures. Retain old patches and accepted results as historical evidence.

Do not commit binaries, temporary compiler caches, private TLS keys, or credentials. Original absolute paths in manifests are provenance; commands in documentation should use paths generated by the reader's build. Do not overwrite accepted archive files while tuning analysis without preserving the original outputs and explaining the change.

Useful commit landmarks for understanding the development:

| Commit | Change |
| --- | --- |
| `6ce7c6b` | Mixed multi-track load and isolation comparisons |
| `59129bb` | Patched policy selection and analysis for ICE workers |
| `588e1c0` | Cumulative DRR and payload-budget implementation |
| `0f9dfea` | Final resource types/validation cleanup; current patch hash |
| `dd6226f` | Repeated isolation dataset, figures, and evidence notes |
| `ba45373` | PR2 aligned with DRR and memory results |
| `a9bd92b` | Latest saved group readability edits before this handoff |

## 16. Suggested first day for the next teammate

1. Read Sections 1–2, 8, and 10 first. They establish the goal, current evidence, and instructor-required next milestone.
2. Build 0003 and its matching client. Run the worker smoke test or one small local comparison. Verify source timing and termination behavior before editing anything.
3. Walk through the actual source ownership paths in Section 7. Sketch the required memory layout from concrete structs and references, then have another teammate check each region and cap label against source.
4. Define the missing telemetry: unique retained payload, metadata/task counts, transport accounting, and process/job pressure. Write down what each counter means before implementing it.
5. Check PACE access and the actual resource budget. Run a short real distributed smoke, then a calibration sweep. Do not start with a large unexplained client count.
6. Use the calibration to choose a real memory-pressure comparison. Keep session and global protection questions separate before combining them with DRR.
7. Preserve the tradeoff in the final story: what memory or bandwidth is protected, whose service changes, and under what load the improvement holds.

If time is limited, prioritize a correct architecture/ownership diagram and one convincing, repeated memory-pressure comparison. Another broad timeout sweep, more tiny four-client repetitions, or an adaptive policy without a clear bottleneck experiment would leave the instructor's main concern unanswered.

## 17. Claims we can and cannot make

| Supported wording | Wording we should avoid |
| --- | --- |
| We implemented per-session byte scheduling and fixed payload reservation budgets | We completed resource isolation for all MoQT relay paths |
| DRR improved Jain fairness from about 0.646 to 0.9996 in a four-session contended local workload | DRR solved live-media latency or reduced total network traffic |
| The fixed session budget capped observed reservations at 2 MiB | Each connection consumes at most 2 MiB of physical memory |
| Median sampled peak RSS was about 18% lower in one stalled-client comparison | Memory was the bottleneck, or memory falls 18% for arbitrary workloads |
| The fixed policy preserved healthy-client delivery while ending the stalled subscription | All clients benefited without losing service |
| Earlier skip tests recovered synthetic Objects on the same subscription | Encoded video playback or a combined DRR/budget recovery policy has been demonstrated |
| The PACE launcher passed a local four-worker check | We ran on PACE or measured PACE performance |
| Summed 1,000-session reservation capacity would be about 1.95 GiB | 1,000 subscribers necessarily use about 2 GiB of relay memory |
| A global payload cap is implemented and unit-tested | Its behavior under real global memory exhaustion is validated |

## 18. Documentation cleanup to carry into the final report

The code and saved data should take precedence over shorthand in older prose. In particular:

- Correct local RSS sampling to a 250 ms target; metrics are sampled about once per second, and the PACE worker has its own roughly one-second process sampler.
- Label older dataset statements such as “DRR is not implemented” as historical to that experiment. DRR exists in 0003; it was not part of the recovery dataset.
- Update the main README's earlier-run summary when presenting the full project: the latest 20 isolation runs are additional to the 115 earlier runs.
- Explain that the historical `patches/README.md` primarily describes 0001/0002. The current patch is cumulative 0003, and the build helper's default is still 0001.
- Replace the GB-scale reservation extrapolation with measured physical-memory evidence and an explicit sharing model.
- Replace the old memory figure with the source-checked ownership/queue diagram requested by the instructor.
- Keep the live report's user edits intact. The repository Markdown/PDF are snapshots, not permission to overwrite the live document.

The project has moved beyond groundwork: the two proposed controls are implemented and have direct preliminary results. The final report still needs to demonstrate why their memory behavior matters at a meaningful resource limit, and how protecting that resource affects the service we intended to provide.
