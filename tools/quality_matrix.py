#!/usr/bin/env python3
"""Run bounded capture and FFmpeg benchmarks without storing video or secrets.

Stop Frigate and all other clients first. Only one video client is supported.
Each case saves JSON even if capture/stream fails; restore settings on exit.
"""
import argparse
import datetime as dt
import getpass
import json
import os
from pathlib import Path
import shutil
import signal
import statistics
import subprocess
import time
import urllib.error
import urllib.request

from record_benchmark import metrics

FIELDS = ("resolution", "quality", "xclk", "fps")
QUICK = [(4, 10, 20, 12), (4, 8, 20, 12), (4, 6, 20, 12), (4, 10, 24, 15)]
FULL = QUICK + [(r, q, 24, fps) for r, fps in ((2, 15), (1, 30)) for q in (10, 8, 6)]
FINE = FULL + [(4,q,20,12) for q in (9,7)] + [(4,q,24,15) for q in (9,8)] + [(2,q,24,15) for q in (9,7)] + [(1,q,24,30) for q in (4,2)]
INTEGRITY = [(4, 10, 24, 15)]
UXGA = [(4, 10, 24, 15), (4, 8, 20, 12)]
UXGA_INTEGRITY = [(4, q, clock, fps) for q in (8, 10, 16, 20, 25)
                  for clock, fps in ((24, 15), (20, 12))]
STABILITY = [(1, 10, 24, 30), (2, 10, 24, 15), (4, 10, 24, 15), (4, 8, 20, 12)]
NAMES = {4: "UXGA", 2: "XGA", 1: "SVGA"}
DIAG_KEYS = ("fastcam_dma_eof_overflows_total", "fastcam_dma_vsync_overflows_total",
             "fastcam_frame_buffer_overflows_total", "fastcam_jpeg_bad_soi_total",
             "fastcam_jpeg_missing_eoi_total", "fastcam_camera_timeouts_total",
             "fastcam_stream_capture_failures_total", "fastcam_stream_write_failures_total")


MIN_HEAP = 16 * 1024
V26_COUNTERS = ("fastcam_dma_v26_descriptor_errors_total", "fastcam_dma_v26_ring_guard_total",
                "fastcam_dma_v26_jpeg_structure_rejects_total")

V27_FAULTS = ("fastcam_camera_warmup_errors_total", "fastcam_camera_warmup_restarts_total",
              "fastcam_camera_warmup_recovered_total", "fastcam_stream_open_errors_total")
V27_ACTIVITY = ("fastcam_dma_v27_detached_total", "fastcam_dma_v27_tx_throttles_total")
V29 = "fastcam_dma_v29_"
V29_FAULTS = (V29+"qs_errors_total", V29+"post_low_total")
V29_COUNTERS = V29_FAULTS + (V29+"yields_total",)
BOUNDARY_COUNTER = "fastcam_dma_stale_boundary_events_total"
INIT_COUNTERS = ("fastcam_camera_driver_init_errors_total",
                 "fastcam_camera_framesize_retries_total",
                 "fastcam_camera_framesize_retry_ok_total")

WIFI_COUNTERS = ("fastcam_wifi_associations_total", "fastcam_wifi_reconnections_total",
                 "fastcam_wifi_disconnects_total", "fastcam_wifi_ap_changes_total",
                 "fastcam_wifi_connect_errors_total")


def wifi_flags(row):
    """Flag potentially confounded benchmarks without declaring their cause."""
    before, after = (row.get(k, {}) for k in ("network_before", "network_after"))
    capture = row.get("capture_counters", {})
    stream = row.get("stream", {}).get("counter_delta", {})

    def observed_event(key):
        # The endpoint counters also cover gaps between measurement phases.
        api_key = key.removeprefix("fastcam_")
        start, end = before.get(api_key), after.get(api_key)
        return (capture.get(key, 0) > 0 or stream.get(key, 0) > 0
                or (isinstance(start, (int, float)) and isinstance(end, (int, float))
                    and end > start))

    flags = []
    if any(n.get("connected") is True and isinstance(n.get("rssi"), (float, int))
           and n["rssi"] <= -70 for n in (before, after)):
        flags.append("weak-wifi")
    if (before.get("connected") is True and after.get("connected") is True
            and before.get("bssid") and after.get("bssid")
            and before["bssid"] != after["bssid"]) or observed_event("fastcam_wifi_ap_changes_total"):
        flags.append("ap-changed")
    if observed_event("fastcam_wifi_disconnects_total"):
        flags.append("wifi-disconnect")
    return flags


def memory_flags(row):
    """Conservative warnings, not a guarantee of safe operating headroom."""
    stream = row.get("stream", {})
    # Capture-only has no stream metrics. Use the actual capture snapshots,
    # not an empty stream dictionary (which falsely triggered low-control-stack).
    phase = row if row.get("capture_only") else stream
    m = phase.get("metrics_after", {})
    flags = []
    for capture in row.get("captures", []):
        if capture.get("heap_samples", 0) > 0 and 0 <= capture.get("heap_min_bytes", MIN_HEAP) < MIN_HEAP:
            flags.append("low-capture-heap")
            break
    before = phase.get("metrics_before", {}).get("fastcam_alloc_failures_total")
    after = m.get("fastcam_alloc_failures_total")
    if isinstance(before, (int, float)) and isinstance(after, (int, float)) and after > before:
        flags.append("allocation-failure")
    boot = m.get("fastcam_min_free_internal_heap_bytes")
    if isinstance(boot, (int, float)) and 0 <= boot < MIN_HEAP:
        flags.append("low-boot-heap")
    # Ignore stale session samples on a stream that never sent a frame.
    if (stream.get("counter_delta", {}).get("fastcam_frames_total", 0) > 0
            and m.get("fastcam_stream_heap_samples", 0) > 0):
        active = m.get("fastcam_stream_heap_min_bytes")
        if isinstance(active, (int, float)) and 0 <= active < MIN_HEAP:
            flags.append("low-stream-heap")
        fine = m.get("fastcam_stream_fine_heap_min_bytes")
        if m.get("fastcam_stream_fine_heap_samples", 0) > 0 and isinstance(fine, (int, float)) and 0 <= fine < MIN_HEAP:
            flags.append("low-stream-fine-heap")
        if m.get("fastcam_stream_tx_heap_stops", 0) > 0:
            flags.append("tx-heap-stop")
    if m.get("fastcam_video_stack_sampled") == 1:
        stack = m.get("fastcam_video_stack_high_water")
        if isinstance(stack, (int, float)) and 0 <= stack < 1536:
            flags.append("low-video-stack")
    # Only apply additional thresholds to experimental reduced tasks or
    # the larger diagnostic response. Zero is unverified, not safe.
    network = row.get("network_after", {})
    for task, default, threshold in (("telemetry", 3072, 768), ("led", 2048, 768)):
        configured = network.get(task + "_stack_config_bytes", default)
        if isinstance(configured, (int, float)) and configured < default:
            watermark = m.get("fastcam_" + task + "_stack_high_water")
            if not isinstance(watermark, (int, float)) or watermark < threshold:
                flags.append("low-" + task + "-stack")
    if network.get("tx_diagnostics") is True:
        watermark = m.get("fastcam_control_stack_high_water")
        if not isinstance(watermark, (int, float)) or watermark < 768:
            flags.append("low-control-stack")
    return flags


def request(host, path, token=None, settings=None, timeout=30):
    headers = {} if token is None else {"X-FastCam-Token": token}
    data = None
    if settings is not None:
        data = "\n".join(f"{k}={v}" for k, v in settings.items()).encode()
        headers["Content-Type"] = "text/plain"
    req = urllib.request.Request("http://" + host + path, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        # Keep useful firmware error text, not tokens or request headers.
        raise RuntimeError(f"HTTP {exc.code}: {exc.read(256).decode(errors='replace')}") from exc


def idle(host, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not request(host, "/api/network")["camera_busy"]:
            return
        time.sleep(1)
    raise RuntimeError("Camera busy; stop all other viewers")


def parse_progress(data):
    frames = []
    for line in data.splitlines():
        key, sep, value = line.partition("=")
        if sep and key == "frame":
            try:
                frames.append(int(value.strip()))
            except ValueError:
                pass
    return max(frames, default=0)


def counter_delta(before, after):
    if after["fastcam_uptime_seconds"] < before["fastcam_uptime_seconds"]:
        raise ValueError("Camera rebooted")
    keys = ("fastcam_frames_total", "fastcam_failed_frames_total", "fastcam_jpeg_kib_total")
    values = {k: after[k] - before[k] for k in keys}
    values.update({k: after[k] - before[k] for k in DIAG_KEYS + WIFI_COUNTERS + (BOUNDARY_COUNTER,) + INIT_COUNTERS + V26_COUNTERS + V27_FAULTS + V27_ACTIVITY + V29_COUNTERS if k in before and k in after})
    if min(values.values()) < 0:
        raise ValueError("Counter reset")
    return values


def terminal_write_verified(stream):
    before, after = stream.get("metrics_before", {}), stream.get("metrics_after", {})
    previous, current = before.get("fastcam_stream_session_id"), after.get("fastcam_stream_session_id")
    duration = after.get("fastcam_stream_elapsed_ms")
    requested = stream.get("requested_seconds")
    return (stream.get("status") == "completed_window" and stream.get("runner_sigint") is True
            and stream.get("exit_code") in (0, 255, -signal.SIGINT)
            and isinstance(previous, (int, float)) and current == previous+1
            and after.get("fastcam_stream_end_reason") == 2
            and after.get("fastcam_stream_tx_heap_stops") == 0
            and isinstance(duration, (int, float)) and isinstance(requested, (int, float))
            and requested*1000-1500 <= duration <= (requested+5)*1000)


def decode(host, seconds, path):
    before = metrics(host)
    if before["fastcam_stream_active"]:
        raise RuntimeError("Another video stream is active")
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "warning",
           "-nostats", "-progress", "pipe:1", "-i", f"http://{host}:81/stream",
           "-an", "-fps_mode", "passthrough", "-f", "null", "-"]
    start = time.monotonic()
    timed = False
    forced = False
    with path.open("w") as err:
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=err, text=True) as proc:
            try:
                output, _ = proc.communicate(timeout=seconds)
            except subprocess.TimeoutExpired:
                timed = True
                proc.send_signal(signal.SIGINT)
                try:
                    output, _ = proc.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    forced = True
                    proc.kill()
                    output, _ = proc.communicate()
            except BaseException:
                proc.kill()
                proc.communicate()
                raise
            code = proc.returncode
    elapsed = time.monotonic() - start
    frames = parse_progress(output)
    warnings = [line for line in path.read_text(errors="replace").splitlines() if line.strip()]
    row = {"frames": frames, "wall_seconds": round(elapsed, 3),
           "requested_seconds": seconds, "wall_fps": round(frames / elapsed, 3),
           "status": "completed_window" if timed and not forced and frames else "failed_or_short",
           "exit_code": code, "runner_sigint": timed and not forced, "warning_lines": len(warnings),
           "metrics_before": before, "ffmpeg_log": path.name}
    try:
        idle(host)
        after = metrics(host)
        row["metrics_after"] = after
        row["counter_delta"] = counter_delta(before, after)
        sent = row["counter_delta"]["fastcam_frames_total"]
        kib = row["counter_delta"]["fastcam_jpeg_kib_total"]
        row["mean_sent_jpeg_bytes"] = round(kib * 1024 / sent) if sent else None
        row["approx_payload_mbps"] = round(kib * 8192 / elapsed / 1e6, 3)
    except Exception as exc:
        row["counter_error"] = str(exc)
    return row


# Boundary counters are sampled while the camera owner is held. Names describe
# the intervals, not which driver ISR or sensor register caused a fault.
PHASE_BOUNDARIES = ("before_init", "after_init", "before_dvp", "after_config", "after_settle",
                    "capture_start", "capture_end", "before_release", "after_release")
CAPTURE_PHASES = ("driver_init", "sensor_config", "dvp_config", "settle", "warmup",
                  "timed_capture", "post_capture", "shutdown")
PHASE_FAULT_KEYS = ("eof", "vsync", "fb", "soi", "eoi", "timeouts")


def capture_phase_deltas(capture):
    """Return verified per-phase fault deltas; None for older firmware."""
    if "capture_phase_trace_available" not in capture:
        return None
    trace = capture.get("capture_phase_trace")
    if capture["capture_phase_trace_available"] is not True:
        raise ValueError("driver phase counters unavailable")
    if not isinstance(trace, list) or len(trace) != len(PHASE_BOUNDARIES):
        raise ValueError("incomplete capture phase trace")
    previous = None
    result = {}
    for i, (name, sample) in enumerate(zip(PHASE_BOUNDARIES, trace)):
        if not isinstance(sample, dict) or sample.get("boundary") != name:
            raise ValueError("unexpected capture phase boundary")
        timestamp, counters = sample.get("time_us"), sample.get("counters")
        if (type(timestamp) is not int or timestamp < 0 or not isinstance(counters, list)
                or len(counters) != len(PHASE_FAULT_KEYS)
                or any(type(v) is not int or not 0 <= v <= 0xffffffff for v in counters)):
            raise ValueError("invalid phase counter or time")
        if previous is not None:
            before_time, before_counters = previous
            if timestamp < before_time or any(a < b for a, b in zip(counters, before_counters)):
                raise ValueError("phase counters or time regressed")
            delta = dict(zip(PHASE_FAULT_KEYS, (a-b for a, b in zip(counters, before_counters))))
            result[CAPTURE_PHASES[i-1]] = {
                "start_us": before_time, "end_us": timestamp, "faults": delta}
        previous = timestamp, counters
    measured = result["timed_capture"]["faults"]
    if any(capture.get("driver_" + k) != measured[k] for k in PHASE_FAULT_KEYS):
        raise ValueError("timed capture counter mismatch")
    return result


def phase_fault_summary(captures):
    """Separate startup and measured faults without concealing incomplete evidence."""
    traces = [c.get("phase_deltas") for c in captures]
    if not traces or any(t is None for t in traces):
        return None
    startup = CAPTURE_PHASES[:CAPTURE_PHASES.index("timed_capture")]
    shutdown = CAPTURE_PHASES[CAPTURE_PHASES.index("timed_capture")+1:]
    groups = {"startup": startup, "timed": ("timed_capture",), "after_timed": shutdown}
    return {name: sum(t[p]["faults"][k] for t in traces for p in phases
                      for k in PHASE_FAULT_KEYS) for name, phases in groups.items()}


def arm_summary(sessions):
    """Per-claim histogram counts are gauges, not boot-lifetime counter deltas."""
    prefix = "fastcam_dma_arm_"
    keys = ("le250_us", "250_to_500_us", "500_to_1000_us", "1000_to_2000_us",
            "2000_to_3000_us", "gt3000_us")
    samples = [s.get("diagnostics", {}) for s in sessions]
    if not samples or not any(s.get(prefix+"config") == 1 for s in samples):
        return None
    totals = [0] * len(keys)
    peaks = {k: 0 for k in ("peak_us", "sender_to_dequeue_peak_us",
                            "dequeue_to_lock_peak_us", "lock_wait_peak_us",
                            "start_peak_us", "tail_copy_peak_us")}
    for s in samples:
        values = [s.get(prefix+k) for k in (*keys, "samples", *peaks)]
        if (s.get(prefix+"config") != 1 or
                any(not isinstance(v, (int, float)) or not 0 <= v <= 0xffffffff
                    or int(v) != v for v in values) or sum(values[:6]) != values[6]
                or not values[6]):
            return "DMA arm latency: incomplete or invalid per-claim evidence"
        totals = [a+int(b) for a,b in zip(totals, values[:6])]
        peaks = {k:max(v,int(s[prefix+k])) for k,v in peaks.items()}
    return (f"DMA arm latency: {sum(totals)} samples, >2ms={sum(totals[4:])}, "
            + " / ".join(f"{k}={v}" for k,v in peaks.items())
            + "; buckets=" + str(totals))


def v29_verified(row, phase):
    stream = phase == "stream"
    obj = row.get("stream", {}) if stream else row
    counters = obj.get("counter_delta" if stream else "capture_counters", {})
    if any(type(counters.get(k)) not in (float,int) or not 0 <= counters[k] <= 0xffffffff
           or int(counters[k]) != counters[k] for k in V29_COUNTERS):
        return False
    before, after = obj.get("metrics_before", {}), obj.get("metrics_after", {})
    if before.get(V29+"config") != 1 or after.get(V29+"config") != 1:
        return False
    q = row.get("requested", {}).get("quality")
    if stream and row.get("settings", {}).get("adaptive_priority", 0):
        q = after.get("fastcam_startup_initial_quality")
    if type(q) not in (int,float) or q not in range(64):
        return False
    samples = [after]
    if not stream and "requested_captures" in row:
        sessions = row.get("capture_sessions", [])
        if len(sessions) != row["requested_captures"] or not sessions:
            return False
        samples.extend(s.get("diagnostics", {}) for s in sessions)
    return all(s.get(V29+"config") == 1 and s.get(V29+"qs_plus_one") == q+1
               and type(s.get(V29+"dqt")) in (int,float) and 0 < s[V29+"dqt"] <= 0xffffffff
               and int(s[V29+"dqt"]) == s[V29+"dqt"] for s in samples)


def v28_trace(snapshot):
    """Validate one claim. The 3 ms bucket is observational, never a drop rule."""
    p = "fastcam_dma_v28_"
    b = "fastcam_dma_boundary_soi_"
    def word(key):
        v = snapshot.get(key)
        if type(v) not in (float, int) or not 0 <= v <= 0xffffffff or int(v) != v:
            raise ValueError(key)
        return int(v)
    try:
        if word(p+"config") != 1 or word(p+"task_cpu_plus_one") != 2 or word(p+"gpio_cpu_plus_one") != 2 or word(p+"priority") != 23:
            return None
        late = word("fastcam_dma_arm_gt3000_us")
        count = word(p+"stored")
        samples = word("fastcam_dma_arm_samples")
        if not samples or late > samples or count != min(4, late):
            return None
        soi = word(b+"stored")
        if soi != min(4, word(b+"total")):
            return None
        def key(base):
            return tuple(word(base+k) for k in ("generation","start_vsync_us_low32","vsync_to_arm_us"))
        faults = {key(b+str(i)+"_") for i in range(soi)}
        records = {}
        for i in range(count):
            base = p+str(i)+"_"
            ident = key(base)
            times = tuple(word(base+k+"_us") for k in
                          ("sender_to_dequeue","dequeue_to_lock","lock_wait","start","tail_copy"))
            if ident in records or ident[2] <= 3000 or sum(times[:3]) != ident[2]:
                return None
            records[ident] = times
        detail = ", ".join(f"gen {k[0]} {k[2]}us (queue {v[0]}, work {v[1]}, lock {v[2]}, start {v[3]}, tail {v[4]})"
                           for k,v in records.items())
        return (f"GPIO/task CPU1 priority 23, >3ms={late}/{samples}, stored={count}, "
                f"SOI matches in stored records={len(faults.intersection(records))}/{soi}"
                + (f", {detail}" if detail else ""))
    except ValueError:
        return None


def v28_stream_trace(stream):
    old = stream.get("metrics_before", {}).get("fastcam_stream_session_id")
    after = stream.get("metrics_after", {})
    if (type(old) in (int,float) and after.get("fastcam_stream_session_id") == old+1
            and stream.get("counter_delta", {}).get("fastcam_frames_total", 0) > 0):
        return v28_trace(after)
    return None


def eoi_event_phases(phases, metrics_after):
    """Correlate bounded low-32 timestamps with the nearest phase interval.
    Boundary sampling is not atomic with the event, so this is diagnostic only.
    """
    result = []
    if not phases:
        return result
    first = phases[CAPTURE_PHASES[0]]["start_us"]
    count = metrics_after.get("fastcam_eoi_event_stored", 0)
    if not isinstance(count, (int, float)) or count not in range(9):
        return result
    for i in range(int(count)):
        raw = metrics_after.get(f"fastcam_eoi_event_{i}_time_us_low32")
        if not isinstance(raw, (int, float)) or not 0 <= raw < 2**32 or int(raw) != raw:
            continue
        timestamp = first + (int(raw) - first) % (2**32)
        phase = next((name for name, p in phases.items()
                      if p["start_us"] <= timestamp < p["end_us"]), "outside_trace")
        result.append({"index": i, "time_us": timestamp, "phase": phase})
    return result


def run_case(host, token, case, args, folder):
    r, q, clock, fps = case
    label = f"{NAMES[r]}-Q{q}-{clock}MHz-{fps}fps"
    row = {"label": label, "requested": dict(zip(FIELDS, case)), "captures": [], "errors": []}
    if getattr(args, "capture_only", False):
        row["capture_only"] = True
    print(f"Testing {label}", flush=True)
    try:
        idle(host)
        row["settings"] = request(host, "/api/settings", token, row["requested"])
        if any(row["settings"][k] != v for k, v in row["requested"].items()):
            raise RuntimeError("Settings did not match request")
        time.sleep(10)
        row["network_before"] = request(host, "/api/network")
        capture_before = metrics(host)
        row["metrics_before"] = capture_before
        capture_seconds = getattr(args, "capture_seconds", None)
        if capture_seconds is not None:
            row["capture_sessions"] = []
            row["capture_attempts"] = []
            row["requested_captures"] = args.captures
        for i in range(args.captures):
            for attempt in range(2):
                attempt_row = {"capture_index": i+1, "attempt": attempt+1}
                session_before = None
                if capture_seconds is not None:
                    row["capture_attempts"].append(attempt_row)
                try:
                    idle(host)
                    if capture_seconds is not None:
                        session_before = metrics(host)
                        capture = request(f"{host}:81", f"/api/capture-benchmark?seconds={capture_seconds}",
                                          token, timeout=capture_seconds + 30)
                    else:
                        capture = request(host, "/api/benchmark", token)
                    row["captures"].append(capture)
                    attempt_row["outcome"] = "completed" if capture.get("completed") is True else "incomplete"
                    attempt_row["frames"] = capture.get("frames")
                    attempt_row["seconds"] = capture.get("seconds")
                    phases = None
                    if capture_seconds is not None:
                        try:
                            phases = capture_phase_deltas(capture)
                            if phases is not None:
                                capture["phase_deltas"] = phases
                        except ValueError as exc:
                            row["errors"].append(f"capture {i+1} phase trace: {exc}")
                    if capture_seconds is not None:
                        # Preserve this session before the next camera claim resets the
                        # driver gauges. Never retry an already completed capture.
                        try:
                            idle(host)
                            session_after = metrics(host)
                            row["capture_sessions"].append({
                                "capture_index": i + 1,
                                "attempt": attempt+1,
                                "completed": capture.get("completed") is True,
                                "eoi_event_phases": eoi_event_phases(phases, session_after),
                                "counter_delta": counter_delta(session_before, session_after),
                                "diagnostics": {k: v for k, v in session_after.items()
                                                if k.startswith(("fastcam_dma_", "fastcam_jpeg_",
                                                                 "fastcam_soi_event_", "fastcam_eoi_event_", "fastcam_frame_queue_",
                                                                 "fastcam_camera_"))},
                            })
                        except Exception as exc:
                            attempt_row["diagnostics_error"] = str(exc)
                            row["errors"].append(f"capture {i+1} diagnostics: {exc}")
                        if capture.get("completed") is not True:
                            row["errors"].append(f"capture {i+1} incomplete")
                    break
                except Exception as exc:
                    attempt_row.update(outcome="request_failed", error=str(exc))
                    row["errors"].append(f"capture {i+1} attempt {attempt+1}: {exc}")
                    # The failed claim may have reset the per-claim gauges, or
                    # they may still describe the previous claim. Preserve only
                    # boot-lifetime deltas as attributed evidence.
                    if capture_seconds is not None and session_before is not None:
                        try:
                            idle(host)
                            attempt_row["counter_delta"] = counter_delta(session_before, metrics(host))
                        except Exception as diagnostic_error:
                            attempt_row["diagnostics_error"] = str(diagnostic_error)
                    if attempt == 0:
                        time.sleep(3)
        measured = [c for c in row["captures"] if capture_seconds is None or c.get("completed") is True]
        if measured:
            row["median_capture_fps"] = statistics.median(c["capture_only_fps"] for c in measured)
        if capture_seconds is not None:
            row["completed_captures"] = len(measured)
        idle(host)
        row["metrics_after"] = metrics(host)
        row["capture_counters"] = counter_delta(capture_before, row["metrics_after"])
        if getattr(args, "capture_only", False):
            row["capture_only_completed"] = (len(row["captures"]) == args.captures
                                             and all(c.get("completed") is True for c in row["captures"])
                                             and not row["errors"]
                                             and not row["capture_counters"].get(INIT_COUNTERS[0], 0))
        else:
            row["stream"] = decode(host, args.seconds, folder / (label + "-ffmpeg.log"))
        row["network_after"] = request(host, "/api/network")
        row["settings_after"] = request(host, "/api/settings")
    except Exception as exc:
        row["errors"].append(str(exc))
    finally:
        (folder / (label + ".json")).write_text(json.dumps(row, indent=2) + "\n")
    return row


def integrity_flags(row):
    # Driver fault deltas belong to separate capture and streaming phases.
    # Missing counters cannot establish integrity.
    flags = []
    phases = [("capture", row.get("capture_counters", {}))]
    if not row.get("capture_only"):
        phases.append(("stream", row.get("stream", {}).get("counter_delta", {})))
    for phase, counters in phases:
        driver = DIAG_KEYS[:6]
        if any(counters.get(k, 0) > 0 for k in driver + (BOUNDARY_COUNTER, INIT_COUNTERS[0]) + V26_COUNTERS + V27_FAULTS + V29_FAULTS):
            flags.append(phase + "-integrity")
        evidence = row if phase == "capture" else row.get("stream", {})
        boundary_expected = any(evidence.get(side, {}).get("fastcam_dma_boundary_config") == 1
                                for side in ("metrics_before", "metrics_after"))
        init_expected = any(evidence.get(side, {}).get("fastcam_dma_v25_config") == 1
                            for side in ("metrics_before", "metrics_after"))
        firmware = row.get("settings", {}).get("firmware")
        v29 = firmware == "0.8.21.29" or any(V29+"config" in evidence.get(side,{})
                                            for side in ("metrics_before","metrics_after"))
        if v29 and not v29_verified(row, phase):
            flags.append(phase+"-v29-unverified")
        v28 = v29 or firmware == "0.8.21.28" or any("fastcam_dma_v28_config" in evidence.get(side, {})
                                            for side in ("metrics_before", "metrics_after"))
        if v28 and (any(evidence.get(side, {}).get("fastcam_dma_v28_config") != 1
                         for side in ("metrics_before", "metrics_after"))
                    or (phase == "stream" and not v28_stream_trace(evidence))
                    or (phase == "capture" and not v28_trace(evidence.get("metrics_after", {})))):
            flags.append(phase + "-v28-unverified")
        v27 = v28 or firmware == "0.8.21.27" or any("fastcam_dma_v27_config" in evidence.get(side, {})
                                           for side in ("metrics_before", "metrics_after"))
        if v27 and (any(evidence.get(side, {}).get("fastcam_dma_v27_config") != 1
                        for side in ("metrics_before", "metrics_after"))
                    or any(k not in counters for k in V27_FAULTS + V27_ACTIVITY)):
            flags.append(phase + "-v27-unverified")
        v26_expected = v27 or firmware == "0.8.21.26" or any(evidence.get(side, {}).get("fastcam_dma_v26_config") == 1
                            for side in ("metrics_before", "metrics_after"))
        if (any(k not in counters for k in driver) or (v26_expected and any(k not in counters for k in V26_COUNTERS)) or (boundary_expected and BOUNDARY_COUNTER not in counters)
                or (init_expected and INIT_COUNTERS[0] not in counters)):
            flags.append(phase + "-integrity-unverified")
    return flags


def fault_rate(counters, frames):
    """Driver fault events per 1,000 successful frames, not damaged-frame percentage."""
    driver = DIAG_KEYS[:6]
    if not isinstance(frames, (int, float)) or frames <= 0 or any(k not in counters for k in driver):
        return None
    return 1000 * (sum(counters[k] for k in driver) + counters.get(BOUNDARY_COUNTER, 0)) / frames


def startup_detail(row):
    stream = row.get("stream", {})
    if stream.get("counter_delta", {}).get("fastcam_frames_total", 0) <= 0:
        return None
    after = stream.get("metrics_after", {})
    if after.get("fastcam_adaptive_startup_preflight_config") != 1:
        return None
    keys = ("startup_requested_quality", "startup_initial_quality",
            "startup_preflight_drops", "startup_jpeg_peak_bytes",
            "startup_write_peak_us", "startup_healthy_window", "startup_healthy_window_ms")
    q, initial, drops, peak, write, healthy, ms = (after.get("fastcam_" + k, "-") for k in keys)
    # A zero duration is not a healthy-window measurement without the flag.
    return (f"  Startup: requested Q{q}, initial Q{initial}, drops={drops}, "
            f"sent peak={peak} B, write peak={write} us, "
            f"healthy={'yes' if healthy == 1 else 'not confirmed'}"
            + (f" ({ms} ms)" if healthy == 1 else ""))


def summary(rows):
    lines = ["Mode                      Capture   Decode  Warn  EOF  VSYNC  FB  SOI  EOI  Timeout  CapErr  Write  Sent kB  Final Q  Q chg  Mbps  Status"]
    for row in rows:
        stream = row.get("stream", {})
        cap = row.get("median_capture_fps")
        size = stream.get("mean_sent_jpeg_bytes")
        status = ("capture_only_completed" if row.get("capture_only_completed") else "capture_only_failed") if row.get("capture_only") else stream.get("status", "failed")
        if row["errors"] or stream.get("counter_error"):
            status += "/errors"
        if row.get("requested_captures") is not None:
            if row.get("completed_captures", 0) != row["requested_captures"]:
                status += "/incomplete-sessions"
            if row.get("capture_counters", {}).get(INIT_COUNTERS[0], 0):
                status += "/camera-init-error"
        if stream.get("warning_lines"):
            status += "/warnings"
        counters = stream.get("counter_delta", {})
        writes = counters.get("fastcam_stream_write_failures_total")
        if writes == 1 and terminal_write_verified(stream):
            status += "/terminal-write-correlated"
        elif writes == 1 and stream.get("status") == "completed_window" and "fastcam_stream_session_id" not in stream.get("metrics_after", {}):
            status += "/final-write?"
        elif writes:
            status += "/write-fail"
        if counters.get("fastcam_stream_capture_failures_total"):
            status += "/capture-fail"
        if writes is None and counters.get("fastcam_failed_frames_total", 0):
            status += "/legacy-fail"
        for flag in wifi_flags(row) + memory_flags(row) + integrity_flags(row):
            status += "/" + flag
        diag = " ".join(f"{counters.get(k, '-'):>5}" for k in DIAG_KEYS)
        # Session-local adaptive metrics are reset at stream start. Never
        # report stale Q from a capture or stream that did not send frames.
        after = stream.get("metrics_after", {}) if counters.get("fastcam_frames_total", 0) > 0 else {}
        final_q = after.get("fastcam_jpeg_quality_setting", "-")
        changes = after.get("fastcam_adaptive_quality_changes", "-")
        payload_mbps = stream.get("approx_payload_mbps", "-")
        lines.append(f"{row['label']:<26} {cap if cap is not None else '-':>7} "
                     f"{stream.get('wall_fps', '-'):>8} {stream.get('warning_lines', '-'):>5} {diag} "
                     f"{round(size/1000,1) if size is not None else '-':>9} {final_q:>8} {changes:>6} {payload_mbps:>5}  {status}")
        capture = row.get("capture_counters", {})
        capture_diag = ", ".join(f"{k.removeprefix('fastcam_').removesuffix('_total')}={capture.get(k, '-')}"
                                 for k in DIAG_KEYS[:6])
        lines.append("  Capture-only: " + capture_diag)
        for name, delta in (("Capture", capture), ("Stream", counters)):
            if any(k in delta for k in V26_COUNTERS + V27_FAULTS):
                keys = V26_COUNTERS + (V27_FAULTS + V27_ACTIVITY if any(k in delta for k in V27_FAULTS + V27_ACTIVITY) else ())
                lines.append(f"  {name} detail (overlaps driver totals): " + ", ".join(
                    f"{k.removeprefix('fastcam_').removesuffix('_total')}={delta.get(k, '-')}" for k in keys))
        prior_id = stream.get("metrics_before", {}).get("fastcam_stream_session_id")
        if prior_id is not None and prior_id == stream.get("metrics_after", {}).get("fastcam_stream_session_id"):
            lines.append("  No new stream session opened. Previous session metrics do not describe this attempt.")
        if BOUNDARY_COUNTER in capture:
            lines.append(f"  Stale DMA boundary events rejected: {capture[BOUNDARY_COUNTER]}")
        if BOUNDARY_COUNTER in counters:
            lines.append(f"  Stream stale DMA boundary events rejected: {counters[BOUNDARY_COUNTER]}")
        cap_rate = fault_rate(capture, sum(c.get("frames", 0) for c in row.get("captures", [])))
        stream_rate = fault_rate(counters, counters.get("fastcam_frames_total"))
        if cap_rate is not None:
            lines.append(f"  Capture fault events/1000 delivered frames: {cap_rate:.2f}")
        traces = [c["phase_deltas"] for c in row.get("captures", []) if "phase_deltas" in c]
        if traces:
            lines.append(f"  Verified phase traces: {len(traces)}/{len(row['captures'])}")
            for phase in CAPTURE_PHASES:
                totals = {key: sum(t[phase]["faults"][key] for t in traces)
                          for key in PHASE_FAULT_KEYS}
                lines.append("    " + phase + ": " +
                             ", ".join(f"{key}={value}" for key, value in totals.items()))

        phase_totals = phase_fault_summary(row.get("captures", []))
        if phase_totals is not None:
            lines.append("  Phase fault totals (six driver counters; stale events separate): "
                         + ", ".join(f"{k}={v}" for k,v in phase_totals.items()))
            delivered = sum(c.get("frames", 0) for c in row["captures"])
            if delivered > 0:
                lines.append(f"  Timed capture faults/1000 delivered frames (six counters): "
                             f"{1000*phase_totals['timed']/delivered:.2f}")
        if row.get("requested_captures") is not None:
            attempts = row.get("capture_attempts", [])
            lines.append(f"  Completed sessions: {row.get('completed_captures', 0)}/{row['requested_captures']}; "
                         f"HTTP attempts: {len(attempts)}; failed requests: "
                         f"{sum(a.get('outcome') == 'request_failed' for a in attempts)} "
                         "(capture FPS median excludes incomplete sessions)")
            for attempt in attempts:
                if attempt.get("outcome") != "completed":
                    lines.append(f"    Capture {attempt['capture_index']} attempt {attempt['attempt']}: "
                                 f"{attempt.get('outcome', 'unknown')} "
                                 f"{attempt.get('error', '') or str(attempt.get('seconds', '-')) + 's'}")
            init = row.get("capture_counters", {})
            if INIT_COUNTERS[0] in init:
                lines.append(f"  Driver init failures: {init[INIT_COUNTERS[0]]}; "
                             f"frame-size retries: {init.get(INIT_COUNTERS[1], '-')}; "
                             f"recovered: {init.get(INIT_COUNTERS[2], '-')}")
        arm = arm_summary(row.get("capture_sessions", []))
        if arm is not None:
            lines.append("  " + arm)

        for i, claim in enumerate(row.get("capture_sessions", []), 1):
            diag = claim.get("diagnostics", {})
            if "fastcam_dma_v28_config" in diag:
                lines.append(f"  Capture {i} scheduling: " + (v28_trace(diag) or "unverified"))
        if "fastcam_dma_v28_config" in stream.get("metrics_after", {}):
            lines.append("  Stream scheduling: " + (v28_stream_trace(stream) or "unverified"))
        if row.get("settings", {}).get("firmware") == "0.8.21.29":
            for claim, capture in zip(row.get("capture_sessions", []),row.get("captures", [])):
                diag = claim.get("diagnostics", {})
                lines.append(f"  Capture {claim.get('capture_index','?')} mean JPEG {capture.get('mean_jpeg_bytes','-')} B, "
                             f"DQT {diag.get(V29+'dqt','-')}")
            if v28_stream_trace(stream):
                lines.append(f"  Stream DQT {after.get(V29+'dqt','-')}, yields {counters.get(V29+'yields_total','-')}, "
                             f"low heap after write {counters.get(V29+'post_low_total','-')}, "
                             f"QS errors {counters.get(V29+'qs_errors_total','-')}")
                for group in ("soi","eoi","overflow","stale"):
                    for i in range(4):
                        base = V29+group+"_"+str(i)+"_"
                        if base+"tx_bytes" in after:
                            generation = after.get(f"fastcam_dma_boundary_{group}_{i}_generation","?")
                            lines.append(f"  {group} gen {generation} at observation: TX {after[base+'tx_bytes']} B, "
                                         f"pre-send heap {after.get(base+'heap_kib','-')} KiB, backlog {after.get(base+'backlog','-')}")
        if stream_rate is not None:
            lines.append(f"  Stream fault events/1000 server-sent frames: {stream_rate:.2f}")
        startup = startup_detail(row)
        if startup is not None:
            lines.append(startup)
    return "\n".join(lines)


def compare(rows, baseline):
    previous = {}
    for path in sorted(list(baseline.glob("*fps.json")) + list(baseline.glob("round-*/*fps.json"))):
        row = json.loads(path.read_text())
        stream = row.get("stream", {})
        if stream.get("status") == "completed_window" and isinstance(stream.get("wall_fps"), (int, float)):
            previous.setdefault(row["label"], []).append(stream)
    lines = ["Matched baseline comparison (wall-clock decode FPS; different scenes may confound)"]
    for row in rows:
        matches = previous.get(row["label"], [])
        new = row.get("stream", {})
        if matches and new.get("status") == "completed_window" and isinstance(new.get("wall_fps"), (int, float)):
            rates = [m["wall_fps"] for m in matches]
            median = statistics.median(rates)
            warnings = [m["warning_lines"] for m in matches if isinstance(m.get("warning_lines"), (int, float))]
            warn = f"{statistics.median(warnings):g}" if len(warnings) == len(matches) else "-"
            lines.append(f"{row['label']}: {median:.3f} -> {new['wall_fps']:.3f} FPS "
                         f"({new['wall_fps']-median:+.3f}); baseline n={len(rates)}, "
                         f"range {min(rates):.3f}–{max(rates):.3f}; "
                         f"median warnings {warn} -> {new.get('warning_lines','-')}")
            sizes = [m.get("mean_sent_jpeg_bytes") for m in matches]
            current = new.get("mean_sent_jpeg_bytes")
            if all(type(n) in (int,float) and 0 < n <= 0xffffffff for n in sizes+[current]):
                old = statistics.median(sizes)
                change = (current-old)/old
                note = " (different payload load)" if abs(change)>0.1 else ""
                lines.append(f"  Mean sent JPEG {old:.0f} -> {current:.0f} B ({change:+.1%}){note}, "
                             f"current payload {new.get('approx_payload_mbps','-')} Mbps")
    if len(lines) == 1:
        lines.append("No matching results")
    return "\n".join(lines)


def repeat_summary(rounds):
    lines = ["Repeatability (attempted windows; completion is not a quality pass)"]
    labels = dict.fromkeys(row["label"] for rows in rounds for row in rows)
    for label in labels:
        attempts = [row for rows in rounds for row in rows if row["label"] == label]
        if all(row.get("capture_only") for row in attempts):
            count = sum(row.get("capture_only_completed", False) for row in attempts)
            lines.append(f"{label}: {count}/{len(attempts)} capture-only windows completed")
            continue
        completed = [row["stream"]["wall_fps"] for row in attempts
                     if row.get("stream", {}).get("status") == "completed_window"
                     and row["stream"].get("wall_fps") is not None]
        stats = (f"min/median/max {min(completed):.3f}/{statistics.median(completed):.3f}/{max(completed):.3f} FPS"
                 if completed else "no completed windows")
        lines.append(f"{label}: {len(completed)}/{len(attempts)} completed; {stats}")
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("host")
    p.add_argument("--preset", choices=("quick", "full", "fine", "stability", "integrity", "uxga", "uxga-integrity"), default="quick")
    p.add_argument("--label", default="quality")
    p.add_argument("--quality", type=int, help="override requested JPEG Q (0–63) for integrity or uxga only")
    p.add_argument("--baseline", type=Path)
    p.add_argument("--seconds", type=int, default=60)
    p.add_argument("--captures", type=int, default=3)
    p.add_argument("--capture-seconds", type=int, help="timed capture-only phase, 10–600 seconds per capture")
    p.add_argument("--capture-only", action="store_true", help="skip streaming; requires --capture-seconds")
    p.add_argument("--repeat", type=int, default=1, help="repeat entire preset in separate round folders")
    p.add_argument("--adaptive-priority", type=int, help="temporary v0.8.21.15+ FPS priority, 0–100")
    p.add_argument("--adaptive-max-quality", type=int, help="temporary v0.8.21.15+ maximum compression Q, 1–63")
    p.add_argument("--stop-on-low-heap", action="store_true", help="stop after a saved case with a low heap or stack warning")
    p.add_argument("--output", type=Path, default=Path("benchmark-results"))
    a = p.parse_args()
    if not 10 <= a.seconds <= 600 or not 1 <= a.captures <= 5:
        p.error("seconds 10–600; captures 1–5")
    if a.capture_seconds is not None and not 10 <= a.capture_seconds <= 600:
        p.error("capture seconds must be 10–600")
    if a.capture_only and a.capture_seconds is None:
        p.error("--capture-only requires --capture-seconds")
    if a.preset == "uxga-integrity" and a.adaptive_priority != 0:
        p.error("uxga-integrity requires --adaptive-priority 0 for fixed quality")
    if a.quality is not None and (not 0 <= a.quality <= 63 or a.preset not in ("integrity", "uxga")):
        p.error("quality override must be 0–63 and requires integrity or uxga preset")
    if a.adaptive_priority is not None and not 0 <= a.adaptive_priority <= 100:
        p.error("adaptive priority must be 0–100")
    if a.adaptive_max_quality is not None and not 1 <= a.adaptive_max_quality <= 63:
        p.error("adaptive maximum quality must be 1–63")
    if not 1 <= a.repeat <= 10:
        p.error("repeat 1–10")
    if not a.label or not all(c.isascii() and (c.isalnum() or c in "-_") for c in a.label):
        p.error("label must contain only ASCII letters, numbers, hyphens or underscores")
    if a.baseline and not a.baseline.is_dir():
        p.error("baseline directory does not exist")
    if not a.capture_only and not shutil.which("ffmpeg"):
        p.error("ffmpeg is required")
    token = os.environ.get("FASTCAM_TOKEN") or getpass.getpass("FastCam token: ")
    idle(a.host)
    initial = request(a.host, "/api/settings")
    original = {k: initial[k] for k in FIELDS}
    overrides = {k: value for k, value in (("adaptive_priority", a.adaptive_priority),
                 ("adaptive_max_quality", a.adaptive_max_quality)) if value is not None}
    if overrides:
        if not initial.get("adaptive_bandwidth_config") or any(k not in initial for k in overrides):
            p.error("camera does not support bandwidth-aware adaptive settings")
        original.update({k: initial[k] for k in overrides})
    folder = a.output / (a.label + "-" + dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    folder.mkdir(parents=True)
    (folder / "initial.json").write_text(json.dumps({"settings": initial, "network": request(a.host, "/api/network")}, indent=2))
    rounds = []
    try:
        if overrides:
            actual = request(a.host, "/api/settings", token, overrides)
            if any(actual.get(k) != value for k, value in overrides.items()):
                raise RuntimeError("Adaptive settings did not match request")
        for i in range(a.repeat):
            rows = []
            rounds.append(rows)
            destination = folder if a.repeat == 1 else folder / f"round-{i+1:02d}"
            destination.mkdir(exist_ok=True)
            print(f"Round {i+1}/{a.repeat}", flush=True)
            for case in {"quick": QUICK, "full": FULL, "fine": FINE, "stability": STABILITY, "integrity": INTEGRITY, "uxga": UXGA, "uxga-integrity": UXGA_INTEGRITY}[a.preset]:
                if a.quality is not None:
                    case = (case[0], a.quality, case[2], case[3])
                rows.append(run_case(a.host, token, case, a, destination))
                print(summary(rows[-1:]), flush=True)
                if a.stop_on_low_heap and memory_flags(rows[-1]):
                    raise SystemExit("Stopped after saved case: " + ", ".join(memory_flags(rows[-1])))
                time.sleep(10)
    finally:
        try:
            idle(a.host)
            request(a.host, "/api/settings", token, original)
        except Exception as exc:
            print(f"WARNING: settings restoration failed: {exc}", flush=True)
        reports = []
        for i, rows in enumerate(rounds):
            report = summary(rows)
            if a.baseline:
                report += "\n\n" + compare(rows, a.baseline)
            reports.append((f"Round {i+1}\n" if a.repeat > 1 else "") + report)
        if a.repeat > 1:
            reports.append(repeat_summary(rounds))
        report = "\n\n".join(reports)
        (folder / "summary.txt").write_text(report + "\n")
        print("\n" + report + "\nSaved: " + str(folder), flush=True)


if __name__ == "__main__":
    main()

