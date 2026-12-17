import sys, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"tools"))
from apply_profile import merge
class ProfileTest(unittest.TestCase):
    def test_preserve_credentials_and_override(self):
        # Arrange - a configured SVGA camera with private credentials.
        old='CONFIG_FC_SSID="private"\nCONFIG_FC_PASSWORD="secret"\nCONFIG_FC_LED_TOKEN="token"\nCONFIG_FC_RESOLUTION=1\nCONFIG_FC_XCLK=20\n'
        profiles=[(ROOT/"profiles"/name).read_text() for name in ["hd.defaults","hd-clock24.defaults"]]
        # Act - overlay higher-resolution and clock profiles.
        result=merge(old,profiles)
        # Assert - preserve credentials, no duplicate settings, correct overlay.
        self.assertIn('CONFIG_FC_SSID="private"\n',result)
        self.assertIn('CONFIG_FC_PASSWORD="secret"\n',result)
        self.assertIn('CONFIG_FC_LED_TOKEN="token"\n',result)
        self.assertIn("CONFIG_FC_RESOLUTION=3\n",result)
        self.assertIn("CONFIG_FC_XCLK=24\n",result)
        self.assertEqual(result.count("CONFIG_FC_XCLK="),1)
        self.assertEqual(merge(result,profiles).strip(),result.strip())
    def test_preferred_direct_rollback(self):
        # Arrange - known reference and experimental overlay.
        profiles=[(ROOT/"profiles"/name).read_text() for name in ("mjpeg.defaults","net-stable.defaults","net-direct.defaults")]
        # Act
        direct=merge("",profiles)
        rollback=merge(direct,profiles[:2])
        # Assert
        self.assertIn("CONFIG_LWIP_TCP_SND_BUF_DEFAULT=32120",direct)
        self.assertIn("CONFIG_ESP_WIFI_TX_BA_WIN=12",direct)
        self.assertIn("CONFIG_FC_DIRECT_MJPEG=y",direct)
        self.assertIn("# CONFIG_FC_DIRECT_MJPEG is not set",rollback)
        self.assertNotIn("CONFIG_FC_DIRECT_MJPEG=y",rollback)
    def test_staging_overlay_and_rollback(self):
        # Arrange - direct reference and both staging sizes.
        base=[(ROOT/"profiles"/name).read_text() for name in ("mjpeg.defaults","net-stable.defaults","net-direct.defaults")]
        four=(ROOT/"profiles"/"net-stage4.defaults").read_text()
        eight=(ROOT/"profiles"/"net-stage8.defaults").read_text()
        # Act
        a=merge("",base+[four])
        b=merge(a,base+[eight])
        c=merge(b,base)
        # Assert
        self.assertIn("CONFIG_FC_MJPEG_STAGING_BYTES=4096",a)
        self.assertIn("CONFIG_FC_MJPEG_STAGING_BYTES=8192",b)
        self.assertIn("CONFIG_FC_MJPEG_STAGING_BYTES=0",c)
        self.assertIn("CONFIG_FC_DIRECT_MJPEG=y",c)
        self.assertIn("CONFIG_LWIP_TCP_SND_BUF_DEFAULT=32120",c)
    def test_camera_core_overlay_and_rollback(self):
        # Arrange - stock camera core and independent network settings.
        base=[(ROOT/"profiles"/name).read_text() for name in ("mjpeg.defaults","net-stable.defaults","net-direct.defaults")]
        overlay=(ROOT/"profiles"/"cam-core1.defaults").read_text()
        # Act - select core1, then restore stock core0.
        experiment=merge("",base+[overlay])
        rollback=merge(experiment,base)
        # Assert - mutually exclusive affinity; preserve network baseline.
        self.assertIn("CONFIG_CAMERA_CORE1=y",experiment)
        self.assertIn("# CONFIG_CAMERA_CORE0 is not set",experiment)
        self.assertIn("# CONFIG_CAMERA_NO_AFFINITY is not set",experiment)
        self.assertIn("CONFIG_CAMERA_CORE0=y",rollback)
        self.assertIn("# CONFIG_CAMERA_CORE1 is not set",rollback)
        self.assertNotIn("CONFIG_CAMERA_CORE1=y",rollback)
        for result in (experiment,rollback):
            self.assertIn("CONFIG_LWIP_TCP_SND_BUF_DEFAULT=32120",result)
            self.assertIn("CONFIG_ESP_WIFI_TX_BA_WIN=12",result)
            self.assertIn("CONFIG_FC_DIRECT_MJPEG=y",result)
            self.assertIn("CONFIG_FC_MJPEG_STAGING_BYTES=0",result)
        self.assertEqual(merge(experiment,base+[overlay]).strip(),experiment.strip())
    def test_iram_overlay_and_rollback(self):
        # Arrange - retain the current direct network and capture affinity.
        base=[(ROOT/"profiles"/name).read_text() for name in ("mjpeg.defaults","net-stable.defaults","net-direct.defaults","cam-core1.defaults")]
        overlay=(ROOT/"profiles"/"net-iram.defaults").read_text()
        # Act
        enabled=merge("",base+[overlay])
        restored=merge(enabled,base)
        # Assert - independent reversible experiment; no extra IRAM variant.
        self.assertIn("CONFIG_LWIP_IRAM_OPTIMIZATION=y",enabled)
        self.assertIn("# CONFIG_LWIP_IRAM_OPTIMIZATION is not set",restored)
        self.assertNotIn("CONFIG_LWIP_IRAM_OPTIMIZATION=y",restored)
        for result in (enabled,restored):
            self.assertIn("# CONFIG_LWIP_EXTRA_IRAM_OPTIMIZATION is not set",result)
            self.assertIn("CONFIG_CAMERA_CORE1=y",result)
            self.assertIn("CONFIG_LWIP_TCP_SND_BUF_DEFAULT=32120",result)
            self.assertIn("CONFIG_FC_MJPEG_STAGING_BYTES=0",result)
        self.assertEqual(merge(enabled,base+[overlay]).strip(),enabled.strip())
    def test_video_core_overlays_and_rollback(self):
        # Arrange - preserve the working DMA64 test's network and camera configuration.
        names = ("mjpeg", "net-stable", "net-direct", "cam-core1", "net-iram")
        base = [(ROOT/"profiles"/(name+".defaults")).read_text() for name in names]
        core0 = (ROOT/"profiles"/"net-video-core0.defaults").read_text()
        core1 = (ROOT/"profiles"/"net-video-core1.defaults").read_text()
        # Act
        a = merge("", base + [core0])
        b = merge(a, base + [core1])
        c = merge(b, base)
        # Assert
        for result, core in ((a, 0), (b, 1), (c, -1)):
            self.assertIn(f"CONFIG_FC_VIDEO_TASK_CORE={core}\n", result)
            self.assertEqual(result.count("CONFIG_FC_VIDEO_TASK_CORE="), 1)
            self.assertIn("CONFIG_CAMERA_CORE1=y", result)
            self.assertIn("CONFIG_FC_DIRECT_MJPEG=y", result)
            self.assertIn("CONFIG_LWIP_TCP_SND_BUF_DEFAULT=32120", result)
            self.assertIn("CONFIG_LWIP_IRAM_OPTIMIZATION=y", result)
            self.assertIn("CONFIG_FC_MJPEG_STAGING_BYTES=0", result)

    def test_pacing_and_early_return_independent_overlays(self):
        # Arrange - unpinned reference profile.
        names = ("mjpeg", "net-stable", "net-direct", "cam-core1", "net-iram")
        base = [(ROOT/"profiles"/(name+".defaults")).read_text() for name in names]
        pace = (ROOT/"profiles"/"net-precise-pace.defaults").read_text()
        early = (ROOT/"profiles"/"net-early-fb.defaults").read_text()
        # Act
        paced = merge("", base + [pace])
        both = merge(paced, base + [pace, early])
        rollback = merge(both, base)
        # Assert
        self.assertIn("CONFIG_FC_PRECISE_PACING=y", paced)
        self.assertIn("# CONFIG_FC_EARLY_FB_RETURN is not set", paced)
        self.assertIn("CONFIG_FC_EARLY_FB_RETURN=y", both)
        self.assertIn("# CONFIG_FC_PRECISE_PACING is not set", rollback)
        self.assertIn("# CONFIG_FC_EARLY_FB_RETURN is not set", rollback)
        for config in (paced, both, rollback):
            self.assertIn("CONFIG_FC_VIDEO_TASK_CORE=-1", config)
            self.assertIn("CONFIG_FC_MJPEG_STAGING_BYTES=0", config)

    def test_video_stack_overlay_and_rollback(self):
        # Arrange - current reference profile with the optional precise pacing.
        names = ("mjpeg", "net-stable", "net-direct", "cam-core1", "net-iram")
        base = [(ROOT/"profiles"/(name+".defaults")).read_text() for name in names]
        stack = (ROOT/"profiles"/"net-video-stack6.defaults").read_text()
        pace = (ROOT/"profiles"/"net-precise-pace.defaults").read_text()
        # Act
        reduced = merge("", base + [stack])
        paced = merge(reduced, [pace])
        rollback = merge(paced, base)
        # Assert - stack, pacing, core affinity and transport stay independent.
        for config in (reduced, paced):
            self.assertIn("CONFIG_FC_VIDEO_STACK_BYTES=6144\n", config)
            self.assertIn("CONFIG_FC_VIDEO_TASK_CORE=-1", config)
            self.assertIn("CONFIG_FC_MJPEG_STAGING_BYTES=0", config)
            self.assertIn("CONFIG_LWIP_TCP_SND_BUF_DEFAULT=32120", config)
        self.assertIn("CONFIG_FC_PRECISE_PACING=y", paced)
        self.assertIn("# CONFIG_FC_PRECISE_PACING is not set", reduced)
        self.assertIn("CONFIG_FC_VIDEO_STACK_BYTES=8192\n", rollback)
        self.assertEqual(rollback.count("CONFIG_FC_VIDEO_STACK_BYTES="), 1)
        self.assertIn("# CONFIG_FC_PRECISE_PACING is not set", rollback)

    def test_transmission_overlays_and_rollback(self):
        # Arrange - independent experimental settings and stock reference.
        base = [(ROOT/"profiles"/(n+".defaults")).read_text() for n in
                ("mjpeg", "net-stable", "net-direct", "cam-core1", "net-iram")]
        names = ("net-tx-diag", "net-fold-trailer", "net-segment8",
                 "net-telemetry-stack2", "net-led-stack1536", "net-nodelay")
        overlays = [(ROOT/"profiles"/(n+".defaults")).read_text() for n in names]
        # Act
        enabled = merge("", base + overlays)
        restored = merge(enabled, base)
        # Assert - experiments independent and reversible.
        for setting in ("CONFIG_FC_TX_DIAGNOSTICS=y", "CONFIG_FC_FOLD_TRAILER=y",
                        "CONFIG_FC_TX_SEGMENT_BYTES=8192", "CONFIG_FC_TELEMETRY_STACK_BYTES=2048",
                        "CONFIG_FC_LED_STACK_BYTES=1536", "CONFIG_FC_TCP_NODELAY=y"):
            self.assertIn(setting, enabled)
            self.assertNotIn(setting, restored)
        for setting in ("# CONFIG_FC_TX_DIAGNOSTICS is not set", "# CONFIG_FC_FOLD_TRAILER is not set",
                        "CONFIG_FC_TX_SEGMENT_BYTES=0", "CONFIG_FC_TELEMETRY_STACK_BYTES=3072",
                        "CONFIG_FC_LED_STACK_BYTES=2048", "# CONFIG_FC_TCP_NODELAY is not set"):
            self.assertIn(setting, restored)
        for config in (enabled, restored):
            self.assertIn("CONFIG_FC_DIRECT_MJPEG=y", config)
            self.assertIn("CONFIG_FC_MJPEG_STAGING_BYTES=0", config)

    def test_independent_transport_tuning(self):
        # Arrange - reference plus unrelated settings.
        base = [(ROOT/"profiles"/(n+".defaults")).read_text() for n in ("mjpeg", "net-stable", "net-direct", "net-nodelay")]
        reference = merge("", base)
        # Act - apply one overlay at a time, then restore.
        for name, expected in (("net-timer100", "CONFIG_LWIP_TCP_TMR_INTERVAL=100"),
                               ("net-timer50", "CONFIG_LWIP_TCP_TMR_INTERVAL=50"),
                               ("net-ba6", "CONFIG_ESP_WIFI_TX_BA_WIN=6"),
                               ("net-snd23", "CONFIG_LWIP_TCP_SND_BUF_DEFAULT=23360")):
            with self.subTest(name=name):
                profile = (ROOT/"profiles"/(name+".defaults")).read_text()
                result = merge(reference, [profile])
                # Assert - preserve unrelated experimental settings.
                self.assertIn(expected, result)
                self.assertIn("CONFIG_FC_TCP_NODELAY=y", result)
                self.assertIn("CONFIG_FC_DIRECT_MJPEG=y", result)
                self.assertIn("CONFIG_LWIP_TCP_TMR_INTERVAL=250", merge(result, base))
        self.assertIn("# CONFIG_FC_TCP_NODELAY is not set", merge(reference, [(ROOT/"profiles/net-nodelay-off.defaults").read_text()]))

    def test_adaptive_overlay_and_rollback(self):
        # Arrange - fixed direct reference and independent adaptive toggles.
        base = [(ROOT/"profiles"/(n+".defaults")).read_text() for n in
                ("mjpeg", "net-stable", "net-direct", "net-timer50")]
        on = (ROOT/"profiles/cam-adaptive.defaults").read_text()
        off = (ROOT/"profiles/cam-adaptive-off.defaults").read_text()
        # Act
        enabled = merge("", base + [on])
        disabled = merge(enabled, [off])
        restored = merge(enabled, base)
        # Assert - default/off restore fixed quality; transport unchanged.
        self.assertIn("CONFIG_FC_ADAPTIVE_QUALITY=y", enabled)
        for config in (disabled, restored):
            self.assertIn("# CONFIG_FC_ADAPTIVE_QUALITY is not set", config)
            self.assertNotIn("CONFIG_FC_ADAPTIVE_QUALITY=y", config)
        for config in (enabled, disabled, restored):
            self.assertIn("CONFIG_LWIP_TCP_TMR_INTERVAL=50", config)
            self.assertIn("CONFIG_FC_DIRECT_MJPEG=y", config)

    def test_adaptive_diagnostics_overlay(self):
        # Arrange - adaptation enabled, existing transport untouched.
        base = [(ROOT/"profiles"/(n+".defaults")).read_text() for n in
                ("mjpeg","net-stable","net-direct","net-timer50","cam-adaptive")]
        on = (ROOT/"profiles/cam-adaptive-diag.defaults").read_text()
        off = (ROOT/"profiles/cam-adaptive-diag-off.defaults").read_text()
        fixed = (ROOT/"profiles/cam-adaptive-off.defaults").read_text()
        # Act
        enabled = merge("",base+[on])
        disabled = merge(enabled,[off])
        restored = merge(enabled,[fixed])
        # Assert - independent rollback and fixed path.
        self.assertIn("CONFIG_FC_ADAPTIVE_DIAGNOSTICS=y",enabled)
        self.assertIn("CONFIG_FC_ADAPTIVE_QUALITY=y",disabled)
        self.assertIn("# CONFIG_FC_ADAPTIVE_DIAGNOSTICS is not set",disabled)
        self.assertIn("# CONFIG_FC_ADAPTIVE_DIAGNOSTICS is not set",restored)
        self.assertIn("# CONFIG_FC_ADAPTIVE_QUALITY is not set",restored)
        for config in (enabled,disabled,restored):
            self.assertIn("CONFIG_LWIP_TCP_TMR_INTERVAL=50",config)
            self.assertIn("CONFIG_FC_DIRECT_MJPEG=y",config)

    def test_tcpip_affinity_overlays(self):
        # Arrange - stock profile and all three mutually exclusive choices.
        base=(ROOT/"profiles/mjpeg.defaults").read_text()
        config=merge("",[base])
        # Act / Assert - independent overlays, reversible and mutually exclusive.
        for name,selected in (("net-tcpip-core0","CPU0"),("net-tcpip-core1","CPU1"),
                              ("net-tcpip-unpinned","NO_AFFINITY")):
            config=merge(config,[(ROOT/"profiles"/(name+".defaults")).read_text()])
            for choice in ("CPU0","CPU1","NO_AFFINITY"):
                key="CONFIG_LWIP_TCPIP_TASK_AFFINITY_"+choice
                self.assertIn(key+"=y" if choice==selected else "# "+key+" is not set",config)
            self.assertIn("CONFIG_FC_VIDEO_TASK_CORE=-1",config)
        self.assertIn("CONFIG_LWIP_TCPIP_TASK_AFFINITY_NO_AFFINITY=y",merge(config,[base]))

    def test_pressure_trace_and_preferred_rollback(self):
        # Arrange - reproducible reference and independent diagnostics.
        def profile(name):return (ROOT/"profiles"/(name+".defaults")).read_text()
        baseline=merge("",[profile("mjpeg"),profile("net-preferred")])
        # Act
        enabled=merge(baseline,[profile("net-pressure"),profile("net-heap-trace")])
        off=merge(enabled,[profile("net-pressure-off"),profile("net-heap-trace-off")])
        # Assert - restore without resetting other settings.
        for setting in ("CONFIG_FC_VIDEO_TASK_CORE=0","CONFIG_FC_VIDEO_STACK_BYTES=6144",
                        "CONFIG_LWIP_TCPIP_TASK_AFFINITY_CPU1=y","CONFIG_FC_ADAPTIVE_QUALITY=y"):
            self.assertIn(setting,baseline)
            self.assertIn(setting,enabled)
            self.assertIn(setting,off)
        self.assertIn("CONFIG_FC_PRESSURE_DIAGNOSTICS=y",enabled)
        self.assertIn("CONFIG_FC_HEAP_TRACE_WINDOW=y",enabled)
        self.assertIn("# CONFIG_FC_PRESSURE_DIAGNOSTICS is not set",off)
        self.assertIn("CONFIG_HEAP_TRACING_OFF=y",off)

    def test_buffer_limits_independent_and_reversible(self):
        # Arrange - preferred reference, including credentials.
        def profile(name):return (ROOT/"profiles"/(name+".defaults")).read_text()
        from apply_profile import key
        def settings(config):return {key(line):line for line in config.splitlines() if key(line)}
        reference=merge('CONFIG_FC_SSID="private"\n',[profile("mjpeg"),profile("net-preferred")])
        original=settings(reference)
        for name,setting,value in (
            ("net-txbuf24","CONFIG_ESP_WIFI_DYNAMIC_TX_BUFFER_NUM",24),
            ("net-txbuf16","CONFIG_ESP_WIFI_DYNAMIC_TX_BUFFER_NUM",16),
            ("net-snd28","CONFIG_LWIP_TCP_SND_BUF_DEFAULT",28032),
            ("net-snd23","CONFIG_LWIP_TCP_SND_BUF_DEFAULT",23360)):
            with self.subTest(profile=name):
                # Act - independent overlay and rollback.
                trial=merge(reference,[profile(name)])
                restored=merge(trial,[profile("net-preferred")])
                # Assert - exactly one setting changes; credentials and affinity retained.
                self.assertEqual(settings(trial),dict(original,**{setting:f"{setting}={value}"}))
                self.assertEqual(settings(restored),original)
        self.assertEqual(original["CONFIG_ESP_WIFI_DYNAMIC_TX_BUFFER_NUM"],"CONFIG_ESP_WIFI_DYNAMIC_TX_BUFFER_NUM=16")
        legacy=merge(reference,[profile("net-txbuf32")])
        self.assertIn("CONFIG_ESP_WIFI_DYNAMIC_TX_BUFFER_NUM=32",legacy)
        self.assertEqual(settings(merge(legacy,[profile("net-txbuf16")])),original)

    def test_adaptive_startup_independent_and_reversible(self):
        # Arrange - reference profile and private credentials.
        def profile(name):return (ROOT/"profiles"/(name+".defaults")).read_text()
        from apply_profile import key
        def settings(config):return {key(line):line for line in config.splitlines() if key(line)}
        reference=merge('CONFIG_FC_SSID="private"\n',[profile("mjpeg"),profile("net-preferred")])
        original=settings(reference)
        # Act
        trial=merge(reference,[profile("cam-adaptive-startup")])
        # Assert - only one option changes; existing adaptive controls stay.
        self.assertEqual(settings(trial),dict(original,CONFIG_FC_ADAPTIVE_STARTUP="CONFIG_FC_ADAPTIVE_STARTUP=y"))
        for name in ("cam-adaptive-startup-off","net-preferred"):
            self.assertEqual(settings(merge(trial,[profile(name)])),original)

    def test_stall_diagnostics_independent_and_reversible(self):
        # Arrange - reference profile and private credentials.
        def profile(name):return (ROOT/"profiles"/(name+".defaults")).read_text()
        from apply_profile import key
        def settings(config):return {key(line):line for line in config.splitlines() if key(line)}
        reference=merge('CONFIG_FC_SSID="private"\n',[profile("mjpeg"),profile("net-preferred")])
        original=settings(reference)
        # Act
        trial=merge(reference,[profile("net-stall")])
        # Assert - only diagnostic setting changed and rollback is exact.
        self.assertEqual(settings(trial),dict(original,CONFIG_FC_STALL_DIAGNOSTICS="CONFIG_FC_STALL_DIAGNOSTICS=y"))
        for name in ("net-stall-off","net-preferred"):
            self.assertEqual(settings(merge(trial,[profile(name)])),original)

    def test_tcpip_priority_independent_and_reversible(self):
        # Arrange - TX16 preferred with priority 18.
        def profile(name):return (ROOT/"profiles"/(name+".defaults")).read_text()
        from apply_profile import key
        def settings(config):return {key(line):line for line in config.splitlines() if key(line)}
        baseline=merge("",[profile("mjpeg"),profile("net-preferred")])
        for priority in (16,20):
            # Act - change only TCP/IP priority.
            trial=merge(baseline,[profile(f"net-tcpip-prio{priority}")])
            # Assert - all other settings unchanged and reversible.
            self.assertEqual(settings(trial),dict(settings(baseline),CONFIG_LWIP_TCPIP_TASK_PRIO=f"CONFIG_LWIP_TCPIP_TASK_PRIO={priority}"))
            self.assertEqual(settings(merge(trial,[profile("net-tcpip-prio18")])),settings(baseline))
            self.assertEqual(settings(merge(trial,[profile("net-preferred")])),settings(baseline))

    def test_deep_trace_is_reversible(self):
        # Arrange - opt-in deep trace.
        def profile(name):return (ROOT/"profiles"/(name+".defaults")).read_text()
        reference=merge("",[profile("mjpeg"),profile("net-preferred")])
        deep=merge(reference,[profile("net-heap-trace-deep")])
        # Act - ordinary trace and disabled profile.
        shallow=merge(deep,[profile("net-heap-trace")])
        restored=merge(deep,[profile("net-preferred")])
        # Assert - ordinary trace explicitly resets the single-frame switch.
        self.assertIn("CONFIG_HEAP_TRACING_STACK_DEPTH=4",deep)
        self.assertIn("CONFIG_FC_HEAP_TRACE_SINGLE_FRAME=y",deep)
        self.assertIn("CONFIG_HEAP_TRACING_STACK_DEPTH=2",shallow)
        self.assertIn("# CONFIG_FC_HEAP_TRACE_SINGLE_FRAME is not set",shallow)
        self.assertIn("# CONFIG_FC_HEAP_TRACE_SINGLE_FRAME is not set",restored)
        self.assertIn("CONFIG_HEAP_TRACING_OFF=y",restored)

    def test_timer25_independent_and_reversible(self):
        # Arrange - preferred startup and diagnostics with private credentials.
        from apply_profile import key
        def profile(name): return (ROOT/"profiles"/(name+".defaults")).read_text()
        def settings(config): return {key(line):line for line in config.splitlines() if key(line)}
        baseline = merge('CONFIG_FC_SSID="private"\n', [profile(n) for n in
            ("mjpeg","net-preferred","net-stall","cam-adaptive-startup")])
        # Act
        trial = merge(baseline,[profile("net-timer25")])
        # Assert - change only timer; preserve RTO, Q14, other settings and rollback.
        self.assertEqual(settings(trial),dict(settings(baseline),
            CONFIG_LWIP_TCP_TMR_INTERVAL="CONFIG_LWIP_TCP_TMR_INTERVAL=25"))
        self.assertEqual(settings(merge(trial,[profile("net-timer50")])),settings(baseline))
        self.assertIn("CONFIG_LWIP_TCP_RTO_TIME=1500",trial)
        self.assertIn("CONFIG_FC_ADAPTIVE_STARTUP=y",trial)

    def test_reject_credentials(self):
        # Arrange / Act / Assert - disallow profiles replacing a secret.
        with self.assertRaises(ValueError):merge("",['CONFIG_FC_PASSWORD="new"'])
if __name__=="__main__":unittest.main()
