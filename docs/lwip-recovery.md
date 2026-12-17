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


## Scoped hardware loss harness (host tooling only)

Natural-loss 2026-12-17 v0.8.21.8 A/B: stock 2,039,046 packets with no
Wireshark recovery flags; NewReno 1,785,764 packets with two fast retries
at distinct sequence positions (140,120 bytes apart). No evidence of a
partial-ACK recovery benefit yet. All preferred heap/stack margins met;
JPEG sizes differed. Do not promote NewReno based on these runs.

`tools/controlled_loss.py` uses the authenticated 16 MiB synthetic direct
TCP endpoint rather than MJPEG to remove JPEG variability. Requires
Linux, nftables, NFQUEUE kernel support and Python NetfilterQueue (check
the distro package, or use a dedicated venv with libnetfilter-queue-dev).
No dependencies are installed automatically. Run only on the authorized
private camera with viewers/Frigate stopped. Reserve a fresh client socket
for each transfer. A uniquely named temporary IPv4 nft table queues only
the exact camera/client IP and TCP port tuple, inbound and outbound.
No routing changes, global tc, flushes, broad packet dropping or permanent
firewall changes. Queue bypass is fail-open if the listener disappears;
normal exit, Ctrl+C and SIGTERM attempt verified table deletion. Signals
are deferred during a case until cleanup can run, with bounded polling
and nft subprocess timeouts. The table name and emergency cleanup command
are printed before installation; a failed install is treated as a possible
commit, and absence is checked through the nft JSON table list. Existing
tables are not intentionally removed. If killed with SIGKILL or cleanup
fails, remove the exact printed table with
`sudo nft delete table ip TABLE_NAME` (do not flush the ruleset).
A stale table may queue a later reuse of the same tuple, so verify cleanup.

Example on installed NewReno firmware, first one no-loss trial:

    sudo python3 tools/controlled_loss.py 192.168.4.85 --expect newreno --scenario none --repeat 1 --confirm-controlled-loss

Then all scenarios:

    sudo python3 tools/controlled_loss.py 192.168.4.85 --expect newreno --repeat 3 --confirm-controlled-loss | tee benchmark-results/V08218-NEWRENO-LOSS.jsonl

Token is prompted without echo (or FASTCAM_TOKEN from the invoking
environment); no packet payload or token is written to results. The
queue sees packet headers only. JSON lines on stdout, progress on stderr.
Use unique output names to avoid overwriting existing results.
Repeat with a stock flash and `--expect stock` for the matched reference.
Firmware mode is checked before testing and between transfers.
Start after 1 MiB of TCP data at the next new full-sized MSS segment.
Patterns: no loss, single, adjacent (0/1), separated (0/2), triple (0/2/4),
first segment plus first retransmission. Retransmits are admitted after
the requested drop count. Multi-loss cases must show all intended first
drops before the first retry and within the observed original flight.
Partial ACK observations include ACK-to-retry timing and duplicate ACK
counts before the next retry. They are packet-level evidence, not direct
readouts of sender state. Report total first-drop-to-cumulative-ACK time.
Linux receive coalescing may prevent exact segment selection; do not
disable GRO globally. Split/coalesced targets, queue drops, missed
patterns, incomplete transfers or unexpected firmware are inconclusive.
The no-loss run measures harness overhead and basic connectivity.
A queue can introduce latency or alter ACK timing; compare both modes
under the identical harness and do not equate results to Wi-Fi loss.
No hardware harness run has been performed. Host CI tests parser, scoped
rules, loss selection, wraparound, partial ACK evidence and invalid cases;
actual nft/NFQUEUE compatibility must be verified on Nimbus.

## Controlled hardware comparison — 2026-12-17

v0.8.21.8, 50 ms timer, 1500 ms initial RTO, 16 MiB PSRAM direct endpoint,
MSS1440, loss armed after 1 MiB, three attempts per scenario.
Results on Nimbus:
- `V08218-STOCK-LOSS-20261217T151650Z.jsonl`
- `V08218-NEWRENO-LOSS-20261217T125931Z.jsonl`

| Scenario | Stock valid | NewReno valid | Stock median ms | NewReno median ms |
| --- | ---: | ---: | ---: | ---: |
| None | 3/3 | 3/3 | — | — |
| Single | 3/3 | 3/3 | 6.309 | 4.769 |
| Adjacent | 2/3 | 3/3 | 284.174 | 8.852 |
| Separated | 2/3 | 3/3 | 127.758 | 21.798 |
| Triple | 2/3 | 3/3 | 301.710 | 10.816 |
| Lost retransmission | 3/3 | 3/3 | 274.690 | 256.774 |

Three stock trials are inconclusive because targets were split or
coalesced; do not count them as TCP failures or include in medians.
Five of six valid stock multi-loss cases exceeded 100 ms, versus none
of nine NewReno cases (maximum 54.773 ms). NewReno partial ACK-to-next
retry observations span 1.773–8.627 ms. The stock adjacent cases include
265.187 and 268.860 ms partial ACK-to-retry delays. Packet-level timing
strongly supports the intended recovery mechanism, but does not expose
internal sender state. No-loss median throughput differs (25.791 vs
27.634 Mbps), so absolute throughput gains cannot be attributed solely
to NewReno. Small sequential samples, synthetic endpoint, host-injected
loss, not a Wi-Fi link-layer or daylight validation. Initial natural
MJPEG tests met preferred memory/stack thresholds in both modes.

Prefer the independently selectable NewReno experiment with Q14 startup
and the existing 50 ms timer for further experiments. Do not promote
stock defaults or claim general RFC conformance. Keep stock rollback.

## v0.8.21.9 — finer RTO timer experiment

Rechecked the supplied SDK archive: tcp.c, tcp_in.c, tcp_out.c and tcp.h
match the four pinned SHA-256 hashes. TCP_SLOW_INTERVAL is twice
TCP_TMR_INTERVAL; the Kconfig timer integer accepts 25 ms. tcp_alloc
initializes rto and sv from LWIP_TCP_RTO_TIME / TCP_SLOW_INTERVAL.
tcp_receive updates the established RTO from (sa >> 3) + sv, with the
existing tick-based estimator. tcp_slowtmr uses the same estimate shifted
by the existing backoff table on timeout. Therefore changing only initial
RTO would not address the established 3-tick timeout.

| Setting | Reference | Trial |
| --- | ---: | ---: |
| TCP timer | 50 ms | 25 ms |
| Slow tick | 100 ms | 50 ms |
| Initial RTO | 1500 ms (15 ticks) | 1500 ms (30 ticks) |
| Illustrative 3/6/12-tick RTO | 300/600/1200 ms | 150/300/600 ms |

The example uses a fixed estimator state (sa=7, sv=3) from prior traces;
real estimator state may change with sampling granularity. Wall-clock
timeouts also depend on timer phase, scheduler and pbuf ownership.
The local isolated stock source test verified the three-tick estimator
and two actual timeout/requeue/backoff transitions at both intervals.
The real-lwIP CI harness now runs both recovery modes at both intervals,
including the original loss tests. The firmware workflow builds the
NewReno configuration at both intervals. No estimator clamp or new
minimum RTO is introduced, no change to retry limits or backoff,
and no new SDK source edits. The smaller tick can increase timer load
and spurious retransmissions and changes timing for all camera TCP
connections, including delayed ACKs; assess control traffic as well.
It is an opt-in local-network experiment, not a standards-compliant
general RTO recommendation.

Hardware protocol (pending):
1. Build v0.8.21.9 with Q14 startup, NewReno, `net-timer50`; verify
   /api/network mode=1, timer=50, initial RTO=1500. Repeat the controlled
   scenarios on this version for a matched reference; use `--expect-timer
   50`. Preserve the prior v0.8.21.8 results as historical comparison.
2. Clean build/flash with identical settings and `net-timer25` last,
   NewReno source patch unchanged. Verify mode=1, timer=25, initial
   RTO=1500. Run identical scenarios using `--expect-timer 25`. JSON
   records verified timer and initial RTO; mismatches abort before
   injection. Use separate timestamped result files.
3. Compare valid loss distributions, especially lost retransmissions;
   confirm complete transfers and zero uncontrolled queue drops.
   Invalid split/coalesced cases remain inconclusive. Compare no-loss
   throughput, repeat in reverse order if network conditions differ.
4. Before promoting timer25, run no-loss sustained MJPEG with PCAP and
   check spurious retransmissions, slow writes, FPS, CPU, heap, DMA,
   stack, reconnects and control/HTTP behavior. Existing preferred
   thresholds remain unchanged; revert to timer50 if unstable.
   Daylight/fidelity and broader protocol validation remain outstanding.

Only if granularity is insufficient should a separate source-pinned
estimator/floor or retransmission-backoff experiment be considered.
Do not stack such a change with timer25 in the initial A/B.


## Timer25 hardware outcome (2026-12-17)

Matched v0.8.21.9 NewReno synthetic tests: timer50 30/30 valid, timer25
29/30 (one split/coalesced trial). Median lost-retransmission recovery
276.238 -> 164.314 ms, subsequent wait 270.343 -> 151.450 ms.
No-loss throughput 28.125 -> 25.849 Mbps (sequential runs).
Timer25 dark 3 x 600 s: median 14.854 FPS, 10 slow successful writes,
CPU1 mean 65.0%, 49 EOF events, one still-capture HTTP 503. Historical
v0.8.21.8 NewReno timer50 had 14.880 FPS, 31 slow writes, CPU1 42.7%,
9 EOF events. JPEG sizes and network conditions differed; not a matched
streaming A/B. Timer25 PCAP 2,002,593 packets includes 15 Wireshark-classified
spurious retransmissions in one ~8.85 ms burst. No evidence of continuous
retransmission overhead. Cause and exact sender timer state unconfirmed.
Keep timer50 as preferred experimental reference; timer25 stays opt-in.
Move to lifecycle and camera integrity, not further global timer reduction.
