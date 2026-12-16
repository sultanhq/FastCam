# lwIP recovery investigation (ESP-IDF 5.4.2)

Source reviewed from the SDK archive supplied from Nimbus. Exact source SHA-256
values are checked by tools/lwip_recovery.py. The archive excludes SDK commit
metadata and upstream lwIP unit-test sources; do not infer the esp-lwIP commit
from the image tag alone.

## Findings

* tcp_in.c:1254–1261 exits TF_INFR on every advancing ACK; 1267 and
  1382 recompute RTO from sa and sv. 1304–1313 removes acknowledged segments
  from both unacked and unsent; 1317–1321 restarts/stops timer.
* tcp_out.c:1728–1777 requeues the first unacked segment. It can return
  ERR_VAL if a network-interface pbuf is busy. 1787–1818 enters fast recovery
  only after successfully requeuing. tcp_out.c:1635–1679 refuses timeout
  recovery if any outstanding pbuf is busy; otherwise moves all unacked
  segments onto unsent.
* tcp.c:1280–1323 increments rtime and applies backoff to estimated RTO.
  tcp_backoff starts 1,2,3,4,5,6,7. tcp_priv.h:125 defines slow timer as
  twice the timer interval: 100ms for our 50ms configuration. tcp.c:1942–1943
  initializes RTO and variation from configured initial timeout, not a fixed
  established-connection timeout.
* tcp_out.c:1673 sets TF_RTO but does not explicitly clear TF_INFR; any
  NewReno implementation must address the transition deliberately.
* Three pcap incidents show 286/294/342ms between fast retransmit and next
  retransmit. Later diagnostic captures show 801/600ms between repeated
  retransmissions of the same sequence. These are consistent with timeout
  recovery/backoff but do not establish the exact internal state or why
  packets were missing.

## Experimental instrumentation

Use a disposable espressif/idf:v5.4.2 container. Run
`python tools/lwip_recovery.py trace` inside the container after applying
net-preferred and net-stall and before building. This is a source patch,
not a sdkconfig profile. It changes no TCP decision, timer or PCB layout.
Use `stock` to reverse or `check-stock` / `check-trace` to verify.
Unknown SDK files fail closed. No original SDK sources are redistributed.
Each site logs at most 16 events per boot for established TCP connections
on local port 81; reconnecting does not replenish the budget. Output begins
FC_TCP and includes the remote port, absolute sequence numbers, coarse
TCP tick, RTO, rtime, retry count, estimator, congestion windows and flags.
rto-commit records before incrementing nrtx and sending; fast-entry records
after queueing, not proof of delivery. recovery-ack is an advancing ACK
while TF_INFR is set, not proof of a partial ACK against a saved recovery
boundary. tcp_ticks has 100ms granularity. Serial printing in TCP/IP context
can perturb recovery timing. This is not a production profile or a complete
event log. Compare with pcap sequence/port, not host timestamps alone.
Wi-Fi link-layer loss remains unmeasured. Firmware version stays 0.8.21.6
until a separately versioned behavior change.

## NewReno follow-up

Implement RFC 6582 in an independent opt-in patch, with recovery boundary
initialized at connection setup, wrap-safe comparisons, duplicate-ACK
entry guard, partial ACK window deflation and requeue only after acknowledged
segments are freed from both queues, first partial ACK timer reset and
subsequent ACK timer preservation, full ACK exit, timeout exit, and safe
fallback when the network driver owns a pbuf or output fails. Avoid blindly
resetting nrtx or RTT state on partial ACKs. Verify retransmitted data passes
window and Nagle checks. Review both active and passive connection setup,
PCB teardown/reuse and all RTO paths. Do not alter the global initial RTO as
a substitute for established-connection recovery.

Before enabling: use a deterministic isolated loss harness with real lwIP
queue/timer code (not a model alone), testing single, adjacent and separated
loss, duplicate ACK, wraparound, full and partial ACK, busy pbuf, failed
output, timeout during recovery, and lost retransmission. Record no-loss
throughput, recovery time, retransmission count, congestion-window behavior,
heap and DMA margins; keep stock reference and reversible patch. Do not
apply global traffic shaping on Nimbus. Hardware acceptance uses matched
darkness and daylight workloads with 15 FPS target and existing guards.
