#!/usr/bin/env python3
"""Measure delivered decoded frames, wall-clock FPS and camera metric deltas.
Use only when Frigate is disconnected: FastCam supports one RTSP client.
"""
import argparse, json, subprocess, time, urllib.request

def metrics(host):
    with urllib.request.urlopen(f'http://{host}/metrics',timeout=5) as response:
        return {p[0]:float(p[1]) for line in response.read().decode().splitlines()
                if not line.startswith('#') and len(p:=line.split())==2}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('host');p.add_argument('--seconds',type=int,default=60)
    a=p.parse_args()
    if not 5<=a.seconds<=3600:p.error('seconds must be 5–3600')
    before=metrics(a.host);start=time.monotonic()
    r=subprocess.run(['ffmpeg','-nostdin','-hide_banner','-loglevel','error','-rtsp_transport','tcp','-i',f'rtsp://{a.host}:554/live','-t',str(a.seconds),'-an','-fps_mode','passthrough','-progress','pipe:1','-nostats','-f','null','-'],capture_output=True,text=True,timeout=a.seconds+60,check=True)
    elapsed=time.monotonic()-start;after=metrics(a.host)
    frames=int([line.split('=')[1] for line in r.stdout.splitlines() if line.startswith('frame=')][-1])
    print(json.dumps({'decoded_frames':frames,'wall_seconds':round(elapsed,3),'decoded_wall_fps':round(frames/elapsed,3),'before':before,'after':after,'counter_deltas':{k:after[k]-v for k,v in before.items() if k.endswith('_total') and k in after}},indent=2))
if __name__=='__main__':main()
