#!/usr/bin/env python3
"""Compact report from saved quality matrix or LED comparison JSON. No camera access."""
import argparse
import json
import math
from pathlib import Path
import re
from latency_report import histogram
from quality_matrix import wifi_flags

BOUNDS = (32768,49152,65536,81920,98304,131072,163840,196608,262144)


def percentile(m, fraction):
    counts = [m.get(f"fastcam_adaptive_jpeg_bucket_{b}_bytes") for b in BOUNDS]
    counts.append(m.get("fastcam_adaptive_jpeg_bucket_overflow"))
    samples = m.get("fastcam_adaptive_jpeg_samples")
    if (not all(isinstance(x, (int, float)) and math.isfinite(x) and x >= 0 and int(x)==x for x in counts)
            or not isinstance(samples, (int, float)) or samples <= 0 or sum(counts) != samples):
        return "-"
    rank = math.ceil(samples * fraction)
    total = 0
    for i, count in enumerate(counts):
        total += count
        if total >= rank:
            low = BOUNDS[i-1] // 1024 if i else 0
            return f"{low}–{BOUNDS[i]//1024}" if i < len(BOUNDS) else f">{low}"
    return "-"


def driver_session_lines(m):
    """Session peaks/counts reset when the camera task starts, not timed deltas."""
    def val(key):
        x = m.get("fastcam_"+key)
        return f"{x:g}" if isinstance(x,(int,float)) and math.isfinite(x) else "-"
    def line(label, keys):
        return "  "+label+": "+", ".join(f"{k}={val(v)}" for k,v in keys)
    lines = []
    if "fastcam_dma_processing_samples" in m:
        lines.append(line("DMA backlog", (("capacity","dma_event_queue_capacity"),
            ("pending peak","dma_sampled_pending_peak"),("samples","dma_processing_samples"),
            ("processing peak us","dma_sampled_processing_peak_us"))))
    if m.get("fastcam_dma_contention_config")==1:
        lines.append(line("DMA queue wait",(("samples","dma_queue_wait_samples"),
            ("peak us","dma_queue_wait_peak_us"),(">1ms","dma_queue_wait_over_1ms"),(">5ms","dma_queue_wait_over_5ms"))))
        lines.append(line("DMA copy",(("samples","dma_copy_samples"),("peak us","dma_copy_peak_us"),
            ("final samples","dma_final_copy_samples"),("final peak us","dma_final_copy_peak_us"))))
        lines.append(line("JPEG trim",(("samples","jpeg_trim_samples"),("min bytes","jpeg_trim_min_bytes"),
            ("max bytes","jpeg_trim_max_bytes"),("zero samples","jpeg_trim_zero_samples"))))
    if m.get("fastcam_jpeg_integrity_config")==1:
        lines.append(line("JPEG SOI rejection (camera session)", (("absent","jpeg_soi_absent"),
            ("shifted","jpeg_soi_shifted"),("max shift bytes","jpeg_soi_shift_max_bytes"),
            ("rejection age peak us","jpeg_soi_reject_age_peak_us"),
            ("age >1ms","jpeg_soi_reject_age_over_1ms"),("pending at rejection peak","jpeg_soi_reject_pending_peak"))))
        lines.append(line("JPEG EOI rejection (camera session)", (("count","jpeg_eoi_rejects"),
            ("raw min bytes","jpeg_eoi_reject_min_bytes"),("raw max bytes","jpeg_eoi_reject_max_bytes"))))
        lines.append(line("frame flow (camera session)", (("VSYNC without EOF","jpeg_empty_vsync"),
            ("queued frame evictions","frame_queue_evictions"))))
    if m.get("fastcam_jpeg_reject_detail_config")==1:
        lines.append(line("Rejected SOI prefix (camera session)",(("samples","jpeg_reject_prefix_samples"),
            ("empty","jpeg_reject_prefix_empty"),("all zero","jpeg_reject_prefix_all_zero"),
            ("all FF","jpeg_reject_prefix_all_ff"),("starts FF","jpeg_reject_prefix_starts_ff"),
            ("contains EOI","jpeg_reject_prefix_eoi"))))
        lines.append(line("Live DMA descriptor observations (camera session)",(("nodes","dma_reject_nodes_sampled"),
            ("owned","dma_reject_nodes_owned"),("zero length","dma_reject_nodes_zero_length"),
            ("length exceeds size","dma_reject_nodes_length_gt_size"))))
    return lines


def format_capture(row, name):
    c = row.get("capture", {})
    m = row.get("metrics_after", {})
    requested = row.get("requested", {})
    lines = [name, f"  capture-only {c.get('capture_only_fps','-')} FPS; "
        f"frames={c.get('frames','-')}; duration={c.get('seconds','-')} s; "
        f"requested Q={requested.get('quality','-')}; completed={c.get('completed','-')}"]
    if row.get("errors"):
        lines.append("  errors: "+"; ".join(row["errors"]))
    if "expected_dvp_divider" in row or "dvp_sp" in c.get("registers", {}):
        lines.append(f"  DVP divider: requested={row.get('expected_dvp_divider',row.get('initial',{}).get('uxga_dvp_divider_requested','-'))}, "
                     f"readback={c.get('registers',{}).get('dvp_sp','-')}")
    size = c.get("mean_jpeg_bytes")
    lines.append(f"  capture mean {size/1024:.1f} KiB" if isinstance(size,(int,float)) else "  capture mean -")
    if c.get("driver_counters_available") is True:
        lines.append("  timed capture driver events: "+", ".join(
            f"{label}={c.get('driver_'+key,'-')}" for label,key in
            (("EOF","eof"),("VSYNC","vsync"),("FB","fb"),("SOI","soi"),("EOI","eoi"),("Timeout","timeouts"))))
    lines.append(f"  capture sampled heap min={c.get('heap_min_bytes','-')} bytes; "
        f"samples={c.get('heap_samples','-')}; lifetime min={m.get('fastcam_min_free_internal_heap_bytes','-')} bytes; "
        f"boot allocation failures={m.get('fastcam_alloc_failures_total','-')}")
    before, after = (row.get(k,{}) for k in ("network_before","network_after"))
    lines.append(f"  network: RSSI {before.get('rssi','-')} -> {after.get('rssi','-')} dBm; "
        f"BSSID {before.get('bssid','-')} -> {after.get('bssid','-')}")
    flags = wifi_flags({"network_before":before,"network_after":after,"capture_counters":row.get("counter_delta",{})})
    if flags:
        lines.append("  Wi-Fi flags: "+", ".join(flags))
    fresh = (c.get("completed") is True
             and isinstance(row.get("counter_delta"),dict)
             and row["counter_delta"] and m.get("fastcam_stream_active")==0
             and after.get("camera_busy") is False)
    if fresh:
        lines.extend(driver_session_lines(m))
    else:
        lines.append("  camera session diagnostics unavailable or stale")
    if isinstance(after.get("camera_lifecycle"),dict):
        lines.append("  camera lifecycle (boot totals): "+", ".join(
            f"{key}={value}" for key,value in after["camera_lifecycle"].items()))
    return "\n".join(lines)


def format_case(row, name):
    s = row.get("stream", {})
    lines = [name, f"  decode {s.get('wall_fps','-')} FPS; capture {row.get('median_capture_fps','-')} FPS; "
             f"warnings {s.get('warning_lines','-')}; {s.get('status','failed')}"]
    if row.get("errors") or s.get("counter_error"):
        lines.append("  errors: " + "; ".join(row.get("errors", []) + ([s["counter_error"]] if s.get("counter_error") else [])))
    size = s.get("mean_sent_jpeg_bytes")
    lines.append(f"  sent mean {size/1024:.1f} KiB" if isinstance(size, (int,float)) else "  sent mean -")
    delta = s.get("counter_delta", {})
    if delta and not s.get("counter_error"):
        lines.append("  camera events: "+", ".join(f"{label}={delta.get('fastcam_'+key,'-')}" for label,key in
            (("EOF","dma_eof_overflows_total"),("VSYNC","dma_vsync_overflows_total"),
             ("SOI","jpeg_bad_soi_total"),("EOI","jpeg_missing_eoi_total"),
             ("capture failures","stream_capture_failures_total"),("write failures","stream_write_failures_total"))))
    m = s.get("metrics_after", {})
    fresh = (not s.get("counter_error") and s.get("counter_delta", {}).get("fastcam_frames_total",0)>0
             and m.get("fastcam_stream_active")==0)
    def val(k):
        x = m.get("fastcam_"+k)
        return f"{x:g}" if isinstance(x,(int,float)) and math.isfinite(x) else "-"
    def line(label, keys):
        return "  "+label+": "+", ".join(f"{k}={val(v)}" for k,v in keys)
    if fresh:
        lines.append(line("heap bytes", (("lifetime min","min_free_internal_heap_bytes"),
             ("session min","stream_heap_min_bytes"),("DMA largest min","stream_dma_largest_min_bytes"),
             ("released","stream_heap_after_release_bytes"),("boot alloc failures","alloc_failures_total"))))
        if m.get("fastcam_stream_fine_heap_samples",0)>0:
            lines.append(line("fine heap",(("samples","stream_fine_heap_samples"),("sampled min","stream_fine_heap_min_bytes"),
                ("start","stream_heap_start_bytes"),("after init","stream_heap_after_init_bytes"),
                ("before release","stream_heap_before_release_bytes"),("after release","stream_heap_after_release_bytes"),
                ("handler exit","stream_heap_handler_exit_bytes"))))
            lines.append(line("lifetime region floors",(("after init","stream_heap_floor_after_init_bytes"),
                ("before release","stream_heap_floor_before_release_bytes"),("handler exit","stream_heap_floor_handler_exit_bytes"),
                ("post stream","min_free_internal_heap_bytes"),("DMA after init","stream_dma_floor_after_init_bytes"),
                ("DMA handler exit","stream_dma_floor_handler_exit_bytes"))))
            lines.append(line("internal allocation snapshots",(("bytes after init","stream_allocated_after_init_bytes"),
                ("bytes before release","stream_allocated_before_release_bytes"),("blocks after init","stream_allocated_blocks_after_init"),
                ("blocks before release","stream_allocated_blocks_before_release"))))
        cpu_count=m.get("fastcam_stream_cpu_samples",0)
        if isinstance(cpu_count,(int,float)) and cpu_count>0:
            a,b=(m.get(f"fastcam_stream_cpu{i}_sum_percent") for i in (0,1))
            if all(isinstance(x,(int,float)) and math.isfinite(x) and 0<=x<=100*cpu_count for x in (a,b)):
                lines.append(f"  CPU interval samples: {cpu_count:g}; mean CPU0={a/cpu_count:.1f}% CPU1={b/cpu_count:.1f}%")
                lines.append(line("CPU interval peaks",(("CPU0 %","stream_cpu0_peak_percent"),("CPU1 %","stream_cpu1_peak_percent"))))
        if m.get("fastcam_pressure_config")==1:
            for group in ("normal","slow"):
                lines.append(line("write/heap "+group, (("samples",f"pressure_{group}_count"),
                    ("min bytes",f"pressure_{group}_min_bytes"),("below 48KiB",f"pressure_{group}_low_count"))))
            lines.append(line("peak write heap",(("us","pressure_peak_us"),("before","pressure_peak_before_bytes"),
                ("after","pressure_peak_after_bytes"))))
            lines.append(line("task snapshots",(("samples","pressure_task_snapshots"),("skips","pressure_task_skips"))))
            for task in ("video","cam_task","tiT","wifi"):
                n=m.get(f"fastcam_pressure_task_{task}_samples",0)
                total=m.get(f"fastcam_pressure_task_{task}_sum_percent")
                if isinstance(n,(int,float)) and math.isfinite(n) and n>0 and isinstance(total,(int,float)) and math.isfinite(total) and 0<=total<=100*n:
                    lines.append(f"  task {task}: {n:g} intervals; mean {total/n:.1f}%; peak {val(f'pressure_task_{task}_peak_percent')}%")
                else:
                    lines.append(f"  task {task}: unavailable")
            if m.get("fastcam_pressure_tcp_stats_config")==1:
                n=m.get("fastcam_pressure_tcp_samples")
                if isinstance(n,(int,float)) and math.isfinite(n) and n>0:
                    lines.append(line("TCP cumulative sampled counters",(("samples","pressure_tcp_samples"),("skips","pressure_tcp_skips"),
                        ("pending","pressure_tcp_pending"),("xmit","pressure_tcp_xmit"),("recv","pressure_tcp_recv"),
                        ("drop","pressure_tcp_drop"),("memerr","pressure_tcp_memerr"),("err","pressure_tcp_err"))))
                else:
                    lines.append(line("TCP counters unavailable (no session sample)",(("samples","pressure_tcp_samples"),
                        ("skips","pressure_tcp_skips"),("pending","pressure_tcp_pending"))))
        if m.get("fastcam_heap_trace_config")==1:
            lines.append(line("heap trace (serial records)",(("started","heap_trace_started"),("stopped","heap_trace_stopped"),
                ("errors","heap_trace_errors"),("records","heap_trace_records"),("overflow","heap_trace_overflow"),
                ("allocations","heap_trace_allocations"),("frees","heap_trace_frees"),("duration us","heap_trace_duration_us"),
                ("buffer bytes","heap_trace_buffer_bytes"),("stack depth","heap_trace_stack_depth"),
                ("frame limit","heap_trace_frame_limit"))))
        if "fastcam_successful_frame_write_peak_us" in m:
            lines.append(line("frame write outcome",(("successful peak us","successful_frame_write_peak_us"),
                ("successful >100ms","successful_frame_writes_over_100ms"),
                ("failed peak us","failed_frame_write_peak_us"))))
        if m.get("fastcam_stall_config")==1:
            if m.get("fastcam_stall_ready")==1:
                lines.append(line("slow frame events",(("retained","stall_count"),("total","stall_total"))))
                count=m.get("fastcam_stall_count",0)
                if isinstance(count,(int,float)) and math.isfinite(count) and 0<=count<=12 and int(count)==count:
                    records=[]
                    for i in range(int(count)):
                        p=f"stall_{i}_"
                        t=m.get("fastcam_"+p+"write_offset_us")
                        if isinstance(t,(int,float)) and math.isfinite(t):
                            records.append((t,p))
                    for t,p in sorted(records):
                        lines.append(f"  stall at {t/1000000:.6f}s: "+", ".join(
                            f"{label}={val(p+key)}" for label,key in
                            (("attempt","attempt"),("JPEG bytes","jpeg_bytes"),("capture us","capture_us"),
                             ("write us","write_us"),("header us","header_us"),("payload us","payload_us"),
                             ("trailer us","trailer_us"),("return us","return_us"),("heap before","heap_before"),
                             ("heap after","heap_after"),("DMA after","dma_after"),("Q","quality"),("success","success"))))
            else:
                lines.append("  slow frame events unavailable (handler not complete)")
        net=row.get("network_after",{})
        if isinstance(net.get("camera_lifecycle"),dict):
            lines.append("  camera lifecycle (boot totals): "+", ".join(
                f"{key}={value}" for key,value in net["camera_lifecycle"].items()))
        if "wifi_dynamic_tx_buffers" in net and "tcp_send_buffer_config" in net:
            lines.append(f"  configured network limits: dynamic TX={net['wifi_dynamic_tx_buffers']}, TCP send={net['tcp_send_buffer_config']} bytes, BA={net.get('wifi_tx_ba_window','-')}")
        if "tcp_timer_interval_ms" in net:
            timer = net["tcp_timer_interval_ms"]
            lines.append(f"  TCP timer: {timer} ms (slow tick {2*timer} ms); initial RTO {net.get('tcp_initial_rto_ms','-')} ms")
        if "tcp_newreno_experiment" in net:
            lines.append(f"  TCP recovery: {'NewReno experimental' if net['tcp_newreno_experiment']==1 else 'stock'}")
        if "tcpip_task_core_config" in net:
            lines.append(f"  TCP/IP affinity: {net['tcpip_task_core_config']} (-1=unpinned); priority {net.get('tcpip_task_priority','-')}")
        lines.append(line("stack/pacing", (("video","video_stack_high_water"),("control","control_stack_high_water"),
             ("pending DMA","dma_sampled_pending_peak"),("overruns","pace_overruns"),
             ("writes >100ms","frame_writes_over_100ms"),("peak write us","frame_write_peak_us"),("RSSI","wifi_rssi_dbm"))))
        lines.extend(driver_session_lines(m))
        try:
            tx = histogram(m,"tx_frame")
        except (ValueError, TypeError):
            lines.append("  frame latency histogram invalid or inconsistent")
        else:
            if tx:
                lines.append(f"  frame write p50/p95/p99 {tx['p50_ms']} / {tx['p95_ms']} / {tx['p99_ms']} ms; peak {tx['peak_ms']:g} ms")
        if m.get("fastcam_adaptive_quality_config")==1:
            lines.append(line("adaptive", (("final Q","jpeg_quality_setting"),("changes","adaptive_quality_changes"),
                 ("errors","adaptive_quality_errors"),("samples","adaptive_jpeg_samples"))))
        if "fastcam_startup_samples" in m:
            lines.append(line("startup (first 2s)",(("seed enabled","adaptive_startup_config"),
                ("requested Q","startup_requested_quality"),("initial Q","startup_initial_quality"),
                ("frames","startup_samples"),("JPEG total bytes","startup_jpeg_bytes"),
                ("JPEG peak bytes","startup_jpeg_peak_bytes"),("writes >100ms","startup_slow_writes"),
                ("peak write us","startup_write_peak_us"))))
        if m.get("fastcam_adaptive_diagnostics_config")==1:
            lines.append(f"  JPEG p50/p95/p99 KiB: {' / '.join(percentile(m,p) for p in (.5,.95,.99))}")
            occupancy = [(int(match[1]),v) for k,v in m.items()
                         if (match:=re.fullmatch(r"fastcam_adaptive_quality_q(\d+)_ms",k))
                         and isinstance(v,(int,float)) and math.isfinite(v) and v>0]
            lines.append("  commanded quality time: "+(", ".join(f"Q{q}={ms/1000:.3f}s" for q,ms in sorted(occupancy)) or "-"))
            lines.append(line("reasons",(("size","adaptive_size_changes"),("size+latency","adaptive_size_latency_changes"),
                                        ("recovery","adaptive_recovery_changes"))))
            if m.get("fastcam_adaptive_transition_supported")==1:
                lines.append(line("near changes", (("windows","adaptive_transition_windows"),
                    ("truncated","adaptive_transition_truncated"),("ms","adaptive_transition_ms"),
                    ("EOF","adaptive_transition_eof"),("VSYNC","adaptive_transition_vsync"),
                    ("SOI","adaptive_transition_soi"),("EOI","adaptive_transition_eoi"))))
            else:
                lines.append("  transition driver counters unavailable")
    else:
        lines.append("  session diagnostics unavailable or stale")
    for i,c in enumerate(row.get("captures",[]),1):
        regs=c.get("registers",{})
        if regs:
            lines.append(f"  capture {i} raw registers: "+", ".join(f"{k}={regs.get(k,'-')}" for k in ("aec","reg04","reg45","gain","yavg")))
    return "\n".join(lines)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("path",type=Path)
    args=p.parse_args()
    path=args.path
    files=[path] if path.is_file() else sorted(path.rglob("*.json"))
    found=0
    for f in files:
        row=json.loads(f.read_text())
        if not isinstance(row,dict):continue
        name=str(f.relative_to(path)) if path.is_dir() else f.name
        if row.get("kind")=="capture_only":
            print(format_capture(row,name))
        elif "stream" in row:
            print(format_case(row,name))
        else:
            continue
        found+=1
    if not found:p.error("no saved capture or stream results")


if __name__=="__main__":
    main()
