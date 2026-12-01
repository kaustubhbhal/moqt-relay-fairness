# Where the relay keeps media

Consider two subscribers on separate QUIC connections watching the same track. A is sending group 42. B still has work outstanding for group 41. This snapshot shows **who keeps those two groups alive at that instant**. Solid lines are application references. Dashed lines connect transport handles and their endpoint. The numbers inside the two groups are example payload lengths.

![Two independently scheduled connections reference one track cache and two shared media groups. B owns the last reader for the older group. Each connection has its own QUIC send state.](figures/relay-ownership.svg)

In this snapshot the Object store holds **384 KiB**. If B releases its last reader of group 41 and no Object reader survives, 256 KiB leaves the store. If A and B both hold group 42, releasing B's reader for that group frees zero payload bytes while A or the cache still holds it. Multiplying subscriber count by a per-session allowance cannot tell us which case we are in.

| Region and owner | Contents and lifetime | What we bound or measure |
| --- | --- | --- |
| Publisher process | The generator creates each synthetic Object and its timestamp. The relay receives the Object over QUIC. There is no original media file in the relay for this workload. | Excluded from relay RSS. |
| Shared track and subgroup state | A track retains its latest subgroup reader. Group state owns Object readers. Each Object owns a vector of received byte chunks. Cloning a reader shares this storage. An Object reader can outlive its parent group. | The new stored-payload gauge counts chunk lengths once at insertion and releases the charge when the Object state drops. It excludes capacity around slices and independently exported byte handles. |
| Shared ingress budget | Group mode reserves the subgroup maximum before admitting payload. Object mode reserves each Object's declared length before accepting its chunks. The Object's readers share its lease. Both modes enforce the same per-subgroup maximum. | Global reservation high-water mark and rejection count. On the instrumented receive path, bytes in the Object store ≤ global reserved bytes ≤ the configured finite global cap. |
| Per-session application work | Each subscription needs a cache allowance. Each active forwarding task needs a subgroup allowance and holds a reader. All tracks on one connection compete for the same session budget and DRR credit. | With a 512 KiB subgroup maximum, a 2 MiB session budget permits four simultaneous allowance units. One subscription uses one of those units for its cache. A refusal can end the affected subscription. |
| Per-subscription forwarding and acknowledgment queues | The forwarder can have up to 128 concurrent subgroup tasks and 1,024 pending FIN-ACK waits. A completed forwarding task releases its session lease. The FIN-ACK queue retains stream handles until acknowledgment or reset. | These are counts per subscription. A FIN-ACK entry does not represent another full application subgroup. |
| QUIC and kernel networking | Quinn manages each connection's send streams, retransmittable data and ACK ranges. The endpoint uses UDP socket buffers in the kernel. | Userspace QUIC allocations contribute to relay RSS. Kernel socket buffers are outside it. The application caps do not establish a total per-connection or machine-memory maximum. |

A **16 MiB global budget** bounds application payload retained in the instrumented store even if many sessions share it. A **16 MiB session budget** bounds that connection's conservative application reservations. Adding those two numbers would double-count some media. Process RSS also includes connection and task metadata, runtime stacks, library allocations and allocator overhead. In the six tighter-budget QUIC runs, the store peaked at 15.99 MiB and sampled process RSS peaked between 41.39 and 45.44 MiB. We did not measure a maximum for all memory attributable to a single connection.

## Checking the diagram against the implementation

All paths below are inside the source tree created by the [cumulative relay patch](../patches/0004-measured-session-isolation.patch). The editable [Graphviz drawing](figures/relay-ownership.dot) produces the SVG above.

- `moq-transport/src/serve/subgroup.rs` contains the latest-subgroup reference, Object reader vector, chunk insertion and group/Object reservation lifetimes. `serve/stored_payload.rs` maintains the current and peak chunk-byte counts.
- `moq-relay-ietf/src/producer.rs` acquires the cache allowance. `resources.rs` constructs one budget and scheduler handle per connection and installs the global receive policy.
- `moq-transport/src/session/subscribed.rs` owns the forwarding futures and FIN-ACK waiters. `session/writer.rs` applies DRR to application writes. `session/subscriber.rs` checks the declared Object size before reading payload chunks.
- In the pinned Quinn dependency, `quinn-proto/src/connection/send_buffer.rs` owns unacknowledged byte segments and tracks retransmission ranges. These transport structures explain why freeing the last application reader need not produce an immediate equal drop in RSS.
