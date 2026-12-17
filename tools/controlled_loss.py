#!/usr/bin/env python3
"""Explicitly authorized, per-connection IPv4 loss tests for FastCam port 81.

Linux nftables + python-netfilterqueue. No interface-wide loss or payload logs.
Run on an idle camera you own, with Frigate/viewers stopped.
"""
import argparse
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
import getpass
import http.client
import ipaddress
import json
import os
from pathlib import Path
import secrets
import select
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

from network_benchmark import PAYLOAD, read_json

MASK = (1 << 32) - 1
PATTERNS = {
    "none": (), "single": (0,), "adjacent": (0, 1),
    "separated": (0, 2), "triple": (0, 2, 4), "retry-loss": (0,),
}
MAX_EVENTS = 2048


@dataclass(frozen=True)
class Packet:
    src: str
    dst: str
    sport: int
    dport: int
    seq: int
    ack: int
    flags: int
    length: int


def parse_packet(raw):
    # NFQUEUE begins with an IP header, not Ethernet. The copy range need
    # only contain headers: the original IP total length supplies data size.
    if len(raw) < 40 or raw[0] >> 4 != 4 or raw[9] != 6:
        raise ValueError("Expected IPv4 TCP")
    ihl = (raw[0] & 15) * 4
    total, frag = struct.unpack_from("!H2xH", raw, 2)
    if ihl < 20 or frag & 0x3fff or len(raw) < ihl + 20:
        raise ValueError("Invalid or fragmented IPv4 TCP")
    sport, dport, seq, ack = struct.unpack_from("!HHII", raw, ihl)
    thl = (raw[ihl + 12] >> 4) * 4
    if thl < 20 or total < ihl + thl or len(raw) < ihl + thl:
        raise ValueError("Invalid TCP header")
    return Packet(socket.inet_ntoa(raw[12:16]), socket.inet_ntoa(raw[16:20]),
                  sport, dport, seq, ack, raw[ihl+13], total-ihl-thl)


class LossPlan:
    def __init__(self, scenario, mss=1440, warmup=1024*1024):
        self.scenario, self.mss, self.warmup = scenario, mss, warmup
        self.base = None
        self.high = 0
        self.ack_high = 0
        self.targets = {}
        self.attempts = Counter()
        self.events = []
        self.errors = []
        self.packets = 0
        self.done = False
        self.first_retry_high = None

    def reject(self, reason):
        if reason not in self.errors:
            self.errors.append(reason)

    def event(self, kind, offset, length, now, **extra):
        if len(self.events) >= MAX_EVENTS:
            self.reject("event limit exceeded")
        else:
            self.events.append(dict(kind=kind, offset=offset, length=length,
                                    seconds=now, **extra))

    def relative(self, seq):
        return (seq - self.base) & MASK

    def receive(self, p, inbound, now):
        """Return True only for intentionally dropped data packets."""
        self.packets += 1
        if inbound and p.flags & 0x12 == 0x12:
            base = (p.seq + 1) & MASK
            if self.base is not None and self.base != base:
                self.reject("unexpected new SYN/ACK")
            self.base = base
            return False
        if self.base is None or self.done:
            return False
        if not inbound:
            if p.flags & 0x10:
                ack = self.relative(p.ack)
                if ack > PAYLOAD + 65536:
                    self.reject("invalid cumulative ACK offset")
                    return False
                if self.targets and ack >= min(self.targets):
                    self.event("ack", ack, 0, now,
                               duplicate=ack == self.ack_high)
                self.ack_high = max(self.ack_high, ack)
                if self.targets and ack >= max(self.targets)+self.mss:
                    self.done = True
            return False
        if p.length == 0:
            return False
        pos = self.relative(p.seq)
        if pos+p.length > PAYLOAD+65536:
            self.reject("invalid data offset")
            return False
        prior = self.high
        self.high = max(self.high, pos+p.length)
        # Only arm on a new full-size segment in normal forward progress.
        if (not self.targets and PATTERNS[self.scenario] and
                pos >= self.warmup and pos == prior and p.length == self.mss
                and not self.errors):
            self.targets = {pos + i*self.mss: 1 for i in PATTERNS[self.scenario]}
            if self.scenario == "retry-loss":
                self.targets[pos] = 2
            self.event("armed", pos, p.length, now)
        if not self.targets or self.errors:
            return False
        overlaps = [t for t in self.targets if pos < t+self.mss and pos+p.length > t]
        if overlaps:
            if len(overlaps) != 1 or pos != overlaps[0] or p.length != self.mss:
                self.reject("target was split or coalesced; no further drops")
                return False
            self.attempts[pos] += 1
            attempt = self.attempts[pos]
            if attempt > 1 and self.first_retry_high is None:
                self.first_retry_high = prior
            drop = attempt <= self.targets[pos]
            self.event("drop" if drop else "retry", pos, p.length, now,
                       attempt=attempt, observed_high=prior)
            return drop
        if pos >= prior and self.first_retry_high is None:
            self.event("forward", pos, p.length, now)
        return False

    def summary(self):
        drops = [e for e in self.events if e["kind"] == "drop"]
        retries = [e for e in self.events if e["kind"] == "retry"]
        acks = [e for e in self.events if e["kind"] == "ack"]
        first = min((e["seconds"] for e in drops), default=None)
        completion = next((e["seconds"] for e in acks
                           if self.targets and e["offset"] >= max(self.targets)+self.mss), None)
        valid = not self.errors and self.base is not None
        same_window = False
        partial = []
        if self.scenario != "none":
            valid = (valid and bool(self.targets) and self.done and
                     all(self.attempts[t] > n for t,n in self.targets.items()))
            # All original drops must have occurred before the first retry
            # for an interpretable multi-loss recovery window.
            first_original = [e for e in drops if e["attempt"] == 1]
            first_repeat = min((e["seconds"] for e in drops+retries
                                if e["attempt"] > 1), default=None)
            same_window = (first_repeat is not None and
                           len(first_original) == len(self.targets) and
                           all(e["seconds"] < first_repeat for e in first_original) and
                           self.first_retry_high is not None and
                           max(self.targets)+self.mss <= self.first_retry_high)
            if len(self.targets) > 1:
                valid = valid and same_window
            # A receiver ACK pointing at a later dropped segment followed
            # by that segment's retry is the observable partial-ACK pattern.
            # It is not a readout of the sender's internal recovery state.
            for target in sorted(self.targets)[1:]:
                retry = next((e for e in retries if e["offset"] == target), None)
                earlier = next((e for e in retries if e["offset"] < target), None)
                if retry and earlier:
                    ack = next((e for e in acks if e["offset"] == target and
                                earlier["seconds"] <= e["seconds"] <= retry["seconds"]), None)
                    if ack:
                        dup = sum(e["offset"] == target and e["duplicate"] and
                                  ack["seconds"] < e["seconds"] < retry["seconds"] for e in acks)
                        partial.append(dict(offset=target,
                            ack_to_retry_ms=round(1000*(retry["seconds"]-ack["seconds"]),3),
                            duplicate_acks_after_partial=dup))
        return dict(scenario=self.scenario, valid=bool(valid), errors=self.errors,
                    targets=self.targets, dropped=len(drops), retries=len(retries),
                    same_window=same_window, partial_ack_observations=partial,
                    recovery_ms=round(1000*(completion-first),3)
                    if completion is not None and first is not None else None,
                    packets=self.packets, events=self.events)


def rules(table, local, port, camera, queue):
    # Strict literals only; exclusive reserved client socket and exact
    # bidirectional 4-tuple. No flush, NAT, forwarding, routing or tc.
    return f"""create table ip {table}
add chain ip {table} rx {{ type filter hook input priority 10; policy accept; }}
add chain ip {table} tx {{ type filter hook output priority 10; policy accept; }}
add rule ip {table} rx ip saddr {camera} ip daddr {local} tcp sport 81 tcp dport {port} counter queue num {queue} bypass
add rule ip {table} tx ip saddr {local} ip daddr {camera} tcp sport {port} tcp dport 81 counter queue num {queue} bypass
"""


def nft(*args, data=None):
    # Terminal Ctrl+C must not interrupt nft independently of Python.
    # subprocess.run waits for (or kills and reaps) the child before returning.
    return subprocess.run(["nft", *args], input=data, text=True,
                          check=True, capture_output=True,
                          start_new_session=True, timeout=15).stdout


@contextmanager
def deferred_interrupts():
    """Record SIGINT/SIGTERM until the current case's cleanup is finished."""
    pending = False

    def record(signum, frame):
        nonlocal pending
        pending = True

    def check():
        if pending:
            raise KeyboardInterrupt

    signals = (signal.SIGINT, signal.SIGTERM)
    previous = {s: signal.getsignal(s) for s in signals}
    try:
        for s in signals:
            signal.signal(s, record)
        yield check
        check()
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)


def table_exists(table):
    entries = json.loads(nft("-j", "list", "tables"))["nftables"]
    return any(e.get("table", {}).get("family") == "ip" and
               e["table"].get("name") == table for e in entries)


@contextmanager
def temporary_table(table, data):
    # Never remove a table that was present before our attempt.
    if table_exists(table):
        raise RuntimeError("Generated table already exists; refusing to use it")
    print(f"Temporary table: {table}; emergency cleanup: sudo nft delete table ip {table}",
          file=sys.stderr, flush=True)
    try:
        # Enter the cleanup scope BEFORE invoking nft: a failed/interrupted
        # command is not proof that the kernel did not commit the transaction.
        nft("-f", "-", data=data)
        yield
    finally:
        try:
            if table_exists(table):
                try:
                    nft("delete", "table", "ip", table)
                except (subprocess.SubprocessError, OSError):
                    # A failed delete can also have committed; verify below.
                    if table_exists(table):
                        raise
            if table_exists(table):
                raise RuntimeError("Temporary table still present after cleanup")
        except Exception:
            print(f"CLEANUP FAILED: sudo nft delete table ip {table}",
                  file=sys.stderr, flush=True)
            raise


def queue_stats(number):
    # Linux nfnetlink_queue: queue num, peer portid, queue total,
    # copy mode, copy range, kernel drops, userspace drops, sequence.
    for line in Path("/proc/net/netfilter/nfnetlink_queue").read_text().splitlines():
        cols = line.split()
        if len(cols) >= 8 and int(cols[0]) == number:
            return int(cols[5]), int(cols[6])
    raise RuntimeError("NFQUEUE counters unavailable")


def transfer(sock, host, token, memory, result):
    start = time.monotonic()
    try:
        sock.connect((host, 81))
        request = (f"GET /api/network-benchmark?memory={memory}&transport=direct HTTP/1.1\r\n"
                   f"Host: {host}:81\r\nX-FastCam-Token: {token}\r\nConnection: close\r\n\r\n")
        sock.sendall(request.encode("ascii"))
        with http.client.HTTPResponse(sock) as response:
            response.begin()
            if (response.status != 200 or response.getheader("Content-Length") != str(PAYLOAD)
                    or response.getheader("Transfer-Encoding")):
                raise RuntimeError("Unexpected direct benchmark response")
            count = 0
            while chunk := response.read(65536):
                count += len(chunk)
            result["bytes"] = count
            if count != PAYLOAD:
                raise RuntimeError("Incomplete benchmark")
    except Exception as exc:
        # No exception text that might contain the request or token.
        result["transfer_error"] = type(exc).__name__
    finally:
        result["seconds"] = round(time.monotonic()-start, 6)


def run_case(host, token, scenario, mss, warmup, memory, timeout, NetfilterQueue):
    # Defer repeated interrupts across installation AND cleanup. Check at
    # bounded polling points, then unwind resources before raising to caller.
    with deferred_interrupts() as check_interrupt:
        return _run_case(host, token, scenario, mss, warmup, memory, timeout,
                         NetfilterQueue, check_interrupt)


def _run_case(host, token, scenario, mss, warmup, memory, timeout, NetfilterQueue,
              check_interrupt):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
        route.connect((host,81))
        local = route.getsockname()[0]
    plan = LossPlan(scenario, mss, warmup)
    table = "fastcam_loss_" + secrets.token_hex(6)
    number = 20000 + secrets.randbelow(40000)
    result = {}
    bound = False
    queue = NetfilterQueue()
    worker = None
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((local,0))
        sock.settimeout(timeout)
        port = sock.getsockname()[1]
        clock = time.monotonic()
        def callback(packet):
            drop = False
            try:
                p = parse_packet(packet.get_payload())
                inbound = (p.src,p.dst,p.sport,p.dport)==(host,local,81,port)
                outbound = (p.src,p.dst,p.sport,p.dport)==(local,host,port,81)
                if inbound or outbound:
                    drop = plan.receive(p,inbound,time.monotonic()-clock)
                else:
                    plan.reject("unexpected queued tuple")
            except Exception:
                plan.reject("packet parsing or plan error")
            if drop:
                packet.drop()
            else:
                packet.accept()
        try:
            queue.bind(number,callback,max_len=4096,range=128,sock_len=4*1024*1024)
            bound = True
            before = queue_stats(number)
            check_interrupt()
            print(f"{scenario}: dedicated {local}:{port} -> {host}:81",
                  file=sys.stderr, flush=True)
            with temporary_table(table, rules(table, local, port, host, number)):
                check_interrupt()
                worker = threading.Thread(target=transfer,args=(sock,host,token,memory,result),daemon=True)
                worker.start()
                deadline = time.monotonic()+timeout
                while worker.is_alive() and time.monotonic()<deadline:
                    check_interrupt()
                    if select.select([queue.get_fd()],[],[],0.05)[0]:
                        queue.run(False)
                if worker.is_alive():
                    plan.reject("test deadline exceeded")
                # Drain trailing ACKs without waiting indefinitely.
                until = time.monotonic()+0.25
                while time.monotonic()<until:
                    check_interrupt()
                    if select.select([queue.get_fd()],[],[],0.02)[0]:
                        queue.run(False)
                after = queue_stats(number)
                result["queue_drops"] = [b-a for a,b in zip(before,after)]
                if any(result["queue_drops"]):
                    plan.reject("uncontrolled NFQUEUE drops")
        finally:
            try:
                if bound:
                    queue.unbind()
            finally:
                if worker is not None and worker.is_alive():
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    worker.join(2)
    result.update(plan.summary())
    result["client_port"] = port
    result["valid"] = result["valid"] and result.get("bytes")==PAYLOAD and not result.get("transfer_error")
    return result


def matches_recovery_config(state, expected, timer):
    return (state.get("tcp_newreno_experiment") == expected and
            state.get("tcp_timer_interval_ms") == timer and
            state.get("tcp_initial_rto_ms") == 1500)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host",type=ipaddress.IPv4Address)
    p.add_argument("--expect",choices=("stock","newreno"),required=True)
    p.add_argument("--expect-timer",type=int,choices=(25,50),default=50,
                   help="Require the configured TCP timer interval in ms (default 50)")
    p.add_argument("--scenario",choices=("all",*PATTERNS),default="all")
    p.add_argument("--repeat",type=int,default=3)
    p.add_argument("--mss",type=int,default=1440)
    p.add_argument("--warmup",type=int,default=1024*1024)
    p.add_argument("--timeout",type=int,default=45)
    p.add_argument("--memory",choices=("psram","internal"),default="psram")
    p.add_argument("--confirm-controlled-loss",action="store_true",required=True)
    a = p.parse_args()
    if os.geteuid()!=0 or not a.host.is_private or a.host.is_loopback or a.host.is_multicast or a.host.is_unspecified:
        p.error("Root and a private unicast camera address required")
    if not 1<=a.repeat<=10 or not 536<=a.mss<=1460 or not 65536<=a.warmup<=PAYLOAD//2 or not 10<=a.timeout<=90:
        p.error("Invalid test bounds")
    try:
        from netfilterqueue import NetfilterQueue
    except ImportError:
        p.error("Install Python NetfilterQueue for the interpreter used by sudo")
    host = str(a.host)
    expected = int(a.expect=="newreno")
    before = read_json(host,"/api/network")
    if not matches_recovery_config(before, expected, a.expect_timer):
        p.error("Unexpected recovery mode, TCP timer or initial RTO (expected 1500 ms)")
    if before.get("camera_busy") is not False:
        p.error("Camera busy or status unavailable; stop viewers/Frigate")
    token = os.getenv("FASTCAM_TOKEN") or getpass.getpass("FastCam control token: ")
    if not token or not token.isascii() or any(ord(c)<33 or ord(c)>126 for c in token):
        p.error("Invalid control token")
    # Normal signals unwind the table/queue finally blocks.
    def interrupted(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,interrupted)
    scenarios = list(PATTERNS) if a.scenario=="all" else [a.scenario]
    for _ in range(a.repeat):
        for scenario in scenarios:
            for _poll in range(50):
                state = read_json(host,"/api/network")
                if not matches_recovery_config(state, expected, a.expect_timer):
                    raise RuntimeError("Recovery mode, TCP timer or initial RTO changed")
                if state.get("camera_busy") is False:
                    break
                time.sleep(0.2)
            else:
                raise RuntimeError("Camera busy")
            row = run_case(host,token,scenario,a.mss,a.warmup,a.memory,a.timeout,NetfilterQueue)
            row.update(mode=a.expect,memory=a.memory,mss=a.mss,warmup=a.warmup,
                       timer_interval_ms=state["tcp_timer_interval_ms"],
                       initial_rto_ms=state["tcp_initial_rto_ms"])
            print(json.dumps(row,separators=(",",":")),flush=True)
            print(f"{scenario}: {'valid' if row['valid'] else 'inconclusive'}; "
                  f"drops={row['dropped']} retries={row['retries']} recovery_ms={row['recovery_ms']}",
                  file=sys.stderr,flush=True)
            time.sleep(1)


if __name__=="__main__":
    main()
