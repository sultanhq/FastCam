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

## v0.8.21.8 experiment

This is an independently selectable, source-pinned NewReno-style prototype,
not a claim of complete RFC 6582 conformance. Reference:
https://www.rfc-editor.org/rfc/rfc6582.html (section 3.2).

For established local port 81 connections, save an exclusive recovery
boundary on fast retransmit, distinguish partial/full ACKs, deflate cwnd
on partial ACK, requeue the earliest remaining segment after pruning both
queues, reset the timer on the first partial ACK only, and exit on full
ACK or committed RTO. Use wrap-safe sequence comparisons. A boundary
validity bit prevents a stale sequence from suppressing recovery forever.
The PCB allocation already zeroes all fields. A full ACK uses the
conservative bounded flight-size exit window. The existing Nagle override
for TF_INFR allows retransmission. Additional duplicate ACKs while in
recovery inflate cwnd. Do not inflate on duplicate ACKs blocked by the
post-recovery boundary. Retain retry accounting and RTO estimation on
partial ACKs; many partial retransmissions may therefore hit the existing
retry limit. No changes to timer interval, initial RTO, backoff or SDK
configuration. Existing busy pbuf handling is used; if a requeued segment
fails to output, preserve ordering when the timeout moves remaining
unacked segments back to unsent. Other ports retain stock behavior;
the PCB layout changes for all connections in a patched build.

Host harness compiles the exact pinned SDK TCP implementation, actual
pbuf/memp/queue/output code and real tcp_slowtmr. Synthetic cumulative
ACKs and a fake netif provide repeatable faults without touching Nimbus
networking. The fixture starts with a real allocated PCB in an established
state, not a real peer handshake. Exercises no loss, single loss, adjacent
and separated gaps, wraparound, full ACK, timer preservation, busy pbuf,
output failure, lost retransmission, duplicate ACK guard after timeout
and a non-video port. Tests verify source round trip and reject unknown
files. Host IPv4/no-SYS/no-checksum configuration is not the ESP32 Wi-Fi
port; on-device build, handshake/teardown, window variation, memory,
interoperability, sustained performance and actual packet-loss validation
remain necessary. CI compiles the patched firmware separately, retains
stock smoke and full regression workflows. The UART trace patch is
mutually exclusive with this prototype.

Hardware A/B (not performed): use fresh v0.8.21.8 stock and NewReno
containers/builds with the same Q14 startup profile and bounded stall
metrics. Confirm recovery mode from /api/network; compare 3 x 600 s
UXGA Q10/24MHz/15fps dark streams, PCAP with verified nonzero capture
and no kernel drops, identical scene and guard thresholds. Controlled
loss should use a dedicated isolated test interface/namespace or access
point and never host-wide traffic shaping. Do not assume a reduction in
RTO stalls caused by ACK loss or lack of three duplicate ACKs.
