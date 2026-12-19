#!/usr/bin/env python3
"""Run extended fixed-quality capture-only measurements; no video saved."""
import argparse
import datetime as dt
import getpass
import json
import os
from pathlib import Path

from quality_matrix import FIELDS, idle, request, counter_delta
from record_benchmark import metrics


def run(host, token, seconds, quality, xclk, fps, path, stop_on_low_heap=False, expect_dvp_divider=None):
    idle(host)
    initial = request(host, "/api/settings")
    original = {k: initial[k] for k in FIELDS}
    requested = dict(zip(FIELDS, (4, quality, xclk, fps)))
    row = {"kind": "capture_only", "requested": requested, "requested_seconds": seconds,
           "initial": initial, "errors": []}
    restore = False
    try:
        if initial.get("firmware") not in {"0.8.21.1", "0.8.21.2", "0.8.21.3", "0.8.21.4", "0.8.21.5", "0.8.21.6", "0.8.21.7", "0.8.21.8", "0.8.21.9", "0.8.21.10", "0.8.21.11", "0.8.21.12", "0.8.21.13", "0.8.21.14", "0.8.21.15"}:
            raise RuntimeError("Expected extended capture firmware v0.8.21.1–0.8.21.15")
        if expect_dvp_divider is not None:
            if xclk != 24 or initial.get("uxga_dvp_divider_requested") != expect_dvp_divider:
                raise RuntimeError("Unexpected UXGA DVP build setting (requires 24 MHz)")
            row["expected_dvp_divider"] = expect_dvp_divider
        # A timed-out settings POST may have taken effect on the camera.
        restore = True
        row["settings"] = request(host, "/api/settings", token, requested)
        if any(row["settings"].get(k)!=v for k,v in requested.items()):
            raise RuntimeError("Settings did not match request")
        row["network_before"] = request(host, "/api/network")
        row["metrics_before"] = metrics(host)
        row["capture"] = request(host+":81", f"/api/capture-benchmark?seconds={seconds}",
                                 token, timeout=seconds+60)
        idle(host)
        row["metrics_after"] = metrics(host)
        row["network_after"] = request(host, "/api/network")
        row["counter_delta"] = counter_delta(row["metrics_before"],row["metrics_after"])
        if not row["capture"].get("completed"):
            raise RuntimeError("Capture window incomplete")
        if expect_dvp_divider is not None:
            actual = row["capture"].get("registers", {}).get("dvp_sp")
            if actual != (expect_dvp_divider or 12):
                raise RuntimeError(f"Unexpected DVP readback: {actual}; expected {expect_dvp_divider or 12}")
        if stop_on_low_heap:
            # Post-window checks only: avoid concurrent network traffic during
            # the capture-only interval. Do not use stale video-session minima.
            before, after = row["metrics_before"], row["metrics_after"]
            low = []
            for label, value in (("sampled capture heap",row["capture"].get("heap_min_bytes")),
                                 ("lifetime heap",after.get("fastcam_min_free_internal_heap_bytes"))):
                if isinstance(value,(int,float)) and 0 <= value < 8192:
                    low.append(label)
            a, b = before.get("fastcam_alloc_failures_total"), after.get("fastcam_alloc_failures_total")
            if isinstance(a,(int,float)) and isinstance(b,(int,float)) and b > a:
                low.append("allocation failure")
            if low:
                raise RuntimeError("Stopped after capture window: "+", ".join(low))
    except Exception as exc:
        row["errors"].append(str(exc))
    finally:
        # Changing settings ends an active extended capture. If original and
        # requested were identical, it still expires at its bounded deadline.
        if restore:
            try:
                restored = request(host,"/api/settings",token,original)
                if any(restored.get(k) != v for k,v in original.items()):
                    raise RuntimeError("Settings did not match original")
            except Exception as exc:
                row["errors"].append("Settings restoration failed: "+str(exc))
        path.write_text(json.dumps(row,indent=2)+"\n")
        print(json.dumps({k:v for k,v in row.items() if k not in ("metrics_before","metrics_after")},indent=2))
        m=row.get("metrics_after",{})
        print(json.dumps({k:v for k,v in m.items() if any(s in k for s in
              ("dma_sampled","dma_queue_wait","dma_copy","dma_final_copy","jpeg_trim","dma_contention","jpeg_integrity","jpeg_reject_","dma_reject_","jpeg_soi_","jpeg_eoi_reject","jpeg_empty_vsync","frame_queue_evictions","min_free_internal_heap","alloc_failures"))},indent=2))
        print("Saved:",path,flush=True)
    return not row["errors"]


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("host",help="Camera hostname or IPv4 address, without port")
    p.add_argument("--seconds",type=int,default=600)
    p.add_argument("--quality",type=int,default=14)
    p.add_argument("--xclk",type=int,choices=(20,24),default=24)
    p.add_argument("--fps",type=int,default=15,help="Configured sensor settings; capture is unpaced")
    p.add_argument("--output",type=Path,default=Path("benchmark-results"))
    p.add_argument("--label",default="CAPTURE-ONLY")
    p.add_argument("--stop-on-low-heap",action="store_true",help="Fail after a saved capture window on low heap or new allocation failure")
    p.add_argument("--expect-dvp-divider", type=int, choices=(0,14,16), help="Verify requested build and actual register (0 expects stock 12)")
    a=p.parse_args()
    if not 10<=a.seconds<=600 or not 0<=a.quality<=63 or not 1<=a.fps<=60:
        p.error("seconds 10–600; quality 0–63; fps 1–60")
    if not a.label or not all(c.isascii() and (c.isalnum() or c in "-_") for c in a.label):
        p.error("label must contain only ASCII letters, numbers, hyphens or underscores")
    token=os.environ.get("FASTCAM_TOKEN") or getpass.getpass("FastCam token: ")
    a.output.mkdir(parents=True,exist_ok=True)
    path=a.output/(a.label+"-"+dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")+".json")
    if not run(a.host,token,a.seconds,a.quality,a.xclk,a.fps,path,a.stop_on_low_heap,a.expect_dvp_divider):
        raise SystemExit(1)


if __name__=="__main__":main()
