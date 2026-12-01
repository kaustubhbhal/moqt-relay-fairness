# Can a slow viewer stay live without taking over the relay?

**Yes in our four-viewer test, when the publisher provides independently decodable pictures that the relay can forward separately.** One viewer requested four tracks and three viewers requested one each. Together they asked for 28 Mbit/s from a relay capped at 12 Mbit/s. The modified relay gave up superseded pictures and kept delivering current pictures on all seven subscriptions. We tested sustained overload, a reader that paused for two seconds, and a viewer whose downstream link was capped at half its requested bitrate.

## What we changed

Our previous relay divided outgoing bytes using per-session deficit round robin (DRR) and enforced session and global byte caps. It could split capacity fairly while spending nearly all of it on late media. The new opt-in `latest` policy changes **which subgroup the relay admits for transmission**, before DRR schedules its bytes.

Each downstream connection has one forwarding permit shared across its eligible subscriptions. A track first waits for work without holding a media reader. When it gets its turn, it takes the newest subgroup from the shared track cache. While it waits, newer arrivals can replace older ones without creating a forwarding task for each one. The permit returns when forwarding finishes. That subscription waits for acknowledgment or expiry before opening its next stream. Other subscriptions on the session can use the returned forwarding turn. A blocked connection has its own permit, so it cannot hold up another viewer's turn.

The global Object budget, the per-session group allowances and DRR remain active. Within a live session, ready subscriptions line up for the permit. This evaluation used equal track priorities. The relay enables this policy on downstream subscriptions that supply a positive delivery timeout. It does not inspect JPEG contents, transcode media, change Object identities, or require a viewer to reconnect. The publisher chooses where the independent subgroups start. This distinction matters because a relay cannot simply omit arbitrary Objects from the middle of a reliable subgroup and finish it as if it were complete. [Pinned MoQT draft, sections 2.2 and 10.4.3](https://www.ietf.org/archive/id/draft-ietf-moq-transport-16.html#section-10.4.3)

## How we decided whether a viewer stayed live

Each 12-second trial used real QUIC on one Apple M2 Pro with 16 GiB RAM. The publisher sent 30 pictures/s per track. We generated a one-second loop of 30 distinct JPEGs, decoded all 30 with FFmpeg, and timestamped each publication. Each receiving client verified the exact JPEG bytes against the expected frame for that sequence. We padded each Object to 16,666 bytes to keep the offered load equal across policies. Reported Mbit/s includes padding. Fresh frames/s counts verified pictures.

We discarded the first two seconds. A picture counted as fresh if it arrived within **150 ms** of publication and advanced the track's sequence. Before running the comparison we set two service targets for **each of the seven subscriptions**. It had to average at least **four fresh frames/s** while its reader was active and go no more than **500 ms without a fresh frame**. We counted silence at the beginning and end of every active interval. A client error, terminated subscription, or changed connection or subscription identity failed the trial. For a paused reader we excluded only its deliberate two-second stop and required the first recovery frame to have been published after it resumed. Other viewers were evaluated throughout.

The timing measures when a verified frame becomes available to the application. We also calculated a conservative estimate of the fraction of active time a displayed picture could remain under 150 ms old as it aged between arrivals. These measurements do not include a physical display or decoder delay. A passing track can have a displayed picture older than 150 ms between fresh arrivals.

## Results at 16 MiB per session and 16 MiB globally

The table gives the worst observation across the three repeats and all seven tracks in each passing case. The bandwidth-limited viewer was one of the single-track subscribers. A local UDP link serialized its downstream packets at 2 Mbit/s through an 8 KiB queue. Its ACK path and the other viewers' paths remained unrestricted.

| Source layout and workload | All tracks passed | Lowest fresh frames/s on any track | Longest gap on any active track | Last paused track back to fresh media |
| --- | ---: | ---: | ---: | ---: |
| One frame per group, steady overload | 3/3 | 6.8 | 194 ms | — |
| One frame per group, four-track viewer paused | 3/3 | 6.5 | 211 ms | 211 ms |
| One-second groups, independent frame subgroups, steady overload | 3/3 | 6.7 | 200 ms | — |
| One-second groups, independent frame subgroups, four-track viewer paused | 3/3 | 6.6 | 199 ms | 198 ms |
| One frame per group, one viewer on a 2 Mbit/s link | 3/3 | 7.8 | 231 ms | — |

The **2 Mbit/s viewer itself received 11.2–11.4 fresh frames/s** across the three trials. The lower minimum in that row belongs to one of the four tracks sharing another viewer's session. All 15 passing trials retained their original connections and subscriptions. At the most constrained individual track, the estimated fraction of active time with a picture under 150 ms old was about 60%. The tradeoff is lower frame rate. The policy kept new video arriving while full-rate delivery exceeded the link capacity.

**Memory and bandwidth moved together.** In the paused, one-frame-per-group comparison, ordinary DRR completed two trials and lost a client in the third. In both completed trials, shared stored payload peaked at 8.13–8.22 MiB and timely aggregate delivery after warmup was zero. The live policy completed all three, held peak stored payload to 0.111 MiB and delivered 11.49–11.56 Mbit/s of timely Object payload. Sampled relay RSS was 21.0–25.9 MiB for the live policy and 34.0–35.3 MiB for the two completed controls. RSS includes transport state and allocator overhead. The smaller store reflects fewer old groups held by forwarding tasks. [Memory ownership](relay-memory.md)

Each mark below is a fresh frame on one subscription. Both panels use the first matched pause trial. The empty rows in the top panel mean the receivers got no frames within 150 ms during the plotted interval. They still received late bytes.

![Per-track fresh frame arrivals in a matched DRR and live-admission trial](figures/live-delivery.png)

**Two controls explain the result.** With the earlier timeout-and-skip policy alone, zero of three paused trials passed. Expiring work after queuing it was insufficient. With the new policy but all 30 frames packed in one reliable subgroup per second, zero of three paused trials passed even though the JPEGs themselves were independently decodable. Making each frame a separate subgroup inside the same one-second group restored service in all three repeats. This is a source packaging requirement. Inter-frame codecs need independent join points or a suitable lower-rate representation.

The raw archives include all failed controls, client errors, and the original schedules. We count a failed run against its policy and do not impute throughput or latency for a missing client. The three 16 MiB DRR controls on the 2 Mbit/s path all ended with at least one client error. The higher-budget comparison below isolates the effect of leaving additional memory available. [One-frame groups and coarse-subgroup control](../results/live/2026-12-01/frame-groups/) · [One-second groups with frame subgroups](../results/live/2026-12-01/one-second-groups/) · [2 Mbit/s viewer](../results/live/2026-12-01/limited-link/)

**Does adding memory rescue the slow-link control?** We reran both policies at 48 MiB per session and globally, changing only those two caps. The live policy passed all three additional runs. The constrained viewer received 10.9–11.4 fresh frames/s, and the worst gap on any track was 161 ms. All three DRR controls still reported a client cancellation. This rules out raising those caps alone as a fix in this setup. The client error prevents a full-window DRR goodput comparison on the shaped path. Across both budgets, all 18 runs using latest admission and independent frame-sized subgroups passed. The three coarse-subgroup failures are reported separately above. [48 MiB limited-link control](../results/live/2026-12-01/limited-link-48/)

## Reproducing the results

Use the pinned submodule and build the matching relay and load client. The build helper prints the manifest location. The following commands use the client source hash for this revision.

```sh
git submodule update --init --recursive
python3 scripts/build_variant.py --patch patches/0005-live-group-admission.patch --build-client
manifest=.local/relay-variants/10e32ac178f388cb/clients/a083d39cc74b5cf9/build.json
python3 scripts/live_delivery.py --manifest "$manifest" --out .local/live-reproduction
python3 scripts/live_delivery.py --manifest "$manifest" --out .local/limited-link-48 \
  --cases link-drr link-latest --budget-mib 48
```

The runner defaults to three repetitions, shuffles policy order within each repetition, and writes every attempted run into its schedule. The original one-frame matrix used the `70a22cc3f56e0fa8` patch build. The final build also supports resuming at a later independent subgroup inside the same numbered group. The one-second independent-subgroup and rate-limited experiments used the final relay. Each manifest records both executable hashes and its workload configuration.

The checked-in frame fixture can be regenerated with `python3 scripts/make_live_frames.py NEW_FILE`. The raw results identify the fixture by SHA-256. JPEG decoding and byte verification establish that the frames are usable independent pictures. The source is a repeating test pattern, and the tests cover four concurrent viewers on one host. They do not establish internet-scale performance or a minimum service level on arbitrary links.

The PACE launcher accepts the same policy. Use the existing four-node workflow with `MOQT_SUBGROUP_TIMEOUT_ACTION=latest`, `MOQT_MAX_SUBGROUP_AGE_MS=145`, `MOQT_DELIVERY_TIMEOUT_MS=150`, `MOQT_FRAME_SUBGROUPS=1`, `MOQT_GROUP_FRAMES=30`, and `MOQT_FRAME_FILE` set to the absolute shared path of the fixture. Use the same 12 Mbit/s DRR, 32 KiB subgroup limit, 16 MiB budgets and four-viewer workload as the local manifest. All four worker roles passed a local check, including the paused viewer. Distributed fresh-frame metrics require verified cross-host clocks. PACE execution is pending. [Four-worker local result](../results/live/2026-12-01/four-worker-local.json) · [PACE setup](pace-ice.md)
