# PACE test cases for stock vs. our relay

When one viewer requests more tracks or stops reading, what happens to everyone else watching the same relay? We want to measure how much service those other viewers lose on stock and whether our relay reduces that loss. The [testing workbook](pace-testing-matrix.xlsx) has the settings and space for the results. These are planned experiments.

Run each of the 12 cases three times on stock and three times on ours. Switch which relay goes first across repeats. Use the same publisher, client binary, video, viewer IDs and network path for each pair. Each track carries 4 Mbps at 30 frames per second. Each frame can be delivered independently. The [PACE setup guide](pace-ice.md) describes the four-machine layout.

## Bandwidth: does one viewer asking for more tracks hurt the other three?

Use four viewers and publish four tracks for 60 seconds. Viewers 1–3 always watch track 0. Only viewer 0 changes what they request. Give both relays the same external outgoing bandwidth limit. The current launcher's application bandwidth setting is available only on ours, so the setup team needs to verify a common external limit before running these cases.

- **32 Mbps / one track each.** All four viewers watch track 0. Together they request 16 Mbps. This gives us their normal delivery rate with bandwidth to spare.
- **32 Mbps / one four-track viewer.** Viewer 0 watches all four tracks, bringing total demand to 28 Mbps. This checks whether requesting extra tracks affects the other three even when the link should have room. Verify that the traffic fits after protocol overhead.
- **12 Mbps / one track each.** All four viewers watch track 0 again. Their 16 Mbps demand now exceeds the link. This measures how each relay shares bandwidth when viewers make equal requests.
- **12 Mbps / one four-track viewer.** Viewer 0 watches all four tracks on the same 12 Mbps link. Compare viewers 1–3 against the previous case. The drop in their fresh frames per second tells us what the extra subscriptions cost those viewers on each relay.

## Memory: what does a paused viewer cause the relay to hold?

Use eight viewers for 60 seconds, give the relay plenty of memory and leave the link open. Viewers 4–7 keep watching track 0 in every case. Check that the publisher, link and client machines can sustain each workload with everyone reading.

- **Shared track / everyone watches.** All eight viewers watch track 0 continuously. This measures how much memory the relay uses to serve eight connections sharing the same media.
- **Shared track / four viewers pause.** Viewers 0–3 stop reading from second 20 to second 30. Compare with the previous case to see how much memory the pause adds and whether viewers 4–7 lose fresh frames.
- **Four tracks / everyone watches.** Viewers 0–3 each watch all four tracks. Viewers 4–7 stay on track 0. This measures the cost of the extra subscriptions while everyone keeps up.
- **Four tracks / four viewers pause.** The same four multi-track viewers pause from second 20 to second 30. Compare with the previous case to measure the cost of pausing with four tracks. Compare with the shared-track pair to see whether the extra tracks make that cost larger.

## Choose the workload for the larger memory test

> **Use staggered stalls for GiB scale.** Stock pins at most 128 subgroups per stalled subscription, and viewers that pause together share them, so the pauses below plateau far under 1 GiB. Viewers that stall a few seconds apart pin separate media. [Making the relay run out of memory](relay-out-of-memory.md) gives the measured growth rate, the `--stall-stagger` workload and `scripts/submit_memory_pair.sh` for the memory-limit comparison.

Reuse the stock result from **Four tracks / four viewers pause**. Record peak relay RAM (RSS) and, if available, peak unique media bytes retained. If more scale is needed and the link and generators have room, try eight published tracks, then sixteen. Keep the eight viewers, ten-second pause and 60-second duration fixed. Viewers 0–3 subscribe to every published track, and viewers 4–7 stay on track 0. These optional sizing runs are separate from the 12 comparisons.

Select one measured workload in the workbook. Use the first feasible one near 1 GiB of measured memory, or the largest feasible one if the measurements plateau below that. Report which counter reached the observed peak. At 16 tracks, a ten-second pause spans only about 76 MiB of newly published media. A 1 GiB RSS measurement alone cannot tell us how much of it was retained video.

Choose two enforceable memory limits for the relay alone. The roomy limit should leave headroom. Choose the tight limit near the measured working set and above clean startup. Record their exact values in GiB and use the same pair for both binaries. Keep publisher and client resources fixed.

## Memory pressure: does our relay protect the viewers who keep watching?

Use the workload selected above for all four cases. The pause cases use its recorded pause interval. Compare the same viewer IDs over that interval in the continuous cases too.

- **Roomy memory / everyone watches.** All eight viewers read continuously at the selected track count. This establishes how smoothly both relays deliver the larger workload with memory to spare.
- **Roomy memory / half pause.** Viewers 0–3 pause while viewers 4–7 keep watching. This shows how much memory the relay holds and how much delivery changes from the pause alone.
- **Tight memory / everyone watches.** Repeat the first case with only the relay's memory limit lowered. This tells us whether the tighter limit already affects viewers before anyone pauses.
- **Tight memory / half pause.** Repeat the same pause under the tight limit. Compare viewers 4–7 with the tight continuous case on each relay, then compare that loss with the roomy pair. This is the main test of whether our policy protects other viewers when memory is scarce.

## Numbers to bring back

- **For each run**, save the run ID, relay build, exact settings, raw logs and outcome, including any failures. Record peak relay RSS, peak relay-cgroup memory, the enforced limit, memory stall time and reclaim or out-of-memory events where available. Record peak unique stored media separately when the relay exposes it. Count shared bytes once and leave unsupported measurements blank.
- **For bandwidth**, report payload Mbps for each viewer summed across their tracks, aggregate timely Mbps and Jain's fairness index across viewers. Keep the three unchanged viewers visible individually so one struggling viewer does not disappear into an average.
- **For delivery**, record fresh frames per second, longest gap between fresh frames and P99 frame age for each viewer and track. A fresh frame advances the sequence and arrives within 150 ms of publication. Check cross-machine clocks before using frame ages. After each pause, measure time to the first fresh frame published after the viewer resumed on the same subscription. Record disconnects and viewers who never recovered.
- **For the final comparison**, line up relay memory and stalls with delivery before, during and after the pause. Report the three paired results and their median. The result we care about is how much service the viewers who kept watching lost on each relay under the same memory limit.
