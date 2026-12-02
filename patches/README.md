# Experimental relay patch

`0002-same-subscription-recovery.patch` is a **cumulative alternative** to 0001, based on the same pinned upstream revision. Apply either patch to a clean upstream checkout; do not apply them in sequence. It adds a skip action and precise receiver stream-reset errors. Build it together with the compatible load client:

```bash
python3 scripts/build_variant.py --patch patches/0002-same-subscription-recovery.patch --build-client
```

Use the resulting manifest's `binary` and `client_binary` for the entire comparison, including baseline and termination controls. The `live-resync` Cargo feature is for this isolated patched client; building that feature against the unchanged stock vendor library is not supported. See `docs/live-recovery-experiments.md` for policy semantics and commands.

`0001-egress-cap-and-subgroup-timeout.patch` applies to the exact vendor revision `3b2b584b47e4a18f3a6bf48dc9a665c736743443`. It adds:

- `--egress-mbps`: one aggregate outgoing UDP-payload token bucket for the relay endpoint.
- `--egress-burst-bytes`: bucket capacity, default 65,536 bytes.
- `--max-subgroup-age-ms`: optional deadline from the relay's observation of a subgroup to its FIN acknowledgment.

The same patched binary supports both the capped baseline (timeout absent) and capped policy (timeout enabled). The default forwarding path remains unchanged when the timeout is absent. The original `vendor/moq-rs` checkout and initial results remain unchanged.

Build with `python3 scripts/build_variant.py`. The script creates a patch-identified checkout under `.local/relay-variants/`, verifies the exact applied diff, builds with the pinned toolchain, and prints the executable and build-manifest paths. It refuses to replace unexpected edits in an existing checkout.

Pass the executable with `scripts/run_local.py --relay-binary PATH --variant-build-manifest BUILD_JSON`, plus the desired cap and timeout flags. Add `--allow-policy-termination` to both compared conditions so an actual `TOO_FAR_BEHIND` response is recorded as an outcome. Other errors still fail the run.

The cap includes all outgoing UDP payload, including encrypted media, QUIC headers, ACKs, control messages, and retransmissions. It excludes IP/Ethernet overhead and does not implement per-connection fairness. No additional packet queue is created by the wrapper. GSO is disabled in both capped conditions.

The timeout is a fixed forwarding-lifetime policy. It does not measure the source live edge and is not a strict memory limit. It also includes time waiting for the source to finish a subgroup: a three-second timeout is inappropriate for a source that deliberately keeps each subgroup open longer than three seconds. The experimental source closes a subgroup approximately every second.

Expiry uses the existing subscription terminal path and stream-reset guards. It does not automatically reconnect the subscriber. Analysis must retain terminated clients with zero further delivered bytes through the planned end of the experiment and report termination separately from healthy-client performance.

## Measured session isolation

Apply `0004-measured-session-isolation.patch` alone to the pinned upstream revision. It includes DRR, group and Object admission modes, received-payload gauges, the control-status fix, and the finite storage replay. The [experiment guide](../docs/final-experiments.md) gives the build command, exact configurations and raw measurements.

## Live forwarding

Use cumulative `0005-live-group-admission.patch` on the pinned upstream revision to enable opt-in newest-subgroup admission. The [live delivery guide](../docs/live-under-overload.md) covers the policy, workload and source layout required for the measured result.

The 0005 client treats a receive writer losing its cached subgroup reader as
local to that stream. An older subgroup can be superseded while its task is
still active, or arrive after the cache has moved past it. Neither case should
tear down the subscription. Changes to cache ordering, budget enforcement, and
the one-stream controls used by older experiments are out of scope.

Build the relay and matching fixed client with
`python3 scripts/build_variant.py --patch patches/0005-live-group-admission.patch --build-client`.
Keep archived results pinned to their recorded patch/build hashes. For the
pre-fix 0005 patch, use commit `21a42d846de12efe2660b1437caefaadb62bc1ed`
(patch SHA-256 `10e32ac178f388cb3e032f807e855960f5740efbce670335a196520ba2fee730`).

## Bounded watch wakers

Cumulative `0006-bounded-watch-wakers.patch` is 0005 plus one change in `moq-transport/src/watch/state.rs`. Apply it alone to the pinned upstream revision. The watch state deduplicated waiting tasks with `Waker::will_wake`, which also compares vtable addresses. A generic waker vtable can be duplicated across codegen units, so a clone of the same task's waker failed that comparison and every poll appended another waker. The list drains only when the state changes. A stalled subscription under `skip` expires work every 145 ms without ever opening a stream, so its forwarder kept polling unchanged state: about 45 KiB/s of growth per stalled 16-track viewer. A non-null data pointer now identifies the task. The [out-of-memory guide](../docs/relay-out-of-memory.md#our-relay-leaked-while-viewers-were-stalled) has the heap evidence and before/after measurements.

Build with `python3 scripts/build_variant.py --patch patches/0006-bounded-watch-wakers.patch --build-client`. Archived 0005 results stay pinned to their recorded patch hashes.
