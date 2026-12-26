#!/usr/bin/env python3
"""Record a standalone reference and evaluate paired FastCam qualification evidence.

Acceptance is fail-closed: missing evidence blocks, failed checks reject.
No video, credentials, sdkconfig content or raw Frigate stream config is saved.
"""
import argparse
import csv
import datetime as dt
import getpass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys

import ota_update
from quality_matrix import (V29, V29_FAULTS, v29_verified, v28_trace, v28_stream_trace, FIELDS, STABILITY, NAMES, DIAG_KEYS, BOUNDARY_COUNTER,
                            WIFI_COUNTERS, INIT_COUNTERS, V26_COUNTERS, V27_FAULTS, V27_ACTIVITY, terminal_write_verified, MIN_HEAP, idle, request)

SCHEMA = 1
FLASH_BYTES = 4 * 1024 * 1024
SLOT_BYTES = ota_update.SLOT_BYTES
MIN_VIDEO_STACK = 1536
MIN_OTHER_STACK = 768
MIN_MEDIAN_RATIO = .95
MIN_WORST_RATIO = .90
RSSI_TOLERANCE = 5
MODES = {f"{NAMES[r]}-Q{q}-{clock}MHz-{fps}fps": (r,q,clock,fps)
         for r,q,clock,fps in STABILITY}
PERSIST_FIELDS = (*FIELDS, "brightness", "contrast", "saturation", "wb_mode", "ae_level",
                  "hmirror", "vflip", "auto_exposure", "auto_gain", "auto_wb", "aec_value",
                  "agc_gain", "adaptive_priority", "adaptive_max_quality")
MATCH_FIELDS = ("brightness", "contrast", "saturation", "wb_mode", "ae_level",
                "hmirror", "vflip", "auto_exposure", "auto_gain", "auto_wb", "aec_value",
                "agc_gain", "led", "adaptive_priority", "adaptive_max_quality")
NETWORK_FIELDS = ("bssid", "channel", "association_bandwidth_mhz", "tx_power_quarter_dbm",
                  "wifi_power_save")
LIFECYCLE_ERRORS = ("driver_init_errors", "xclk_errors", "sensor_errors",
                    "sensor_config_errors", "warmup_errors", "deinit_errors")
LAYOUT = {"nvs": ("data","nvs",0x9000,0x6000),
          "phy_init": ("data","phy",0xf000,0x1000),
          "ota_0": ("app","ota_0",0x10000,SLOT_BYTES),
          "ota_1": ("app","ota_1",0x200000,SLOT_BYTES),
          "otadata": ("data","ota",0x3f0000,0x2000)}

def numeric(value):
    return type(value) in (int, float) and math.isfinite(value)

def digest(value):
    return isinstance(value,str) and re.fullmatch(r"[0-9a-f]{64}",value) is not None

def read_json(path):
    with path.open() as f:
        result=json.load(f)
    if not isinstance(result,dict):
        raise ValueError(f"Expected JSON object: {path}")
    return result

def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()

def write_json(path,data):
    path.write_text(json.dumps(data,indent=2,allow_nan=False)+"\n")

def size_number(value):
    value=value.strip().lower()
    if value.endswith("k"):
        return int(value[:-1])*1024
    if value.endswith("m"):
        return int(value[:-1])*1024*1024
    return int(value,0)

def verify_layout(path):
    with path.open() as f:
        rows=list(csv.reader(line for line in f if line.strip() and not line.lstrip().startswith("#")))
    actual={r[0].strip():(r[1].strip(),r[2].strip(),size_number(r[3]),size_number(r[4])) for r in rows}
    if len(rows)!=len(actual) or actual!=LAYOUT:
        raise ValueError("Generated partition CSV does not match the 4 MiB migration layout")
    return True

def verify_artifact(directory):
    manifest=read_json(directory/"deployment.json")
    app=(directory/"build"/"esp32_fastcam.bin").read_bytes()
    parsed=ota_update.parse_image(app)
    if manifest.get("profile")!="dvp14-ota" or any(manifest.get(k)!=v for k,v in parsed.items()):
        raise ValueError("Artifact/manifest mismatch")
    verify_layout(directory/"build"/"ota-partitions.csv")
    partition=(directory/"build"/"partition_table"/"partition-table.bin").read_bytes()
    if len(partition)!=3072:
        raise ValueError("Unexpected generated partition table size")
    return dict(parsed, app_bytes=len(app), slot_bytes=SLOT_BYTES,
                flash_bytes=FLASH_BYTES, layout_verified=True,
                partition_sha256=hashlib.sha256(partition).hexdigest(),
                git_commit=manifest.get("git_commit"))

def identity(host,token):
    s=ota_update.status(host,token)
    return {key:s.get(key) for key in ("version","elf_sha256","pending","ready","can_update","max_bytes","slot")}

def match_identity(i,artifact):
    return (i.get("version")==artifact.get("version") and digest(i.get("elf_sha256"))
            and i["elf_sha256"]==artifact.get("elf_sha256") and i.get("pending") is False
            and i.get("ready") is True and i.get("can_update") is True
            and i.get("max_bytes")==artifact.get("slot_bytes"))

def find_artifact(current,explicit):
    if explicit:
        artifact=verify_artifact(explicit)
        if not match_identity(current,artifact):
            raise ValueError("Retained build does not match the confirmed running ELF")
        return artifact
    matches=[]
    for path in sorted((Path.home()/".local/state/fastcam/deploy").glob("*/deployment.json")):
        try:
            metadata=read_json(path)
            if metadata.get("elf_sha256")==current.get("elf_sha256"):
                artifact=verify_artifact(path.parent)
                if match_identity(current,artifact):
                    matches.append(artifact)
        except (OSError,ValueError,KeyError):
            continue
    if len(matches)!=1:
        raise ValueError("Need exactly one matching retained build; pass --artifact DIRECTORY")
    return matches[0]

def add(results,status,check,detail):
    results.append({"status":status,"check":check,"detail":detail})

def require(results,check,value,description):
    add(results,"PASS" if value is True else "BLOCKED" if value is None else "FAIL",check,description)

def overall(results):
    statuses={r["status"] for r in results}
    return "FAIL" if "FAIL" in statuses else "BLOCKED" if "BLOCKED" in statuses or not statuses else "PASS"

def get_counts(folder):
    return {name:read_json(folder/f"{name}.json") for name in MODES if (folder/f"{name}.json").is_file()}

def read_run(root):
    meta=read_json(root/"qualification.json")
    matrix_name=meta.get("matrix_dir")
    # Metadata is data, not permission to read arbitrary paths.
    if not isinstance(matrix_name,str) or re.fullmatch(r"matrix/matrix-[A-Za-z0-9]+",matrix_name) is None:
        raise ValueError("Missing matrix directory")
    matrix=root/matrix_name
    rows={}
    round_dirs=sorted(matrix.glob("round-*"))
    for d in round_dirs:
        if d.is_dir():
            rows[d.name]=get_counts(d)
    return meta,rows

def measure_row(row,mode,params,results,tag,meta):
    stream=row.get("stream",{})
    counters=stream.get("counter_delta",{})
    captures=row.get("capture_counters",{})
    m=stream.get("metrics_after",{})
    before=stream.get("metrics_before",{})
    req=row.get("requested",{})
    settings=row.get("settings",{})
    network=[row.get("network_before",{}),row.get("network_after",{})]
    require(results,tag+"/settings",settings.get("id")==meta.get("device_id") and settings.get("firmware")==meta.get("artifact",{}).get("version") and all(req.get(k)==v and settings.get(k)==v for k,v in zip(FIELDS,MODES[mode]))
            and settings.get("adaptive_bandwidth_config") is True and settings.get("adaptive_priority")==params.get("priority")
            and settings.get("adaptive_max_quality")==params.get("max_quality"),
            "requested and effective controls match")
    fps=stream.get("wall_fps")
    require(results,tag+"/decode",stream.get("status")=="completed_window" and not row.get("errors")
            and not stream.get("counter_error") and stream.get("warning_lines")==0
            and numeric(fps) and fps>0 and stream.get("requested_seconds")==params.get("seconds")
            and numeric(stream.get("wall_seconds")) and stream["wall_seconds"]>=params["seconds"]*.95
            and len(row.get("captures",[]))==params.get("captures"),"completed measured window, no decoder warnings")
    # Capture and stream deltas are independent. Allow one final write failure
    # only for a completed bounded stream, where FFmpeg intentionally closes.
    needed=DIAG_KEYS+("fastcam_failed_frames_total","fastcam_frames_total")
    missing=[k for k in needed if not (numeric(counters.get(k)) and numeric(captures.get(k)))]
    # An optional counter on old firmware, but mandatory evidence for both
    # measured phases once the boundary hook or counter is observed. A
    # positive delta is a real integrity fault even if other evidence is absent.
    snapshots=(row.get("metrics_before",{}),row.get("metrics_after",{}),before,m)
    boundary_expected=(any(s.get("fastcam_dma_boundary_config")==1 or BOUNDARY_COUNTER in s
                           for s in snapshots)
                       or any(BOUNDARY_COUNTER in phase for phase in (captures,counters)))
    boundary_values=[phase.get(BOUNDARY_COUNTER) for phase in (captures,counters)]
    boundary_bad=any(numeric(v) and v>0 for v in boundary_values)
    if boundary_expected and not all(numeric(v) and v>=0 for v in boundary_values):
        missing.append(BOUNDARY_COUNTER+" (missing/invalid phase delta)")
    init_key=INIT_COUNTERS[0]
    init_values=[phase.get(init_key) for phase in (captures,counters)]
    init_expected=any(s.get("fastcam_dma_v25_config")==1 or init_key in s for s in snapshots) or any(init_key in phase for phase in (captures,counters))
    if init_expected and not all(numeric(v) and v>=0 for v in init_values):
        missing.append(init_key+" (missing/invalid phase delta)")
    version=meta.get("artifact",{}).get("version")
    v29=version=="0.8.21.29" or any(V29+"config" in s for s in snapshots)
    if v29 and not all(v29_verified(row,phase) for phase in ("capture","stream")):
        missing.append("v29 sensor and TX evidence")
    v28=v29 or version=="0.8.21.28" or any("fastcam_dma_v28_config" in s for s in snapshots)
    if v28:
        if (any(s.get("fastcam_dma_v28_config")!=1 for s in snapshots)
                or not v28_trace(row.get("metrics_after",{})) or not v28_stream_trace(stream)):
            missing.append("v28 scheduling evidence")
    v27=v28 or version=="0.8.21.27" or any("fastcam_dma_v27_config" in s for s in snapshots)
    if v27:
        if any(s.get("fastcam_dma_v27_config")!=1 for s in snapshots):
            missing.append("v27 driver hooks")
        missing.extend(k for k in V27_FAULTS+V27_ACTIVITY
                       if not all(numeric(p.get(k)) and p[k]>=0 for p in (captures,counters)))
        previous=before.get("fastcam_stream_session_id")
        if not numeric(previous) or m.get("fastcam_stream_session_id")!=previous+1:
            missing.append("distinct stream session")
    v26_expected=v27 or version=="0.8.21.26" or any(s.get("fastcam_dma_v26_config")==1 for s in snapshots) or any(
        k in phase for phase in (captures,counters) for k in V26_COUNTERS)
    driver_bad=[k for k in V26_COUNTERS+V27_FAULTS+V29_FAULTS for phase in (captures,counters)
             if numeric(phase.get(k)) and phase[k]>0]
    if v26_expected:
        missing.extend(k for k in V26_COUNTERS if not all(numeric(p.get(k)) and p[k]>=0 for p in (captures,counters)))
    if driver_bad:
        require(results,tag+"/integrity",False,"driver or startup faults: "+str(driver_bad))
    elif any(numeric(v) and v>0 for v in init_values):
        require(results,tag+"/integrity",False,"driver init errors (even if recovered): "+str(init_values))
    elif boundary_bad:
        require(results,tag+"/integrity",False,"stale DMA boundary events rejected: "
                +str(boundary_values)+" (capture, stream)")
    elif missing:
        require(results,tag+"/integrity",None,"missing counters: "+", ".join(missing))
    else:
        bad=[k for k in DIAG_KEYS[:-1] if counters[k]!=0 or captures[k]!=0]
        writes=counters[DIAG_KEYS[-1]]
        end_ok = writes==0 or (writes==1 and (terminal_write_verified(stream) if v26_expected else stream.get("status")=="completed_window"))
        ok=(not bad and end_ok and captures[DIAG_KEYS[-1]]==0 and captures["fastcam_failed_frames_total"]==0
            and 0<=writes<=1 and 0<=counters["fastcam_failed_frames_total"]<=writes
            and counters["fastcam_frames_total"]>0)
        require(results,tag+"/integrity",ok,"zero camera errors; at most one end-of-window write; "+str(bad))
    lifecycle=[n.get("camera_lifecycle",{}) for n in network]
    known=all(numeric(n.get(k)) for n in lifecycle for k in (*LIFECYCLE_ERRORS,"claims","opened","released"))
    if known:
        delta={k:lifecycle[1][k]-lifecycle[0][k] for k in (*LIFECYCLE_ERRORS,"claims","opened","released")}
        require(results,tag+"/lifecycle",all(delta[k]==0 for k in LIFECYCLE_ERRORS)
                and all(delta[k]==params["captures"]+1 for k in ("claims","opened","released")),
                "matching capture/stream claims and releases; no lifecycle errors")
    else:
        require(results,tag+"/lifecycle",None,"missing lifecycle counters")
    keys={"fastcam_min_free_internal_heap_bytes":MIN_HEAP,
          "fastcam_stream_heap_min_bytes":MIN_HEAP,"fastcam_video_stack_high_water":MIN_VIDEO_STACK,
          "fastcam_control_stack_high_water":MIN_OTHER_STACK}
    if v26_expected:
        keys["fastcam_stream_fine_heap_min_bytes"]=MIN_HEAP
    if meta.get("target")=="esphome":
        # Native ESPHome loop/API may share a task; report measured actual
        # task headroom under both names if so, never synthetic placeholders.
        keys.update({"fastcam_esphome_loop_stack_high_water":MIN_OTHER_STACK,
                     "fastcam_esphome_api_stack_high_water":MIN_OTHER_STACK})
    else:
        keys.update({"fastcam_telemetry_stack_high_water":MIN_OTHER_STACK,
                     "fastcam_led_stack_high_water":MIN_OTHER_STACK})
    unknown=[k for k in keys if not numeric(m.get(k)) or m[k]<=0]
    low=[k for k,v in keys.items() if numeric(m.get(k)) and 0<m[k]<v]
    alloc_before=before.get("fastcam_alloc_failures_total")
    alloc_after=m.get("fastcam_alloc_failures_total")
    sampled=m.get("fastcam_video_stack_sampled")==1 and numeric(m.get("fastcam_stream_heap_samples")) and m["fastcam_stream_heap_samples"]>0
    if v26_expected:
        sampled=sampled and numeric(m.get("fastcam_stream_fine_heap_samples")) and m["fastcam_stream_fine_heap_samples"]>0
    if low or (v26_expected and m.get("fastcam_stream_tx_heap_stops",0)>0) or (numeric(alloc_after) and numeric(alloc_before) and (alloc_before!=0 or alloc_after!=0)):
        require(results,tag+"/headroom",False,"low headroom or allocation failures: "+str(low))
    elif unknown or not sampled or not numeric(alloc_before) or not numeric(alloc_after):
        require(results,tag+"/headroom",None,"headroom not sampled: "+str(unknown))
    else:
        require(results,tag+"/headroom",True,"heap >=16 KiB; video stack >=1536 B; other stacks >=768 B; no boot-lifetime allocation failures")
    radio_ok=all(n.get("connected") is True and all(n.get(k) is not None for k in NETWORK_FIELDS)
                 and numeric(n.get("rssi")) for n in network)
    # The endpoint counters bracket the whole case, including the gap between
    # capture and stream snapshots. A reconnect to the same AP in that gap
    # can leave both measured phase deltas at zero.
    endpoint_keys=tuple(k.removeprefix("fastcam_") for k in WIFI_COUNTERS)
    phase_values=[d.get(k) for d in (captures,counters) for k in WIFI_COUNTERS]
    endpoint_values=[n.get(k) for n in network for k in endpoint_keys]
    wifi_known=all(numeric(v) and v>=0 for v in phase_values+endpoint_values)
    if not radio_ok or not wifi_known:
        require(results,tag+"/wifi",None,"missing or invalid radio identity, RSSI or Wi-Fi counters")
    else:
        stable=all(network[0][k]==network[1][k] for k in NETWORK_FIELDS)
        wifi_deltas=all(v==0 for v in phase_values)
        endpoint_stable=all(network[0][k]==network[1][k] for k in endpoint_keys)
        clean=stable and wifi_deltas and endpoint_stable
        require(results,tag+"/wifi",True if clean else None,
                "matched radio and no Wi-Fi events across entire case" if clean else "radio or Wi-Fi counters changed during case; rerun")
    final_q=m.get("fastcam_jpeg_quality_setting")
    limit=max(MODES[mode][1],params["max_quality"])
    adaptive_errors=m.get("fastcam_adaptive_quality_errors")
    known_q=numeric(final_q) and numeric(adaptive_errors)
    q_ok=(MODES[mode][1]<=final_q<=limit and adaptive_errors==0 and
          (params["priority"]!=0 or final_q==MODES[mode][1])) if known_q else None
    require(results,tag+"/quality",q_ok,"requested quality and maximum compression respected; no sensor errors")
    return {"fps":fps,"rssi":[n.get("rssi") for n in network],
            "radio":[tuple(n.get(k) for k in NETWORK_FIELDS) for n in network],
            "settings":tuple(settings.get(k) for k in MATCH_FIELDS),
            "uptime":(before.get("fastcam_uptime_seconds"),m.get("fastcam_uptime_seconds"))}

def assess(meta,rows,tag):
    results=[]
    artifact=meta.get("artifact",{})
    params=meta.get("params",{})
    if not (meta.get("schema")==SCHEMA and numeric(params.get("seconds")) and 60<=params["seconds"]<=600
            and params.get("captures")==3 and params.get("repeat")==3
            and type(params.get("priority")) is int and 0<=params["priority"]<=100
            and type(params.get("max_quality")) is int and 1<=params["max_quality"]<=63):
        require(results,tag+"/protocol",None,"missing or unsupported qualification protocol")
        return results,{}
    known_identity=all(all(i.get(k) is not None for k in ("elf_sha256","version","slot","pending","ready","can_update","max_bytes"))
                       for i in (meta.get("identity_before",{}),meta.get("identity_after",{})))
    require(results,tag+"/identity",(match_identity(meta["identity_before"],artifact)
            and match_identity(meta["identity_after"],artifact)
            and meta["identity_before"]["slot"]==meta["identity_after"]["slot"]) if known_identity else None,
            "same confirmed exact ELF throughout run")
    size=artifact.get("app_bytes")
    ak=("app_bytes","slot_bytes","flash_bytes","layout_verified","sha256","partition_sha256")
    require(results,tag+"/flash",(numeric(size) and 0<size<=SLOT_BYTES and artifact.get("slot_bytes")==SLOT_BYTES
            and artifact.get("flash_bytes")==FLASH_BYTES and artifact.get("layout_verified") is True
            and digest(artifact.get("sha256")) and digest(artifact.get("partition_sha256"))) if all(k in artifact for k in ak) else None,
            "verified image and existing 4 MiB / dual-slot layout")
    require(results,tag+"/completed",(meta.get("exit_code")==0 and meta.get("settings_restored") is True)
            if "exit_code" in meta and "settings_restored" in meta else None,
            "benchmark finished and original settings verified after restoration")
    full=set(rows)=={"round-01","round-02","round-03"} and all(set(r)==set(MODES) for r in rows.values())
    require(results,tag+"/rounds",True if full else None,"three full stability rounds")
    measured={mode:[] for mode in MODES}
    previous=None
    for name in sorted(rows):
        for mode in MODES:  # execution order, not alphabetical filenames
            if mode not in rows[name]:
                continue
            x=measure_row(rows[name][mode],mode,params,results,f"{tag}/{name}/{mode}",meta)
            measured[mode].append(x)
            start,end=x["uptime"]
            valid=numeric(start) and numeric(end) and end>=start and (previous is None or start>=previous)
            require(results,f"{tag}/{name}/{mode}/uptime",valid if numeric(start) and numeric(end) else None,
                    "nondecreasing camera uptime")
            if numeric(end):previous=end
    return results,measured

def same_pair(b,c,bdata,cdata,tag,attested):
    results=[]
    comparable=(attested and isinstance(b.get("scene"),str) and bool(b["scene"]) and b["scene"]==c.get("scene")
                and b.get("device_id") and b.get("device_id")==c.get("device_id")
                and b.get("params")==c.get("params"))
    require(results,tag+"/matched-condition",True if comparable else None,
            "same physical camera, operator-attested scene/lighting and identical test parameters")
    for mode in MODES:
        br,cr=bdata.get(mode,[]),cdata.get(mode,[])
        if len(br)!=3 or len(cr)!=3:
            require(results,tag+"/"+mode+"/fps",None,"missing complete matched rounds")
            continue
        records=br+cr
        radio=[r for x in records for r in x["radio"]]
        settings=[x["settings"] for x in records]
        rssi=[r for x in records for r in x["rssi"]]
        same_radio=all(all(v is not None for v in r) and r==radio[0] for r in radio)
        same_settings=all(all(v is not None for v in r) and r==settings[0] for r in settings)
        stable_rssi=all(numeric(v) for v in rssi) and max(rssi)-min(rssi)<=RSSI_TOLERANCE
        if not (comparable and same_radio and same_settings and stable_rssi):
            require(results,tag+"/"+mode+"/fps",None,"settings, AP or RSSI differ (>5 dB spread), or operator attestation missing")
            continue
        old=[x["fps"] for x in br]; new=[x["fps"] for x in cr]
        if not all(numeric(v) and v>0 for v in old+new):
            require(results,tag+"/"+mode+"/fps",None,"missing decoded FPS")
            continue
        med=statistics.median(new)/statistics.median(old)
        worst=min(new)/min(old)
        require(results,tag+"/"+mode+"/fps",med>=MIN_MEDIAN_RATIO and worst>=MIN_WORST_RATIO,
                f"median {statistics.median(old):.3f} -> {statistics.median(new):.3f} FPS ({med*100:.1f}%); "
                f"worst {min(old):.3f} -> {min(new):.3f} ({worst*100:.1f}%)")
    return results

def service_checks(evidence,meta,tag):
    # Attested hardware/HA observations cannot be independently inferred from
    # the direct-camera matrix. Match exact firmware/device and require data,
    # not a single manually toggled 'passed' field.
    results=[]
    if not evidence:
        require(results,tag+"/services",None,"missing operator-recorded Frigate/persistence/OTA evidence")
        return results
    identity_ok=(evidence.get("schema")==SCHEMA and evidence.get("target")==meta.get("target")
                 and evidence.get("device_id")==meta.get("device_id") and digest(evidence.get("elf_sha256"))
                 and evidence["elf_sha256"]==meta.get("artifact",{}).get("elf_sha256")
                 and bool(evidence.get("operator")) and bool(evidence.get("observed_at")))
    if not identity_ok:
        require(results,tag+"/services",None,"evidence does not bind to exact device and ELF")
        return results
    f=evidence.get("frigate",{})
    fkeys=("seconds","connection_samples","max_camera_connections","min_camera_connections",
           "recording_ok","detection_ok","second_viewer_ok","stream_errors","notes")
    if any(f.get(k) is None for k in fkeys) or not all(numeric(f.get(k)) for k in fkeys[:4]+("stream_errors",)):
        require(results,tag+"/frigate",None,"missing observations")
    else:
        ok=(f["seconds"]>=600 and f["connection_samples"]>=120
            and f["min_camera_connections"]==f["max_camera_connections"]==1 and f["stream_errors"]==0
            and all(f[k] is True for k in ("recording_ok","detection_ok","second_viewer_ok")) and bool(f["notes"]))
        require(results,tag+"/frigate",ok,"operator-observed 10 min, >=120 samples, one upstream connection, multiple consumers")
    p=evidence.get("persistence",{})
    before,after=p.get("before",{}),p.get("after",{})
    pknown=all(k in before and k in after for k in PERSIST_FIELDS) and all(k in p for k in ("power_cycle","led_off_after","notes"))
    require(results,tag+"/persistence",
            (p["power_cycle"] is True and p["led_off_after"] is True and bool(p["notes"])
             and all(before[k]==after[k] for k in PERSIST_FIELDS)) if pknown else None,
            "operator-observed settings survive power cycle and LED safely off")
    ota=evidence.get("ota",{})
    okeys=("from_elf_sha256","to_elf_sha256","post_reboot_elf_sha256","confirmed","recovery_tested","notes")
    known=all(ota.get(k) is not None for k in okeys)
    require(results,tag+"/ota",(digest(ota["from_elf_sha256"]) and ota["from_elf_sha256"]!=ota["to_elf_sha256"]
            and ota["to_elf_sha256"]==ota["post_reboot_elf_sha256"]==evidence["elf_sha256"]
            and ota["confirmed"] is True and ota["recovery_tested"] is True and bool(ota["notes"])) if known else None,
            "operator-observed distinct update, confirmed reboot and tested recovery")
    return results

def report(results,output=None,verbose=False):
    status=overall(results)
    for r in results:
        if verbose or r["status"]!="PASS" or r["check"].endswith("/fps"):
            print(f'{r["status"]:7} {r["check"]}: {r["detail"]}')
    print(f"RESULT: {status} ({sum(r['status']=='PASS' for r in results)} passed, "
          f"{sum(r['status']=='FAIL' for r in results)} failed, {sum(r['status']=='BLOCKED' for r in results)} blocked)")
    if output:
        write_json(output,{"schema":SCHEMA,"status":status,"checks":results})
    return {"PASS":0,"FAIL":1,"BLOCKED":2}[status]

def record(args):
    token=os.environ.get("FASTCAM_TOKEN") or getpass.getpass("FastCam control token: ")
    idle(args.host)
    first=identity(args.host,token)
    artifact=find_artifact(first,args.artifact)
    initial=request(args.host,"/api/settings")
    if not initial.get("adaptive_bandwidth_config"):
        raise ValueError("Requires bandwidth-aware v0.8.21.15+ firmware")
    if not initial.get("id") or initial.get("firmware")!=artifact["version"]:
        raise ValueError("Missing or mismatched device/version")
    if any(k not in initial for k in PERSIST_FIELDS) or initial.get("led")!=0:
        raise ValueError("Missing required settings or LED is on; compare with LED off")
    params={"seconds":args.seconds,"captures":3,"repeat":3,
            "priority":args.priority,"max_quality":args.max_quality}
    folder=args.output/(args.label+"-"+dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    folder.mkdir(parents=True,mode=0o700)
    meta={"schema":SCHEMA,"target":"standalone","scene":args.scene,"device_id":initial["id"],
          "started_at":now(),"identity_before":first,"artifact":artifact,"params":params}
    write_json(folder/"qualification.json",meta)
    env=dict(os.environ,FASTCAM_TOKEN=token)
    cmd=[sys.executable,str(Path(__file__).with_name("quality_matrix.py")),args.host,
         "--preset","stability","--seconds",str(args.seconds),"--captures","3","--repeat","3",
         "--adaptive-priority",str(args.priority),"--adaptive-max-quality",str(args.max_quality),
         "--label","matrix","--output",str(folder/"matrix"),"--stop-on-low-heap"]
    try:
        meta["exit_code"]=subprocess.run(cmd,env=env).returncode
    finally:
        dirs=list((folder/"matrix").glob("matrix-*"))
        if len(dirs)==1:meta["matrix_dir"]=str(dirs[0].relative_to(folder))
        try:
            idle(args.host)
            meta["identity_after"]=identity(args.host,token)
            after=request(args.host,"/api/settings")
            meta["settings_restored"]=(after.get("id")==initial["id"] and
                                       all(after.get(k)==initial[k] for k in PERSIST_FIELDS)
                                       and after.get("led")==0)
        except Exception:
            meta["settings_restored"]=False
        meta["finished_at"]=now()
        write_json(folder/"qualification.json",meta)
        print(f"Qualification evidence: {folder}",flush=True)
    return check(folder)

def check(folder,output=None,verbose=False):
    meta,rows=read_run(folder)
    results,_=assess(meta,rows,"reference")
    print("Benchmark checks only; this is not an ESPHome adoption pass.")
    return report(results,output,verbose)

def compare(args):
    results=[]
    runs={}
    for name,path in (("baseline",args.baseline),("candidate",args.candidate),
                      ("fixed-baseline",args.fixed_baseline),("fixed-candidate",args.fixed_candidate)):
        if path is None:
            require(results,name,None,"missing paired qualification record")
            continue
        try:
            meta,rows=read_run(path)
            checks,data=assess(meta,rows,name)
            results.extend(checks)
            runs[name]=(meta,data)
        except (OSError,ValueError,KeyError,TypeError) as exc:
            require(results,name,None,f"unreadable qualification evidence: {exc}")
    for a,b,priority in (("baseline","candidate",100),("fixed-baseline","fixed-candidate",0)):
        if a in runs and b in runs:
            am,ad=runs[a]; bm,bd=runs[b]
            require(results,a+"/target",am.get("target")=="standalone" and bm.get("target")==args.candidate_target,
                    "correct build targets")
            require(results,a+"/priority",am.get("params",{}).get("priority")==priority and bm.get("params",{}).get("priority")==priority,
                    f"qualification priority {priority}")
            results.extend(same_pair(am,bm,ad,bd,a+"-vs-"+b,args.confirm_matched_conditions))
    for a,b in (("baseline","fixed-baseline"),("candidate","fixed-candidate")):
        if a in runs and b in runs:
            am,bm=runs[a][0],runs[b][0]
            require(results,a+"/same-build",am.get("device_id")==bm.get("device_id") and am.get("scene")==bm.get("scene")
                    and am.get("artifact",{}).get("elf_sha256")==bm.get("artifact",{}).get("elf_sha256")
                    and am.get("artifact",{}).get("sha256")==bm.get("artifact",{}).get("sha256"),
                    "adaptive and fixed tests share exact build, scene and device")
    for name,path in (("baseline",args.baseline_evidence),("candidate",args.candidate_evidence)):
        if name in runs:
            try:
                item=read_json(path) if path else None
                results.extend(service_checks(item,runs[name][0],name))
            except (OSError,ValueError,TypeError,KeyError) as exc:
                require(results,name+"/services",None,f"unreadable service evidence: {exc}")
    return report(results,args.output,args.verbose)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="command",required=True)
    r=sub.add_parser("record",help="standalone reference recorder; ESPHome identity adapter is future work")
    r.add_argument("host")
    r.add_argument("--artifact",type=Path)
    r.add_argument("--scene",required=True,help="same physical scene/lighting tag for both targets")
    r.add_argument("--label",default="reference")
    r.add_argument("--seconds",type=int,default=120)
    r.add_argument("--priority",type=int,choices=(0,100),default=100)
    r.add_argument("--max-quality",type=int,default=25)
    r.add_argument("--output",type=Path,default=Path("qualification-results"))
    t=sub.add_parser("evidence-template",help="write empty operator evidence bound to exact benchmark ELF")
    t.add_argument("folder",type=Path)
    t.add_argument("--output",type=Path,required=True)
    k=sub.add_parser("check",help="offline benchmark checks, not adoption pass")
    k.add_argument("folder",type=Path)
    k.add_argument("--output",type=Path)
    k.add_argument("--verbose",action="store_true")
    c=sub.add_parser("compare",help="paired fixed and adaptive tests plus hardware service evidence")
    for name in ("baseline","candidate","fixed-baseline","fixed-candidate","baseline-evidence","candidate-evidence"):
        c.add_argument("--"+name,type=Path)
    c.add_argument("--candidate-target",choices=("standalone","esphome"),default="esphome")
    c.add_argument("--confirm-matched-conditions",action="store_true",help="operator attests same camera position/scene/lighting; radio is also checked")
    c.add_argument("--output",type=Path)
    c.add_argument("--verbose",action="store_true")
    a=p.parse_args()
    try:
        if a.command=="record":
            if not re.fullmatch(r"[A-Za-z0-9.-]+",a.host) or not all(re.fullmatch(r"[A-Za-z0-9_-]+",v) for v in (a.label,a.scene)):
                p.error("host and scene/label must be LAN hostname or safe ASCII labels")
            if not 60<=a.seconds<=600 or not 1<=a.max_quality<=63:
                p.error("seconds 60–600; max compression Q 1–63")
            return record(a)
        if a.command=="evidence-template":
            meta=read_json(a.folder/"qualification.json")
            template={"schema":SCHEMA,"target":meta["target"],"device_id":meta["device_id"],
                      "elf_sha256":meta["artifact"]["elf_sha256"],"operator":None,"observed_at":None,
                      "frigate":dict.fromkeys(("seconds","connection_samples","max_camera_connections",
                        "min_camera_connections","recording_ok","detection_ok","second_viewer_ok","stream_errors","notes")),
                      "persistence":{"before":{},"after":{},"power_cycle":None,"led_off_after":None,"notes":None},
                      "ota":dict.fromkeys(("from_elf_sha256","to_elf_sha256","post_reboot_elf_sha256","confirmed","recovery_tested","notes"))}
            with a.output.open("x") as f:json.dump(template,f,indent=2)
            print(f"Empty evidence template: {a.output}; fill only observed results.")
            return 0
        if a.command=="check":return check(a.folder,a.output,a.verbose)
        return compare(a)
    except (OSError,ValueError,KeyError,RuntimeError,TypeError,IndexError) as exc:
        print(f"BLOCKED: {exc}",file=sys.stderr)
        return 2

if __name__=="__main__":
    raise SystemExit(main())
