import copy
import json
import tempfile
import unittest
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
import qualification as q

def fixture(priority=100,target="standalone",tag="a",fps=10):
    artifact={"version":"0.8.21.15","elf_sha256":tag*64,"sha256":"c"*64,
              "partition_sha256":"d"*64,"app_bytes":1024000,"slot_bytes":q.SLOT_BYTES,
              "flash_bytes":q.FLASH_BYTES,"layout_verified":True}
    identity={"version":artifact["version"],"elf_sha256":artifact["elf_sha256"],"slot":"ota_0",
              "max_bytes":q.SLOT_BYTES,"ready":True,"pending":False,"can_update":True}
    meta={"schema":1,"target":target,"scene":"garden-daylight","device_id":"cam",
          "artifact":artifact,"identity_before":identity,"identity_after":dict(identity),
          "params":{"priority":priority,"max_quality":25,"seconds":120,"captures":3,"repeat":3},
          "exit_code":0,"settings_restored":True}
    rows={}
    uptime=10
    for i in range(1,4):
        group={}
        for mode,case in q.MODES.items():
            settings={k:0 for k in q.MATCH_FIELDS}
            settings.update(dict(zip(q.FIELDS,case)))
            settings.update({"id":"cam","firmware":"0.8.21.15","adaptive_bandwidth_config":True,"adaptive_priority":priority,"adaptive_max_quality":25})
            before={"fastcam_uptime_seconds":uptime,"fastcam_alloc_failures_total":0}
            after={"fastcam_uptime_seconds":uptime+120,"fastcam_alloc_failures_total":0,
                   "fastcam_min_free_internal_heap_bytes":40000,"fastcam_stream_heap_min_bytes":40000,
                   "fastcam_video_stack_sampled":1,"fastcam_stream_heap_samples":100,
                   "fastcam_video_stack_high_water":2000,"fastcam_control_stack_high_water":1000,
                   "fastcam_telemetry_stack_high_water":1000,"fastcam_led_stack_high_water":1000,
                   "fastcam_esphome_loop_stack_high_water":1000,"fastcam_esphome_api_stack_high_water":1000,
                   "fastcam_jpeg_quality_setting":25 if priority else case[1],"fastcam_adaptive_quality_errors":0}
            zero={k:0 for k in (*q.DIAG_KEYS,*q.WIFI_COUNTERS,"fastcam_frames_total","fastcam_failed_frames_total")}
            life={k:0 for k in (*q.LIFECYCLE_ERRORS,"claims","opened","released")}
            net={"connected":True,"rssi":-76,"bssid":"aa:bb","channel":11,"association_bandwidth_mhz":20,
                 "tx_power_quarter_dbm":72,"wifi_power_save":"none","camera_lifecycle":life}
            net.update({k.removeprefix("fastcam_"): 5 for k in q.WIFI_COUNTERS})
            net_after=copy.deepcopy(net)
            for key in ("claims","opened","released"):net_after["camera_lifecycle"][key]=4
            group[mode]={"label":mode,"requested":dict(zip(q.FIELDS,case)),"settings":settings,
                         "network_before":net,"network_after":net_after,"capture_counters":zero,
                         "captures":[{}, {}, {}],"errors":[],
                         "stream":{"status":"completed_window","wall_fps":fps,"requested_seconds":120,
                                   "wall_seconds":120,"warning_lines":0,"metrics_before":before,
                                   "metrics_after":after,"counter_delta":dict(zero,fastcam_frames_total=1000,
                                   fastcam_failed_frames_total=1,fastcam_stream_write_failures_total=1)}}
            uptime+=130
        rows[f"round-{i:02d}"]=group
    return meta,rows

def evidence(meta):
    h=meta["artifact"]["elf_sha256"]
    settings={k:1 for k in q.PERSIST_FIELDS}
    return {"schema":1,"target":meta["target"],"device_id":meta["device_id"],"elf_sha256":h,
            "operator":"test","observed_at":"test",
            "frigate":{"seconds":600,"connection_samples":120,"max_camera_connections":1,
                       "min_camera_connections":1,"recording_ok":True,"detection_ok":True,
                       "second_viewer_ok":True,"stream_errors":0,"notes":"synthetic"},
            "persistence":{"before":settings,"after":dict(settings),"power_cycle":True,
                           "led_off_after":True,"notes":"synthetic"},
            "ota":{"from_elf_sha256":"f"*64,"to_elf_sha256":h,"post_reboot_elf_sha256":h,
                   "confirmed":True,"recovery_tested":True,"notes":"synthetic"}}

class GateTests(unittest.TestCase):
    def test_reference_and_candidate_pass(self):
        # Arrange - complete standalone and candidate evidence.
        a,ar=fixture()
        b,br=fixture(target="esphome",tag="b",fps=9.6)
        # Act
        ac,ad=q.assess(a,ar,"reference");bc,bd=q.assess(b,br,"candidate")
        paired=q.same_pair(a,b,ad,bd,"pair",True)
        # Assert - every numerical and attested service gate passes.
        self.assertEqual(q.overall(ac+bc+paired+q.service_checks(evidence(a),a,"a")+q.service_checks(evidence(b),b,"b")),"PASS")
    def test_regression_rejected(self):
        # Arrange - 6% median regression.
        a,ar=fixture();b,br=fixture(target="esphome",tag="b",fps=9.4)
        # Act / Assert
        _,ad=q.assess(a,ar,"a");_,bd=q.assess(b,br,"b")
        self.assertEqual(q.overall(q.same_pair(a,b,ad,bd,"pair",True)),"FAIL")
    def test_missing_or_mismatched_measurements_block(self):
        # Arrange - a mismatched access point. No meaningful comparison.
        a,ar=fixture();b,br=fixture(target="esphome",tag="b")
        for group in br.values():
            for row in group.values():
                for key in ("network_before","network_after"):
                    row[key]["bssid"]="cc:dd"
        # Act / Assert
        _,ad=q.assess(a,ar,"a");_,bd=q.assess(b,br,"b")
        self.assertEqual(q.overall(q.same_pair(a,b,ad,bd,"pair",True)),"BLOCKED")
        self.assertEqual(q.overall(q.same_pair(a,a,ad,ad,"pair",False)),"BLOCKED")
    def test_wifi_events_between_phases_block(self):
        for counter in q.WIFI_COUNTERS:
            with self.subTest(counter=counter):
                # Arrange - zero phase deltas, same AP, one event in the gap.
                m,rows=fixture();row=next(iter(rows["round-01"].values()))
                row["network_after"][counter.removeprefix("fastcam_")]+=1
                # Act
                checks,_=q.assess(m,rows,"reference")
                # Assert - the cumulative endpoint catches the otherwise invisible event.
                self.assertEqual(q.overall(checks),"BLOCKED")
                self.assertTrue(any(r["status"]=="BLOCKED" and r["check"].endswith("/wifi") for r in checks))

    def test_missing_invalid_or_reset_wifi_endpoint_blocks(self):
        for value in (None, "5", -1, 0):
            with self.subTest(value=value):
                # Arrange - a counter is missing, invalid or decreased.
                m,rows=fixture();row=next(iter(rows["round-01"].values()))
                key=q.WIFI_COUNTERS[0].removeprefix("fastcam_")
                if value is None:
                    del row["network_after"][key]
                else:
                    row["network_after"][key]=value
                # Act
                checks,_=q.assess(m,rows,"reference")
                # Assert - incomplete or reset counters cannot certify continuity.
                self.assertEqual(q.overall(checks),"BLOCKED")
                self.assertTrue(any(r["status"]=="BLOCKED" and r["check"].endswith("/wifi") for r in checks))

    def test_integrity_and_heap_fail_closed(self):
        # Arrange - JPEG error and low heap.
        m,rows=fixture();row=next(iter(rows["round-01"].values()))
        row["stream"]["counter_delta"]["fastcam_jpeg_bad_soi_total"]=1
        row["stream"]["metrics_after"]["fastcam_stream_heap_min_bytes"]=4096
        # Act
        checks,_=q.assess(m,rows,"a")
        # Assert
        self.assertEqual(q.overall(checks),"FAIL")
        self.assertTrue(any(r["status"]=="FAIL" and r["check"].endswith("/integrity") for r in checks))
        self.assertTrue(any(r["status"]=="FAIL" and r["check"].endswith("/headroom") for r in checks))
    def test_stale_boundary_faults_fail_in_either_phase(self):
        for phase in ("capture", "stream"):
            for other_missing in (False, True):
                with self.subTest(phase=phase, other_missing=other_missing):
                    # Arrange - otherwise passing evidence, one stale abort.
                    m,rows=fixture();row=next(iter(rows["round-01"].values()))
                    row["stream"]["metrics_after"]["fastcam_dma_boundary_config"]=1
                    deltas={"capture":row["capture_counters"],"stream":row["stream"]["counter_delta"]}
                    deltas[phase][q.BOUNDARY_COUNTER]=100
                    other="stream" if phase=="capture" else "capture"
                    if not other_missing:
                        deltas[other][q.BOUNDARY_COUNTER]=0
                    # Act
                    checks,_=q.assess(m,rows,"reference")
                    # Assert - positive evidence fails even if the other counter is absent.
                    self.assertEqual(q.overall(checks),"FAIL")
                    self.assertTrue(any(r["status"]=="FAIL" and r["check"].endswith("/integrity")
                                        and "stale DMA boundary" in r["detail"] for r in checks))

    def test_boundary_enabled_missing_or_invalid_delta_blocks(self):
        for phase in ("capture", "stream"):
            for invalid in (None, "0", -1, float("nan")):
                with self.subTest(phase=phase, invalid=invalid):
                    # Arrange - instrumentation is observed even in capture-only evidence.
                    m,rows=fixture();row=next(iter(rows["round-01"].values()))
                    row["metrics_before"]={"fastcam_dma_boundary_config":1}
                    deltas={"capture":row["capture_counters"],"stream":row["stream"]["counter_delta"]}
                    for name in deltas:
                        deltas[name][q.BOUNDARY_COUNTER]=0
                    if invalid is None:
                        del deltas[phase][q.BOUNDARY_COUNTER]
                    else:
                        deltas[phase][q.BOUNDARY_COUNTER]=invalid
                    # Act
                    checks,_=q.assess(m,rows,"reference")
                    # Assert - absent, malformed or reset evidence cannot qualify.
                    self.assertEqual(q.overall(checks),"BLOCKED")
                    self.assertTrue(any(r["status"]=="BLOCKED" and r["check"].endswith("/integrity")
                                        and q.BOUNDARY_COUNTER in r["detail"] for r in checks))

    def test_zero_boundary_deltas_and_legacy_evidence_pass(self):
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                # Arrange - new instrumented clean run, or valid older firmware.
                m,rows=fixture()
                if enabled:
                    for group in rows.values():
                        for row in group.values():
                            row["stream"]["metrics_before"]["fastcam_dma_boundary_config"]=1
                            row["capture_counters"][q.BOUNDARY_COUNTER]=0
                            row["stream"]["counter_delta"][q.BOUNDARY_COUNTER]=0
                # Act
                checks,_=q.assess(m,rows,"reference")
                # Assert
                self.assertEqual(q.overall(checks),"PASS")

    def test_boundary_counter_without_config_is_still_evidence(self):
        # Arrange - config absent, but the stale event counter itself is observed.
        m,rows=fixture();row=next(iter(rows["round-01"].values()))
        row["capture_counters"][q.BOUNDARY_COUNTER]=1
        # Act
        checks,_=q.assess(m,rows,"reference")
        # Assert
        self.assertEqual(q.overall(checks),"FAIL")

    def test_v26_requires_structure_and_terminal_evidence(self):
        # Arrange - complete legacy-shaped row with v26 counters and session.
        m,rows=fixture()
        row=next(iter(rows["round-01"].values()))
        stream=row["stream"]; after=stream["metrics_after"]
        after.update({"fastcam_dma_v26_config":1,"fastcam_stream_session_id":2,
                      "fastcam_stream_end_reason":2,"fastcam_stream_elapsed_ms":120100,
                      "fastcam_stream_tx_heap_stops":0,"fastcam_stream_fine_heap_samples":100,
                      "fastcam_stream_fine_heap_min_bytes":20000})
        stream["metrics_before"]["fastcam_stream_session_id"]=1
        stream.update({"exit_code":255,"runner_sigint":True})
        for phase in (row["capture_counters"],stream["counter_delta"]):
            phase.update({k:0 for k in q.V26_COUNTERS})
        # Act / Assert - v26 evidence present and terminal write correlated.
        results=[]
        q.measure_row(row,row["label"],m["params"],results,"v26",m)
        self.assertEqual(q.overall(results),"PASS")
        # Arrange - marker-valid malformed structure reported by the driver.
        stream["counter_delta"][q.V26_COUNTERS[2]]=1
        # Act / Assert
        results=[];q.measure_row(row,row["label"],m["params"],results,"v26",m)
        self.assertEqual(q.overall(results),"FAIL")
        # Arrange - remove fault but no proof of terminal write.
        stream["counter_delta"][q.V26_COUNTERS[2]]=0
        stream["runner_sigint"]=False
        # Act / Assert
        results=[];q.measure_row(row,row["label"],m["params"],results,"v26",m)
        self.assertEqual(q.overall(results),"FAIL")

    def test_v27_recovered_startup_cannot_qualify(self):
        # Arrange - successful stream, matching session, complete v27 phase counters.
        m,rows=fixture()
        row=next(iter(rows["round-01"].values()))
        stream=row["stream"]
        row["metrics_before"]={};row["metrics_after"]={}
        for snap in (row["metrics_before"],row["metrics_after"],stream["metrics_before"],stream["metrics_after"]):
            snap["fastcam_dma_v27_config"]=1
        stream["metrics_before"]["fastcam_stream_session_id"]=8
        stream["metrics_after"].update(fastcam_stream_session_id=9,fastcam_stream_tx_heap_stops=0,
             fastcam_stream_fine_heap_samples=100,fastcam_stream_fine_heap_min_bytes=32000)
        delta=stream["counter_delta"]
        delta.update(fastcam_stream_write_failures_total=0,fastcam_failed_frames_total=0)
        for phase in (row["capture_counters"],delta):
            phase.update({k:0 for k in q.V26_COUNTERS+q.V27_FAULTS+q.V27_ACTIVITY})
        delta[q.V27_ACTIVITY[0]]=115
        def outcome():
            results=[]
            q.measure_row(row,row["label"],m["params"],results,"v27",m)
            return q.overall(results)
        # Act - compare pressure alone, recovered failed open, missing evidence.
        clean=outcome()
        delta[q.V27_FAULTS[2]]=1
        recovered=outcome()
        del delta[q.V27_FAULTS[2]]
        missing=outcome()
        # Assert
        self.assertEqual((clean,recovered,missing),("PASS","FAIL","BLOCKED"))

    def test_v29_missing_or_failed_guard(self):
        # Arrange - version declares v29 but the snapshots lack readback.
        m,rows=fixture()
        row=next(iter(rows["round-01"].values()))
        row["settings"]["firmware"]=m["artifact"]["version"]="0.8.21.29"
        def result():
            checks=[]
            q.measure_row(row,row["label"],m["params"],checks,"v29",m)
            return q.overall(checks)
        # Act - add a positive fault to otherwise incomplete data.
        absent=result()
        row["stream"]["counter_delta"][q.V29_FAULTS[1]]=1
        breach=result()
        # Assert - missing evidence blocks and a known breach fails.
        self.assertEqual((absent,breach),("BLOCKED","FAIL"))

    def test_v28_missing_scheduling_cannot_qualify(self):
        # Arrange - a normal measured window from a build declaring v28.
        m,rows=fixture()
        row=next(iter(rows["round-01"].values()))
        row["settings"]["firmware"]=m["artifact"]["version"]="0.8.21.28"
        results=[]
        # Act - no scheduling hook returned any data.
        q.measure_row(row,row["label"],m["params"],results,"v28",m)
        # Assert - never infer success from absent telemetry.
        self.assertIn("v28 scheduling evidence",str(results))
        self.assertEqual(q.overall(results),"BLOCKED")

    def test_v25_initialization_failure_gates_qualification(self):
        for value, expected in ((1,"FAIL"), (None,"BLOCKED"), (0,"PASS")):
            with self.subTest(value=value):
                # Arrange - lifecycle endpoint may look clean despite a recovered claim.
                m,rows=fixture();row=next(iter(rows["round-01"].values()))
                row["metrics_before"]={"fastcam_dma_v25_config":1}
                key=q.INIT_COUNTERS[0]
                if value is not None:
                    row["capture_counters"][key]=value
                row["stream"]["counter_delta"][key]=0
                # Act
                checks,_=q.assess(m,rows,"reference")
                # Assert - positive or missing per-phase evidence cannot pass.
                self.assertEqual(q.overall(checks),expected)

    def test_missing_stack_and_round_block(self):
        # Arrange
        m,rows=fixture()
        del rows["round-03"]
        row=next(iter(rows["round-01"].values()))
        del row["stream"]["metrics_after"]["fastcam_video_stack_high_water"]
        # Act / Assert
        checks,_=q.assess(m,rows,"a")
        self.assertEqual(q.overall(checks),"BLOCKED")
    def test_firmware_identity_and_size_rejected(self):
        # Arrange
        m,rows=fixture()
        m["identity_after"]["elf_sha256"]="e"*64
        m["artifact"]["app_bytes"]=q.SLOT_BYTES+1
        # Act / Assert
        checks,_=q.assess(m,rows,"a")
        self.assertEqual(q.overall(checks),"FAIL")
        self.assertTrue(any(r["status"]=="FAIL" and r["check"].endswith("/identity") for r in checks))
        self.assertTrue(any(r["status"]=="FAIL" and r["check"].endswith("/flash") for r in checks))
    def test_fixed_quality_and_missing_services(self):
        # Arrange - a supposedly fixed stream changes Q.
        m,rows=fixture(priority=0);row=next(iter(rows["round-01"].values()))
        row["stream"]["metrics_after"]["fastcam_jpeg_quality_setting"]=25
        # Act / Assert
        checks,_=q.assess(m,rows,"a")
        self.assertEqual(q.overall(checks),"FAIL")
        self.assertEqual(q.overall(q.service_checks(None,m,"a")),"BLOCKED")
        e=evidence(m)
        e["frigate"]["max_camera_connections"]=2
        self.assertEqual(q.overall(q.service_checks(e,m,"a")),"FAIL")
        e["elf_sha256"]="e"*64
        self.assertEqual(q.overall(q.service_checks(e,m,"a")),"BLOCKED")
    def test_generated_csv_contract(self):
        # Arrange
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/"layout.csv"
            p.write_text("\n".join(f"{name},{kind},{sub},{hex(offset)},{hex(size)}," for name,(kind,sub,offset,size) in q.LAYOUT.items()))
            # Act / Assert - valid exact layout, reject changes.
            self.assertTrue(q.verify_layout(p))
            p.write_text(p.read_text().replace("0x1f0000","0x200000"))
            with self.assertRaises(ValueError):q.verify_layout(p)

if __name__=="__main__":
    unittest.main()
