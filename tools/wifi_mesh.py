#!/usr/bin/env python3
"""Authenticated FastCam mesh scan and idle reselection diagnostics."""
import argparse
import getpass
import http.client
import json
import os
import re

def request(host, token, action):
    path, method = {
        "scan": ("/api/wifi/scan", "GET"),
        "status": ("/api/wifi/roam", "GET"),
        "reselect": ("/api/wifi/roam", "POST"),
    }[action]
    conn = http.client.HTTPConnection(host, port=80, timeout=40)
    try:
        conn.request(method, path, body=b"" if method=="POST" else None,
                     headers={"X-FastCam-Token":token,"Connection":"close"})
        resp=conn.getresponse()
        body=resp.read(16384)
        if resp.status!=200:
            raise RuntimeError(f"HTTP {resp.status}: {body.decode(errors='replace')}")
        return json.loads(body)
    finally:
        conn.close()

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host")
    parser.add_argument("action",choices=("scan","status","reselect"))
    args=parser.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9.-]+",args.host):
        parser.error("Use the camera's IPv4 address or LAN hostname")
    token=os.environ.get("FASTCAM_TOKEN") or getpass.getpass("FastCam control token: ")
    if not token or len(token)>=128 or any(ord(c)<33 or ord(c)>126 for c in token):
        parser.error("Invalid control token")
    try:
        print(json.dumps(request(args.host,token,args.action),indent=2))
    except (OSError, http.client.HTTPException, RuntimeError, ValueError) as exc:
        parser.exit(1,f"Wi-Fi {args.action}: {exc}. Check status before retrying a reselection.\n")

if __name__=="__main__":
    main()
