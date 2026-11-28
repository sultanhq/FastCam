#!/usr/bin/env python3
"""Host benchmark recorder; no credentials or raw video saved."""
import argparse
import datetime as dt
import getpass
import json
import re
import statistics
import time
import urllib.request
from pathlib import Path

def fetch(host,path,token=None):
    headers={} if token is None else {"X-FastCam-Token":token}
    req=urllib.request.Request("http://"+host+path,headers=headers)
    with urllib.request.urlopen(req,timeout=15) as response:
        return response.read().decode()

def metrics(host):
    return {p[0]:float(p[1]) for line in fetch(host,"/metrics").splitlines()
            if len(p:=line.split())==2 and not line.startswith("#")}

def summarize(before,after,elapsed):
    if elapsed<=0 or after["fastcam_uptime_seconds"]<before["fastcam_uptime_seconds"]:
        raise ValueError("Camera rebooted or invalid elapsed time")
    if not before["fastcam_stream_active"] or not after["fastcam_stream_active"]:
        raise ValueError("Stream not active at both boundaries")
    frames=after["fastcam_frames_total"]-before["fastcam_frames_total"]
    failed=after["fastcam_failed_frames_total"]-before["fastcam_failed_frames_total"]
    if min(frames,failed)<0:
        raise ValueError("Counters reset during test")
    return {"elapsed_seconds":round(elapsed,3),"frames":int(frames),
            "failed":int(failed),"streaming_fps":round(frames/elapsed,3)}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("host");p.add_argument("mode")
    p.add_argument("--seconds",type=int,default=30)
    p.add_argument("--warmup",type=int,default=30)
    p.add_argument("--output",type=Path,default=Path("benchmark-results"))
    a=p.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}",a.mode):
        p.error("Invalid mode label")
    if not 10<=a.seconds<=3600 or not 0<=a.warmup<=3600:
        p.error("Invalid duration")
    token=getpass.getpass("FastCam token: ")
    input("Stop VLC and all other video consumers. Press Enter for three capture benchmarks: ")
    captures=[]
    for i in range(3):
        result=json.loads(fetch(a.host,"/api/benchmark",token))
        captures.append(result)
        print("Capture",i+1,result["capture_only_fps"],"FPS")
    del token
    input(f"Start VLC at http://{a.host}:81/stream, check picture and press Enter: ")
    time.sleep(a.warmup)
    before=metrics(a.host);start=time.monotonic()
    time.sleep(a.seconds)
    after=metrics(a.host);elapsed=time.monotonic()-start
    summary=summarize(before,after,elapsed)
    notes=input("Decoded resolution / picture / artifacts (optional): ")
    now=dt.datetime.now(dt.timezone.utc)
    record={"mode":a.mode,"timestamp_utc":now.isoformat(),"captures":captures,
            "median_capture_fps":statistics.median(x["capture_only_fps"] for x in captures),
            "stream":summary,"metrics_before":before,"metrics_after":after,"visual_notes":notes}
    a.output.mkdir(parents=True,exist_ok=True)
    path=a.output/(a.mode+"-"+now.strftime("%Y%m%dT%H%M%S%fZ")+".json")
    payload=json.dumps(record,indent=2)+"\n"
    with path.open("x") as f:f.write(payload)
    print(payload,end="")
    print("Saved locally:",path)
if __name__=="__main__":main()
