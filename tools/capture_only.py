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


def run(host, token, seconds, quality, xclk, fps, path):
    idle(host)
    initial = request(host, "/api/settings")
    original = {k: initial[k] for k in FIELDS}
    requested = dict(zip(FIELDS, (4, quality, xclk, fps)))
    row = {"kind": "capture_only", "requested": requested, "requested_seconds": seconds,
           "initial": initial, "errors": []}
    restore = False
    try:
        if initial.get("firmware") not in {"0.8.21.1", "0.8.21.2", "0.8.21.3", "0.8.21.4", "0.8.21.5", "0.8.21.6", "0.8.21.7", "0.8.21.8", "0.8.21.9", "0.8.21.10"}:
            raise RuntimeError("Expected extended capture firmware v0.8.21.1–0.8.21.10")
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
              ("dma_sampled","dma_queue_wait","dma_copy","dma_final_copy","jpeg_trim","dma_contention","min_free_internal_heap","alloc_failures"))},indent=2))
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
    a=p.parse_args()
    if not 10<=a.seconds<=600 or not 0<=a.quality<=63 or not 1<=a.fps<=60:
        p.error("seconds 10–600; quality 0–63; fps 1–60")
    token=os.environ.get("FASTCAM_TOKEN") or getpass.getpass("FastCam token: ")
    a.output.mkdir(parents=True,exist_ok=True)
    path=a.output/("CAPTURE-ONLY-"+dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")+".json")
    if not run(a.host,token,a.seconds,a.quality,a.xclk,a.fps,path):
        raise SystemExit(1)


if __name__=="__main__":main()
