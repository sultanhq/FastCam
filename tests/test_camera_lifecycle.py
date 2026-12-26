#!/usr/bin/env python3
"""Source transformation policy tests; real component roundtrip in firmware CI."""
import os
import sys
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from camera_lifecycle import EDITS, PINS, inspect, normalize, transform
from camera_boundary import EDITS as BOUNDARY_EDITS, MARKER as BOUNDARY_MARKER
from camera_diagnostics import transform as diagnostics
from dma_ring import transform as ring
from jpeg_buffer import transform as jpeg
from packed_dma import git_blob_sha

class LifecyclePatchTests(unittest.TestCase):
    def test_shared_engine_sessions(self):
        # Arrange - link the real engine against a host sensor, without the standalone app.
        root=Path(__file__).resolve().parents[1]
        fixtures=root/"tests/engine"
        with tempfile.TemporaryDirectory() as tmp:
            for header in ("sdkconfig","freertos/FreeRTOS","freertos/task","driver/gpio",
                           "driver/ledc","esp_timer","esp_log"):
                stub=Path(tmp)/(header+".h")
                stub.parent.mkdir(exist_ok=True)
                stub.touch()
            include=["-I",tmp,"-I",str(fixtures),"-I",str(root/"engine")]
            # Act - exercise both stock and deferred DVP14 / bandwidth-aware paths.
            for flags in ([],["-DCONFIG_FC_ADAPTIVE_QUALITY","-DCONFIG_FC_ADAPTIVE_BANDWIDTH",
                              "-DCONFIG_FC_ADAPTIVE_STARTUP","-DCONFIG_FC_UXGA_DVP_DIVIDER=14"]):
                exe=Path(tmp)/"session"
                subprocess.run(["cc","-std=c11","-Wall","-Wextra","-Werror",*include,*flags,
                                "-include",str(fixtures/"host.h"),str(root/"engine/camera_engine.c"),
                                str(fixtures/"session.c"),"-o",str(exe)],check=True)
                # Assert - the executable checks ownership, errors, quality and frame returns.
                subprocess.run([str(exe)],check=True)
            # Assert - a C++ adapter can import the C API without ESP-IDF services.
            subprocess.run(["c++","-std=c++17","-Wall","-Wextra","-Werror",*include,
                            "-x","c++","-fsyntax-only","-"],input='#include "camera_engine.h"\n',
                           text=True,check=True)

    def test_v29_actual_qs_and_bounded_dqt(self):
        # Arrange - compile the firmware helpers with a programmable SCCB read.
        app=(Path(__file__).resolve().parents[1]/"engine/camera_engine.c").read_text()
        helper=app[app.index("static bool fc_check_qs"):app.index("static esp_err_t camera_open(")]
        harness=r"""
#include <assert.h>
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include <stdatomic.h>
typedef struct sensor { int (*get_reg)(struct sensor *,int,int); } sensor_t;
static atomic_uint qs_errors;
static int value;
static int read_reg(sensor_t *s,int addr,int mask){
    assert(s && addr==0x44 && mask==255);return value;
}
"""
        cases=r"""
int main(void){
    // Arrange - APP segment, DQT and truncated variants.
    uint8_t jpeg[75]={255,216,255,224,0,2,255,219,0,67};
    sensor_t sensor={read_reg};
    // Act - change one coefficient and simulate a stale quality readback.
    uint32_t first=fc_dqt_signature(jpeg,sizeof jpeg);
    jpeg[74]=19;
    uint32_t second=fc_dqt_signature(jpeg,sizeof jpeg);
    value=16;bool valid=fc_check_qs(&sensor,16);
    value=8;bool stale=fc_check_qs(&sensor,16);
    value=-1;bool error=fc_check_qs(&sensor,16);
    // Assert - no unbounded read, stale state or transport error accepted.
    assert(first && second && first!=second && valid && !stale && !error && qs_errors==2);
    for(size_t n=0;n<sizeof jpeg;n++)assert(!fc_dqt_signature(jpeg,n));
    jpeg[3]=0xda;assert(!fc_dqt_signature(jpeg,sizeof jpeg));
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src=Path(tmp)/"qs.c"
            src.write_text(harness+helper+cases)
            # Act - compile the production helpers.
            subprocess.run(["cc","-std=c11","-Wall","-Wextra","-Werror",str(src),"-o",str(src.with_suffix(""))],check=True)
            # Assert - verify register addressing, failure accounting and bounds.
            subprocess.run([str(src.with_suffix(""))],check=True)

    def test_v28_gpio_install_bounded_handoff(self):
        # Arrange - compile the exact install code with deterministic task scheduling.
        body = EDITS["target/esp32/ll_cam.c"][0][1].split("static bool fc_vsync_registered;",1)[1]
        body = body.split("esp_err_t ll_cam_deinit",1)[0].replace('#include "freertos/task.h"', '')
        harness = r"""
#include <stdint.h>
#include <assert.h>
#include <stddef.h>
#define CONFIG_CAMERA_CORE1 1
#define CONFIG_FREERTOS_UNICORE 0
#define ESP_INTR_FLAG_LOWMED 1
#define ESP_INTR_FLAG_IRAM 2
#define ESP_ERR_NO_MEM 10
#define ESP_ERR_TIMEOUT 11
#define pdPASS 1
typedef int esp_err_t;
static int cpu, launches, calls, fail, ticks, fastcam_dma_vsync_stamped=1;
static void (*worker)(void *);
static int gpio_install_isr_service(int flags) {assert(flags==3);++calls;return 42;}
static int xPortGetCoreID(void) {return cpu;}
static void vTaskDelete(void *p) {assert(!p);}
static void vTaskDelay(int t) {ticks+=t;}
static int xTaskCreatePinnedToCore(void (*f)(void *),const char *name,int bytes,
                                   void *arg,int priority,void *handle,int core) {
    assert(core==1 && !arg && !handle && name && bytes>=2048 && priority>0);
    ++launches;
    if (fail) return 0;
    worker=f;
    return pdPASS;
}
"""
        main = r"""
int main(void) {
    // Arrange - first allocation fails and the next worker runs late.
    fail=1;
    // Act - retry before and after the late callback.
    int alloc=fc_install_gpio();
    fail=0;
    int timeout=fc_install_gpio();
    int retry=fc_install_gpio();
    worker(NULL);
    int received=fc_install_gpio();
    // Assert - a single outstanding installer, no stale caller state or hidden errors.
    assert(alloc==ESP_ERR_NO_MEM && timeout==ESP_ERR_TIMEOUT && retry==timeout);
    assert(launches==2 && ticks==100 && calls==1 && received==42);
    cpu=1;
    assert(fc_install_gpio()==42 && launches==2);
    cpu=0; fastcam_dma_vsync_stamped=0;
    assert(fc_install_gpio()==42 && launches==2 && calls==3);
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)/"gpio.c"
            src.write_text(harness + body + main)
            # Act - run the state machine without an RTOS or camera.
            subprocess.run(["cc","-std=c11","-Wall","-Wextra","-Werror",str(src),"-o",str(src.with_suffix(""))],check=True)
            # Assert - all handoff and fallback assertions pass.
            subprocess.run([str(src.with_suffix(""))],check=True)

    def test_all_anchors_roundtrip(self):
        for path, edits in EDITS.items():
            with self.subTest(path=path):
                # Arrange - unique anchors, preserving unrelated bytes.
                if path == "target/esp32/ll_cam.c":
                    # v26 intentionally revises overlapping v25 sites. A fake
                    # concatenation duplicates function names; use pinned source.
                    root = os.environ.get("FASTCAM_CAMERA_COMPONENT")
                    if not root:
                        continue  # real-component test covers this in CI
                    original = (Path(root)/path).read_text()
                else:
                    original = "\n/* separator */\n".join(edit[0] for edit in edits for _ in range(edit[2] if len(edit)==3 else 1))
                # Act
                patched = transform(path,original)
                # Assert
                self.assertNotEqual(original,patched)
                self.assertEqual(transform(path,patched,undo=True),original)

    def test_unknown_anchor_rejected(self):
        # Arrange
        for path,edits in EDITS.items():
            original = "\n".join(edit[0] for edit in edits for _ in range(edit[2] if len(edit)==3 else 1))
            # Act / Assert - refuse missing and duplicated anchors.
            with self.assertRaises(ValueError):
                transform(path,original.replace(edits[0][0],"/* unknown */",1))
            with self.assertRaises(ValueError):
                transform(path,original+"\n"+edits[0][0])

    def test_pinned_driver_roundtrip_all_modes(self):
        # Arrange - real component resolved by IDF, not approximate fixtures.
        root = os.environ.get("FASTCAM_CAMERA_COMPONENT")
        if not root:
            self.skipTest("set FASTCAM_CAMERA_COMPONENT to exact v2.1.3 source")
        for opts in (dict(contention=False), dict(contention=True),
                     dict(integrity=True), dict(detail=True), dict(events=True)):
            for path, sha in PINS.items():
                with self.subTest(path=path, diagnostics=opts):
                    source = (Path(root) / path).read_bytes().decode("utf-8")
                    self.assertEqual(git_blob_sha(source), sha)
                    if path == "driver/cam_hal.c":
                        source = diagnostics(jpeg(source, percent=200), **opts)
                    elif path == "target/esp32/ll_cam.c":
                        source = ring(source, ring_kib=56, block_kib=8)
                    # Act
                    patched = transform(path, source)
                    # Assert - exact round trip and pinned upstream identity.
                    self.assertEqual(transform(path, patched, undo=True), source)
                    self.assertEqual(git_blob_sha(normalize(path, source)), sha)
                    if path == "driver/cam_hal.c":
                        self.assertEqual(BOUNDARY_MARKER in patched, opts.get("events", False))
                        if opts.get("events"):
                            task = patched.split("static void cam_task(void *arg)", 1)[1]
                            guard = task.index("queued.generation != fc_boundary_active.generation")
                            self.assertLess(guard, task.index("fc_timed_copy"))
                            self.assertLess(task.index("fc_boundary_slots[completed_pos] = fc_boundary_active"),
                                            task.index("xQueueSend(cam_obj->frame_buffer_queue"))
                            self.assertIn("fc_boundary_fb(cam_obj, dma_buffer, FC_BOUNDARY_EOI);", patched)
                            # Assert - the old DMA tail must be detached before restarting;
                            # old buffer ownership/length survives new DMA, and publication
                            # happens only after the staged tail is copied back.
                            close = task[task.index("const int completed_pos"):]
                            self.assertLess(close.index("staged = fc_timed_copy"), close.index("armed = cam_start_frame(&next_pos)"))
                            self.assertLess(close.index("armed = cam_start_frame(&next_pos)"), close.index("memcpy(frame_buffer_event->buf"))
                            self.assertLess(close.index("memcpy(frame_buffer_event->buf"), close.index("xQueueSend(cam_obj->frame_buffer_queue"))
                            self.assertIn("cam_obj->frames[completed_pos].en = 1;", close)
                            self.assertIn("else if (!cam_start_frame(&frame_pos))", close)
                    elif path == "target/esp32/ll_cam.c":
                        arm = patched.split("bool ll_cam_start(", 1)[1].split("esp_err_t ll_cam_config", 1)[0]
                        self.assertLess(arm.index("I2S0.int_clr.in_suc_eof = 1;"), arm.index("I2S_ISR_ENABLE(in_suc_eof)"))
                        self.assertLess(arm.index("I2S0.lc_conf.ahbm_rst = 0;"), arm.index("I2S0.int_clr.in_suc_eof = 1;"))


    def test_sensor_cache_and_failed_resolution(self):
        # Arrange
        edits = EDITS["sensors/ov2640.c"]
        source = "\n/* separator */\n".join(edit[0] for edit in edits)
        # Act
        patched = transform("sensors/ov2640.c", source)
        # Assert - only successful SCCB writes update cache, reset invalidates,
        # DSP restore does not mask original error, pixel format failure propagates.
        self.assertIn("reg_bank = res == 0 ? bank : BANK_MAX;", patched)
        self.assertIn("reg_bank = BANK_MAX; /* software reset", patched)
        self.assertIn("(void)write_reg(sensor, BANK_DSP, R_BYPASS, R_BYPASS_DSP_EN);", patched)
        self.assertIn("return set_pixformat(sensor, sensor->pixformat);", patched)
        self.assertIn("if (!ret) sensor->status.framesize = framesize;", patched)

    def test_deferred_start_precedes_only_warmup(self):
        # Arrange
        source = (Path(__file__).resolve().parents[1] / "engine/camera_engine.c").read_text()
        # Act
        startup = source[source.rindex("static esp_err_t camera_open("):]
        # Assert - successful sensor config and settle before DMA starts.
        self.assertLess(startup.index("fastcam_camera_init_deferred(&c)"),
                        startup.index("sensor->set_special_effect"))
        self.assertLess(startup.index("FC_PHASE_AFTER_SETTLE"),
                        startup.index("fastcam_camera_start_deferred();"))
        self.assertLess(startup.index("fastcam_camera_start_deferred();"),
                        startup.index("esp_camera_fb_get()"))

    def test_recovery_stops_before_reset_and_waits_for_new_event(self):
        # Arrange
        edits = EDITS["driver/cam_hal.c"]
        source = "\n/* separator */\n".join(
            edit[0] for edit in edits for _ in range(edit[2] if len(edit)==3 else 1))
        # Act
        patched = transform("driver/cam_hal.c", source)
        # Assert - recovery stops DMA before discarding event backlog;
        # an overflowing ISR cannot publish or restart an incomplete frame.
        abort = patched.split("static void fc_abort_frame(", 1)[1].split("static bool cam_start_frame", 1)[0]
        self.assertLess(abort.index("ll_cam_stop(cam)"), abort.index("xQueueReset"))
        self.assertLess(abort.index("xQueueReset"), abort.index("__atomic_store_n(&fc_recovery_pending, 0"))
        self.assertIn("!fc_recovery_requested() && ll_cam_start", patched)
        self.assertIn("continue; /* incomplete DMA frame must not be published */", patched)
        self.assertIn("continue; /* wait for a new VSYNC, never replay backlog */", patched)

    def test_boundary_inspection_on_real_component(self):
        # Arrange - IDF-resolved exact sources with the preferred diagnostic stack.
        root = os.environ.get("FASTCAM_CAMERA_COMPONENT")
        if not root:
            self.skipTest("set FASTCAM_CAMERA_COMPONENT to exact v2.1.3 source")
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            for path in PINS:
                source = (Path(root) / path).read_bytes().decode("utf-8")
                if path == "driver/cam_hal.c":
                    source = diagnostics(jpeg(source, percent=200), events=True)
                elif path == "target/esp32/ll_cam.c":
                    source = ring(source, ring_kib=56, block_kib=8)
                dest = temp / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(source)
            # Act / Assert - inspection authorizes only canonical pinned states.
            state, changes = inspect(temp)
            self.assertEqual(state, "stock")
            for path, (_, patched) in changes.items():
                (temp / path).write_text(patched)
            self.assertEqual(inspect(temp)[0], "lifecycle")
            cam = temp / "driver/cam_hal.c"
            cam.write_text(cam.read_text() + "\n/* unexpected change */\n")
            with self.assertRaises(ValueError):
                inspect(temp)

    def test_boundary_records_host_c(self):
        # Arrange - compile the actual inserted C helpers with a minimal driver
        # stub, rather than duplicating the record arithmetic in Python.
        cc = shutil.which("cc")
        self.assertIsNotNone(cc)
        helpers = BOUNDARY_EDITS[1][1].split("static bool cam_start_frame", 1)[0]
        harness = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
typedef struct { unsigned len; } camera_fb_t;
typedef struct { camera_fb_t fb; } frame_t;
typedef struct { unsigned frame_cnt; frame_t *frames; void *event_queue; } cam_obj_t;
static int fc_diag_mux;
#define portENTER_CRITICAL(x) ((void)(x))
#define portEXIT_CRITICAL(x) ((void)(x))
static unsigned uxQueueMessagesWaiting(void *q) { (void)q; return 2; }
static uint32_t esp_timer_get_time(void) { return 140; }
"""
        main = r"""
int main(void) {
    // Arrange - wrap the timer while a frame is in progress.
    fc_boundary_active = (fc_boundary_frame_t){
        .generation=2, .flags=7, .start_vsync=UINT32_MAX-9,
        .arm_begin=UINT32_MAX-4, .arm_end=1, .first_eof=5,
        .end_vsync=99, .end_wait=13, .blocks=9, .bytes=20480, .last_eof=70
    };
    fc_boundary_vsync = fc_boundary_active.start_vsync;
    // Arrange - sender wraps around, including queue and final copy delays.
    fc_arm_dequeued = 100;
    fc_arm_tail_us = 40;
    // Act
    fc_arm_record(UINT32_MAX-99, fc_arm_dequeued, 1800, 2100, 2103, fc_arm_tail_us);
    fc_arm_record(100, 110, 120, 130, 133, 4);
    fc_arm_path(13);
    uint32_t arm[16];
    fastcam_driver_arm(arm);
    // Assert - exact histogram and separate queue/work/lock peaks.
    assert(arm[0] == 2 && arm[1] == 1 && arm[5] == 1);
    assert(arm[7] == 2200 && arm[8] == 200 && arm[9] == 1700);
    assert(arm[10] == 300 && arm[11] == 3 && arm[12] == 40 && arm[13] == 1);
    // Arrange - one exact threshold, five wrapped late timestamps.
    uint32_t slow[36];
    fc_v28_gpio_cpu = 2;
    // Act - include a normal arm between slow events.
    fc_arm_record(0, 1, 2, 3000, 3001, 0);
    for (unsigned i=0; i<5; ++i) {
        fc_boundary_active.generation = 2+i;
        fc_arm_record(UINT32_MAX-99, 3000, 3011, 3020, 3025, 7);
        fc_arm_record(0, 1, 2, 3, 4, 0);
    }
    fastcam_driver_v28(slow);
    fastcam_driver_arm(arm);
    // Assert - full histogram, bounded first four records and wrap-safe stages.
    assert(arm[6]==5 && slow[2]==4 && slow[35]==2);
    assert(slow[3]==2 && slow[4]==UINT32_MAX-99 && slow[5]==3120);
    assert(slow[6]==3100 && slow[7]==11 && slow[8]==9);
    assert(slow[9]==5 && slow[10]==7 && slow[27]==5);
    fc_boundary_active.generation=2;
    assert(fc_boundary_vsync == UINT32_MAX-9);
    fc_boundary_generation = 2;
    assert(fc_boundary_gen() == 2);
    fc_boundary_slots[0] = fc_boundary_active;
    frame_t f[1] = {{{20480}}};
    cam_obj_t cam = {1, f, 0};
    // Act - overflow the bounded history, capture good and EOI records,
    // and simulate an event from a previous generation.
    for (unsigned i=0; i<6; i++)
        fc_boundary_fb(&cam, &f[0].fb, FC_BOUNDARY_EOI);
    for (unsigned i=0; i<6; i++)
        fc_boundary_fb(&cam, &f[0].fb, FC_BOUNDARY_GOOD);
    // Arrange - a pressure-limited write overlaps a stale event.
    fastcam_driver_tx_state(0x80200800u);
    // Act - the write finishes before the diagnostic read.
    fc_boundary_record(FC_BOUNDARY_STALE, &fc_boundary_active, 1, 110, 3);
    fastcam_driver_tx_state(0);
    uint32_t tx[20];
    fastcam_driver_tx_events(tx);
    // Assert - the observed pressure stays attached to the correct slot.
    assert(tx[FC_BOUNDARY_STALE*4]==0x80200800u && tx[FC_BOUNDARY_STALE*4+1]==0);
    uint32_t out[1 + FC_BOUNDARY_GROUPS * FC_BOUNDARY_GROUP_WORDS];
    fastcam_driver_boundary(out);
    // Assert - exact ABI, no lost totals, bounded first four records,
    // unsigned wrap-safe intervals and actual old generation.
    assert(sizeof(out)/sizeof(out[0]) == 291);
    assert(out[0] == 1 && fastcam_driver_stale_boundary() == 1);
    const uint32_t *eoi = out+1+FC_BOUNDARY_EOI*FC_BOUNDARY_GROUP_WORDS;
    assert(eoi[0] == 6 && eoi[1] == 4);
    const uint32_t *r = eoi+2;
    assert(r[0] == 2 && r[1] == 7 && r[2] == 5 && r[3] == 6);
    assert(r[4] == 10 && r[5] == 109 && r[6] == 13);
    assert(r[7] == 9 && r[8] == 20480 && r[9] == 140 && r[12] == 2 && r[13] == 29);
    const uint32_t *stale = out+1+FC_BOUNDARY_STALE*FC_BOUNDARY_GROUP_WORDS;
    assert(stale[0] == 1 && stale[1] == 1 && stale[2+10] == 1);
    const uint32_t *good = out+1+FC_BOUNDARY_GOOD*FC_BOUNDARY_GROUP_WORDS;
    assert(good[0] == 4 && good[1] == 4);
    // Act / Assert - unmatched frame has unavailable flags, not valid zero timing.
    camera_fb_t unmatched = {123};
    fc_boundary_fb(&cam, &unmatched, FC_BOUNDARY_SOI);
    fastcam_driver_boundary(out);
    const uint32_t *soi = out+1+FC_BOUNDARY_SOI*FC_BOUNDARY_GROUP_WORDS;
    assert(soi[0] == 1 && soi[2+1] == 0 && soi[2+8] == 123);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as temp:
            src = Path(temp) / "boundary.c"
            exe = Path(temp) / "boundary"
            src.write_text(harness + helpers + main)
            # Act / Assert - run the actual embedded C on the host.
            subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror",
                            str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

    def test_v25_init_retry_host_c(self):
        # Arrange - extract the actual retry path from the app.
        root = Path(__file__).resolve().parents[1]
        app = (root / "engine/camera_engine.c").read_text()
        retry = app.split("esp_err_t err=deferred?fastcam_camera_init_deferred(&c):esp_camera_init(&c);",1)[1]
        retry = retry.split("    fc_engine_sample(trace,FC_PHASE_AFTER_INIT);",1)[0]
        harness = r"""
#include <assert.h>
#include <stdbool.h>
#define ESP_OK 0
#define ESP_ERR_CAMERA_FAILED_TO_SET_FRAME_SIZE 0x20002
#define ESP_LOGE(...) ((void)0)
#define atomic_fetch_add(p,v) (*(p)+=(v))
#define atomic_store(p,v) (*(p)=(v))
#define pdMS_TO_TICKS(x) (x)
static unsigned camera_init_errors,camera_last_driver_init_error,camera_framesize_retries,camera_framesize_retry_ok;
static int retry_result, calls, idle, delay;
static int fastcam_camera_init_deferred(int *c){(void)c;assert(idle==1 && delay==100);calls++;return retry_result;}
static void fc_engine_idle(void){idle++;}
static void vTaskDelay(int t){delay=t;}
static int run(int err,bool deferred){int c=0;
"""
        cases = r"""
    return 0;
}
int main(void){
    // Arrange
    retry_result=ESP_OK;
    // Act
    assert(run(0x20002,true)==0);
    // Assert - exact original error remains visible after recovery.
    assert(calls==1 && camera_init_errors==1 && camera_framesize_retries==1 &&
           camera_framesize_retry_ok==1 && camera_last_driver_init_error==0x20002);
    // Arrange - another failed claim, then a failed retry.
    idle=delay=0;retry_result=99;
    // Act
    assert(run(0x20002,true)==99);
    // Assert - one retry only, both failures counted.
    assert(calls==2 && camera_init_errors==3 && camera_framesize_retry_ok==1);
    // Arrange / Act - unrelated error and non-deferred firmware.
    assert(run(42,true)==42 && run(0x20002,false)==0x20002);
    // Assert - neither retried.
    assert(calls==2 && camera_init_errors==5);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as temp:
            src = Path(temp) / "init.c"
            exe = Path(temp) / "init"
            src.write_text(harness + retry + cases)
            # Act / Assert
            subprocess.run([shutil.which("cc"), "-std=c11", "-Wall", "-Wextra", "-Werror",
                            str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

    def test_v25_long_eof_recovery_host_c(self):
        # Arrange - compile the actual v25 producer/consumer bookkeeping.
        root = os.environ.get("FASTCAM_CAMERA_COMPONENT")
        if not root:
            self.skipTest("set FASTCAM_CAMERA_COMPONENT to exact v2.1.3 source")
        source = transform("driver/cam_hal.c", diagnostics(jpeg(
            (Path(root) / "driver/cam_hal.c").read_text(), percent=200), events=True))
        frame = source.split("typedef struct {\n    uint32_t generation, flags", 1)[1].split("} fc_boundary_frame_t;", 1)[0]
        helpers = source.split("static uint32_t fc_v25[20];", 1)[1].split("static unsigned fc_boundary_good_count;", 1)[0]
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdbool.h>
#include <string.h>
static int fc_diag_mux;
#define portENTER_CRITICAL(x) ((void)(x))
#define portEXIT_CRITICAL(x) ((void)(x))
typedef struct { unsigned length, size, owner; } lldesc_t;
typedef struct { bool psram_mode; lldesc_t *dma; unsigned dma_node_buffer_size,
    dma_node_cnt, dma_half_buffer_cnt, dma_half_buffer_size; } cam_obj_t;
"""
        cases = r"""
int main(void) {
    // Arrange - v24-like 59 ms silence within a 66 ms frame.
    fc_boundary_frame_t f = {.generation=8,.flags=23,.start_vsync=1000,.arm_begin=1200,
        .last_eof=8000,.end_vsync=67000,.bytes=24576,.blocks=11,.irq_raw=17,
        .irq_enabled=16,.rx_running=1};
    uint32_t out[20];
    lldesc_t dma[4]={{0,2048,1},{10,2048,0},{2049,2048,1},{2048,2048,1}};
    cam_obj_t cam={false,dma,2048,4,1,8192};
    // Act
    fc_v25_tail_nodes(&cam,&f,0);
    fc_v25_eoi(&f);fc_v25_eoi(&f);
    // Assert - no premature request.
    assert(!fc_v25_take_resync());
    // Act
    fc_v25_eoi(&f);
    // Assert - exactly one task-owned recovery and original frame evidence.
    assert(fc_v25_take_resync() && !fc_v25_take_resync());
    fastcam_driver_v25(out);
    assert(out[0]==3 && out[1]==1 && out[2]==1 && out[5]==3);
    assert(out[6]==8 && out[7]==17 && out[10]==59000 && out[11]==66000);
    assert(out[12]==24576 && out[13]==11 && out[15]==200);
    assert(out[16]==4 && out[17]==3 && out[18]==1 && out[19]==1);
    // Arrange - persistent corruption must not trigger unbounded restarts.
    // Act
    for (int i=0;i<100;i++) { f.generation++; fc_v25_eoi(&f);fc_v25_take_resync(); }
    fastcam_driver_v25(out);
    // Assert - all faults counted, only three requests, first snapshot retained.
    assert(out[0]==103 && out[1]==3 && out[2]==3 && out[6]==8);
    // Arrange - first get sees only five long-gap rejects.
    fastcam_driver_warmup(true);
    // Act
    for(int i=0;i<5;i++)fc_v25_eoi(&f);
    bool early=fastcam_driver_warmup(false);
    fastcam_driver_warmup(true);
    for(int i=0;i<6;i++)fc_v25_eoi(&f);
    bool stalled=fastcam_driver_warmup(false);
    // Assert - six consecutive rejects enable recovery once. Normal gets never trigger it.
    assert(!early && stalled && !fastcam_driver_warmup(false));
    // Arrange - a brief EOF gap is not the long-silence syndrome.
    f.last_eof=66000;
    // Act
    fc_v25_eoi(&f);fastcam_driver_v25(out);
    // Assert
    assert(out[0]==114 && !fc_v25_take_resync());
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as temp:
            src = Path(temp) / "recovery.c"
            exe = Path(temp) / "recovery"
            src.write_text(harness + "typedef struct {\n    uint32_t generation, flags" + frame
                           + "} fc_boundary_frame_t;\nstatic uint32_t fc_v25[20];" + helpers + cases)
            # Act / Assert - actual C arithmetic, bounded recovery and frozen snapshot.
            subprocess.run([shutil.which("cc"), "-std=c11", "-Wall", "-Wextra", "-Werror",
                            str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

    def test_v26_jpeg_structure_and_first_eoi(self):
        # Arrange - compile the exact scanner, including marker bytes in APP,
        # stuffed entropy bytes, and a second stale tail EOI.
        from camera_boundary import V26_JPEG
        harness = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>
"""
        cases = r"""
int main(void) {
    // Arrange - baseline single-component 8x8, APP contains a fake EOI.
    uint8_t frame[] = {0xff,0xd8,0xff,0xe0,0,4,0xff,0xd9,
        0xff,0xc0,0,11,8,0,8,0,8,1,1,0x11,0,
        0xff,0xda,0,8,1,1,0,0,63,0,
        0x12,0x34,0xff,0,0x56,0xff,0xd9,0xab,0xff,0xd9};
    int expected=36;
    // Act / Assert - accept only first real EOI, all alignments.
    for (unsigned pad=0;pad<4;pad++) {
        uint8_t buf[64]={0};
        memcpy(buf+pad,frame,sizeof(frame));
        assert(fc_v26_jpeg_end(buf+pad,sizeof(frame),8,8)==expected);
    }
    // Arrange / Act - unexpected entropy marker, even with SOI/EOI present.
    frame[34]=0xd8;
    // Assert
    assert(fc_v26_jpeg_end(frame,sizeof(frame),8,8)<0);
    frame[34]=0;
    // Act / Assert - truncated scan and wrong expected dimensions.
    assert(fc_v26_jpeg_end(frame,37,8,8)<0);
    assert(fc_v26_jpeg_end(frame,sizeof(frame),16,8)<0);
    // Arrange - impossible segment length.
    frame[5]=255;
    // Act / Assert
    assert(fc_v26_jpeg_end(frame,sizeof(frame),8,8)<0);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as temp:
            src=Path(temp)/"jpeg.c"; exe=Path(temp)/"jpeg"
            src.write_text(harness+V26_JPEG+cases)
            subprocess.run([shutil.which("cc"),"-std=c11","-Wall","-Wextra","-Werror",str(src),"-o",str(exe)],check=True)
            subprocess.run([str(exe)],check=True)

    def test_v27_reopen_host_c(self):
        # Arrange - use the app's ownership wrapper with a scripted camera.
        app=(Path(__file__).resolve().parents[1]/"engine/camera_engine.c").read_text()
        fn=app[app.index("static esp_err_t camera_open_owned"):app.index("bool fc_engine_set_quality")]
        harness=r"""
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
typedef int esp_err_t;
typedef int fc_capture_trace_t;
#define ESP_OK 0
#define pdMS_TO_TICKS(x) (x)
#define atomic_fetch_add(p,v) (*(p)+=(v))
static unsigned camera_warmup_restarts,camera_warmup_recovered,calls,idle;
static bool stall;
static int retry_result;
static void fc_engine_idle(void){idle++;}
static void vTaskDelay(int ticks){assert(idle==1 && ticks==101);}
typedef int fc_settings_t;
static int camera_open(const fc_settings_t *active,unsigned q,int *trace,bool *stalled){
    assert(*active==123);
    assert(q==8);
    if(++calls==1){if(stalled)*stalled=stall;return -1;}
    assert(!trace && !stalled && calls==2);
    return retry_result;
}
"""
        cases=r"""
int main(void){
    // Arrange - same first failure with different ownership/retry conditions.
    for(int mode=0;mode<5;mode++){
        int trace=0;calls=idle=camera_warmup_restarts=camera_warmup_recovered=0;
        stall=mode!=0;retry_result=mode==4?-2:0;
        // Act
        const fc_settings_t active=123;
        int result=camera_open_owned(&active,8,mode!=1,mode==2?&trace:NULL);
        // Assert - only a proven stream stall reopens once, under original Q.
        assert(calls==(mode>=3?2u:1u) && idle==camera_warmup_restarts);
        assert(camera_warmup_restarts==(mode>=3) && camera_warmup_recovered==(mode==3));
        assert(result==(mode==3?0:mode==4?-2:-1));
    }
}
"""
        # Act - compile the exact wrapper and run all scenarios.
        with tempfile.TemporaryDirectory() as temp:
            src=Path(temp)/"open.c"; exe=Path(temp)/"open"
            src.write_text(harness+fn+cases)
            subprocess.run(["cc","-std=c11","-Wall","-Wextra","-Werror",str(src),"-o",str(exe)],check=True)
            subprocess.run([str(exe)],check=True)
        # Assert - clean teardown is required before a stall is actionable.
        self.assertIn("if(long_stall && closed==ESP_OK)*stalled=true;",app)

    def test_v27_slot_and_descriptor_ownership(self):
        # Arrange - generate both halves of the pinned driver.
        root=os.environ.get("FASTCAM_CAMERA_COMPONENT")
        if not root:
            self.skipTest("requires pinned camera component")
        ll=transform("target/esp32/ll_cam.c",(Path(root)/"target/esp32/ll_cam.c").read_text())
        hal=transform("driver/cam_hal.c",diagnostics(jpeg((Path(root)/"driver/cam_hal.c").read_text(),percent=200),events=True))
        # Act - isolate rearm and producer copy.
        arm=ll.split("bool ll_cam_start(",1)[1].split("esp_err_t ll_cam_config",1)[0]
        copy=hal.split("bool detach =",1)[1].split("frame_buffer_event->len += copied;",1)[0]
        # Assert - no descriptor edits on a running DMA chain or after start.
        self.assertNotIn("esp_ipc_call_blocking",ll)
        self.assertLess(arm.index("ahbm_rst = 0"),arm.index("node->length = 0"))
        self.assertLess(arm.index("node->owner = 1"),arm.index("I2S0.in_link.start = 1"))
        self.assertLess(copy.index("fc_timed_copy"),copy.index("++fc_v26_consumed"))
        self.assertLess(copy.index("++fc_v26_consumed"),copy.index("memcpy(dst, fc_tail"))
        self.assertLess(copy.index("if (copy_fault)"),copy.index("memcpy(dst, fc_tail"))
        self.assertLess(hal.index("cam_give(dma_buffer);",hal.index("skip_eoi_check:")),hal.index("if (fc_v27_warming && fc_v27_long_run >= 6)"))

    def test_v27_backlog_copy_host_c(self):
        # Arrange - compile the exact producer copy against a ring that wraps
        # as soon as the consumer releases the slot.
        root=os.environ.get("FASTCAM_CAMERA_COMPONENT")
        if not root:
            self.skipTest("requires pinned camera component")
        hal=transform("driver/cam_hal.c",diagnostics(jpeg((Path(root)/"driver/cam_hal.c").read_text(),percent=200),events=True))
        block=hal[hal.index("bool detach ="):hal.index("frame_buffer_event->len += copied;")+len("frame_buffer_event->len += copied;")]
        harness=r"""
#include <stdint.h>
#include <stdbool.h>
#include <string.h>
#include <assert.h>
typedef struct { bool jpeg_mode; unsigned dma_half_buffer_size,dma_half_buffer_cnt,event_queue; uint8_t *dma_buffer; } cam_t;
typedef struct {uint8_t *buf;size_t len;} frame_t;
static uint8_t ring[8192],fc_tail[2048],output[2050];
static unsigned fc_v26_consumed,fc_v27_detached,aborted;
static bool fault;
#define portENTER_CRITICAL(x) ((void)0)
#define portEXIT_CRITICAL(x) memset(ring,0,sizeof ring)
#define uxQueueMessagesWaiting(x) (x)
#define fc_recovery_requested() fault
#define fc_abort_frame(x) (++aborted)
#define fastcam_driver_detached() fc_v27_detached
#define fc_sample_start 0
static size_t fc_timed_copy(cam_t *c,uint8_t *dst,uint8_t *src,size_t n,bool sample,bool final){
    (void)c;(void)sample;(void)final;
    assert(!fc_v26_consumed);
    memcpy(dst,src,n/4);return n/4;
}
int main(void){
    for(int mode=0;mode<3;++mode){
        // Arrange - direct, queued, then queued with a racing abort.
        cam_t cam={true,8192,1,mode!=0,ring};cam_t *cam_obj=&cam;
        frame_t frame={output,1};frame_t *frame_buffer_event=&frame;
        int cnt=0;size_t pixels_per_dma=2048;
        fault=mode==2;fc_v26_consumed=fc_v27_detached=aborted=0;
        memset(ring,0x39,sizeof ring);memset(output,0xaa,sizeof output);
        // Act
        do {
"""
        cases=r"""
        } while(0);
        // Assert - no ring reread, no copy from aborted scratch, guard bytes intact.
        assert(fc_v26_consumed==1 && aborted==fault && fc_v27_detached==(mode==1));
        assert(frame.len==(fault?1u:2049u) && output[0]==0xaa && output[2049]==0xaa);
        for(int i=1;i<=2048;i++)assert(output[i]==(fault?0xaa:0x39));
    }
}
"""
        # Act - compile and run.
        with tempfile.TemporaryDirectory() as temp:
            src=Path(temp)/"backlog.c";exe=Path(temp)/"backlog"
            src.write_text(harness+block+cases)
            subprocess.run(["cc","-std=c11","-Wall","-Wextra","-Werror",str(src),"-o",str(exe)],check=True)
            # Assert - the harness exits successfully for all three paths.
            self.assertEqual(subprocess.run([str(exe)]).returncode,0)

    def test_v26_irq_order_and_ring_guard(self):
        # Arrange - actual pinned sources with diagnostic layer.
        root=os.environ.get("FASTCAM_CAMERA_COMPONENT")
        if not root:
            self.skipTest("requires exact component")
        ll=transform("target/esp32/ll_cam.c",(Path(root)/"target/esp32/ll_cam.c").read_text())
        hal=transform("driver/cam_hal.c",diagnostics(jpeg((Path(root)/"driver/cam_hal.c").read_text(),percent=200),events=True))
        # Act - inspect actual IRQ and guard order, compile the arithmetic helper.
        vs=ll.split("static void IRAM_ATTR ll_cam_vsync_isr",1)[1].split("static void IRAM_ATTR ll_cam_dma_isr",1)[0]
        eof=ll.split("static void IRAM_ATTR ll_cam_dma_isr",1)[1].split("void fastcam_dma_end_snapshot",1)[0]
        # Assert - stop physical RX, flush old EOF, then close and unlock.
        self.assertLess(vs.index("I2S0.conf.rx_start = 0"),vs.index("fastcam_dma_send_stamped(cam"))
        self.assertLess(vs.index("fastcam_dma_send_stamped(cam"),vs.index("fastcam_dma_vsync_stamped(cam"))
        self.assertLess(vs.index("fastcam_dma_vsync_stamped(cam"),vs.index("fastcam_dma_snapshot_done();"))
        self.assertLess(eof.index("fastcam_dma_send_stamped(cam"),eof.rindex("fastcam_dma_snapshot_done();"))
        self.assertIn("addr & 0xfffffu",hal)
        self.assertIn("fc_v26_produced, fc_v26_consumed",hal)
        close=hal.split("esp_err_t cam_deinit(void)",1)[1].split("void cam_stop(void)",1)[0]
        self.assertLess(close.index("fc_shutdown, 1"),close.index("ll_cam_deinit(cam_obj)"))
        self.assertLess(close.index("fc_shutdown_ack"),close.index("vTaskDelete"))
        self.assertLess(close.index("vTaskDelete"),close.index("vQueueDelete"))
        self.assertIn("if (cam_obj) return ESP_ERR_INVALID_STATE;",hal)
        fn=hal.split("static inline __attribute__((always_inline)) bool fc_v26_room",1)[1].split("\n}",1)[0]
        with tempfile.TemporaryDirectory() as temp:
            src=Path(temp)/"ring.c";exe=Path(temp)/"ring"
            src.write_text("#include <assert.h>\n#include <stdbool.h>\n#include <stdint.h>\nstatic inline bool fc_v26_room"+fn+"\n}\n"+r"""
int main(void){
    // Arrange - seven blocks, five outstanding including in-flight copy.
    // Act / Assert - sixth accepted, seventh fails before ring laps.
    assert(fc_v26_room(5,0,7));
    assert(!fc_v26_room(6,0,7));
    // Arrange / Act - consumer completed one copy and uint32 wrap.
    // Assert
    assert(fc_v26_room(6,1,7));
    assert(fc_v26_room(2,UINT32_MAX-2,7));
    assert(!fc_v26_room(3,UINT32_MAX-2,7));
    return 0;
}
""")
            subprocess.run([shutil.which("cc"),"-std=c11","-Wall","-Wextra","-Werror",str(src),"-o",str(exe)],check=True)
            subprocess.run([str(exe)],check=True)

    def test_v26_bounded_stream_heap_guard_host_c(self):
        # Arrange - actual firmware send helper, controlled heap and send stub.
        app=(Path(__file__).resolve().parents[1]/"main/main.c").read_text()
        guard=app.split("#define FC_TX_HEAP_RESERVE",1)[1].split("static esp_err_t video_write",1)[0]
        harness=r"""
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <assert.h>
#define CONFIG_FC_TX_SEGMENT_BYTES 0
#define atomic_fetch_add(p,v) (*(p)+=(v))
typedef struct { int unused; } httpd_req_t;
static bool pressure;
static bool pressure_now(void){return pressure;}
static bool (*fastcam_driver_pressure)(void)=pressure_now;
static unsigned stream_dma_throttles;
static unsigned stream_tx_heap_waits,stream_tx_heap_stops,free_now=60000;
static unsigned writes,sent,peak,recover_at,fail_at,ticks;
static int64_t now;
static unsigned sample_fine_heap(void){return free_now;}
static int64_t esp_timer_get_time(void){return now;}
static void vTaskDelay(int t){(void)t;now+=10000;if(++ticks==recover_at)free_now=60000;}
static unsigned tx_yields,tx_post_low,state;
static bool tx_prior_pressure;
static int64_t tx_next_yield;
static void publish(uint32_t v){state=v;}
static void (*fastcam_driver_tx_state)(uint32_t)=publish;
static bool partial;
static int stream_http_write(void *r,const char *p,size_t n){
    (void)r;
    assert(p && n>0 && n<=8192 && (state&32767u)==n);
    assert((state>>31)==pressure);
    if(++writes==fail_at)return -1;
    if(partial && writes==1){n=123;free_now=15000;}
    sent+=n;if(n>peak)peak=n;return (int)n;
}
typedef int (*writer)(void *,const char *,size_t);
static bool fc_write_all(writer fn,void *r,const char *p,size_t n){
    while(n){
        int part=fn(r,p,n);
        if(part<=0 || (size_t)part>n)return false;
        p+=part;n-=part;
    }
    return true;
}
"""
        cases=r"""
int main(void){
    httpd_req_t req={0};static char payload[40000];
    // Arrange - healthy memory.
    // Act / Assert - bounded sends, all original bytes, no pressure delay.
    assert(stream_payload_guarded(&req,payload,sizeof payload));
    assert(sent==sizeof payload && peak==8192 && writes==5 && !stream_tx_heap_waits);
    // Arrange - camera is behind but heap is healthy.
    pressure=true;writes=sent=peak=0;
    // Act
    bool complete=stream_payload_guarded(&req,payload,sizeof payload);
    // Assert - one bounded yield, no missing data or heap wait.
    assert(complete && peak==2048 && stream_dma_throttles==20 && sent==sizeof payload && ticks==1 && tx_yields==1 && !state);
    pressure=false;
    // Arrange - pressure recovers.
    ticks=0;free_now=20000;recover_at=2;writes=sent=0;
    // Act / Assert - drain wait resumes original payload once.
    assert(stream_payload_guarded(&req,payload,sizeof payload));
    assert(ticks==2 && sent==sizeof payload && stream_tx_heap_waits==1);
    // Arrange - persistent memory starvation.
    free_now=10000;recover_at=0;writes=sent=0;
    // Act / Assert - no write, bounded stop, no replay.
    assert(!stream_payload_guarded(&req,payload,sizeof payload));
    assert(!writes && !sent && stream_tx_heap_stops==1 && ticks==7);
    // Arrange - peer fails on second segment.
    free_now=60000;writes=sent=0;fail_at=2;
    // Act / Assert - do not retry a partially sent frame.
    assert(!stream_payload_guarded(&req,payload,sizeof payload));
    assert(writes==2 && sent==8192 && !state);
    // Arrange - socket accepts a prefix and allocations consume the reserve.
    writes=sent=ticks=0;fail_at=0;partial=true;recover_at=1;
    // Act - recheck the budget before sending the remainder.
    bool resumed=stream_payload_guarded(&req,payload,sizeof payload);
    // Assert - exactly the original byte count and one post-send breach.
    assert(resumed && sent==sizeof payload && ticks==1 && tx_post_low==1 && !state);
    // Arrange - moderate pressure limits the send before reaching the floor.
    partial=false;peak=0;free_now=32768;
    // Act
    bool limited=stream_payload_guarded(&req,payload,sizeof payload);
    // Assert
    assert(limited && peak==4096);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as temp:
            src=Path(temp)/"tx.c";exe=Path(temp)/"tx"
            src.write_text(harness+"#define FC_TX_HEAP_RESERVE"+guard+cases)
            subprocess.run([shutil.which("cc"),"-std=c11","-Wall","-Wextra","-Werror",str(src),"-o",str(exe)],check=True)
            subprocess.run([str(exe)],check=True)

    def test_v25_irq_snapshot_and_packed_copy(self):
        # Arrange - actual pinned low-level source.
        root = os.environ.get("FASTCAM_CAMERA_COMPONENT")
        if not root:
            self.skipTest("set FASTCAM_CAMERA_COMPONENT to exact v2.1.3 source")
        raw = (Path(root) / "target/esp32/ll_cam.c").read_text()
        # Act
        patched = transform("target/esp32/ll_cam.c", raw)
        # Assert - lock stamp before register read; unlock both branches.
        irq = patched.split("static void IRAM_ATTR ll_cam_dma_isr", 1)[1].split("void fastcam_dma_end_snapshot", 1)[0]
        self.assertLess(irq.index("fastcam_dma_generation()"), irq.index("I2S0.int_st;"))
        self.assertEqual(irq.count("fastcam_dma_snapshot_done();"), 2)
        self.assertLess(irq.index("I2S0.int_clr.val"), irq.rindex("fastcam_dma_snapshot_done();"))
        # Arrange - compile real packed copy and exercise aligned/unaligned destinations.
        fn = patched.split("static size_t IRAM_ATTR ll_cam_dma_filter_jpeg(", 1)[1].split("\n}", 1)[0]
        harness = r"""
#include <stdint.h>
#include <stddef.h>
#include <assert.h>
#define IRAM_ATTR
typedef struct { uint8_t unused0, sample1, unused2, unused3; } dma_elem_t;
"""
        cases = r"""
int main(void) {
    // Arrange - representative marker bytes, uneven length and guard bytes.
    dma_elem_t in[19]={0};
    _Alignas(4) uint8_t out[24];
    for(unsigned i=0;i<19;i++) in[i].sample1=(uint8_t)(255-i*17);
    for(unsigned offset=0; offset<4; offset++) {
        for(unsigned i=0;i<24;i++) out[i]=0x42;
        // Act
        size_t n=ll_cam_dma_filter_jpeg(out+offset,(const uint8_t*)in,sizeof(in));
        // Assert - byte-for-byte, no overwritten trailing bytes.
        assert(n==19);
        for(unsigned i=0;i<19;i++) assert(out[offset+i]==in[i].sample1);
        assert(out[offset+19]==0x42);
    }
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as temp:
            src = Path(temp) / "packed.c"
            exe = Path(temp) / "packed"
            src.write_text(harness + "static size_t IRAM_ATTR ll_cam_dma_filter_jpeg(" + fn + "\n}\n" + cases)
            # Act / Assert
            subprocess.run([shutil.which("cc"), "-std=c11", "-Wall", "-Wextra", "-Werror",
                            str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

    def test_v24_tail_handoff_host_c(self):
        # Arrange - extract the actual patched VSYNC branch, mock DMA reset
        # overwriting the ring and queue ownership, then compile/run on host.
        root = os.environ.get("FASTCAM_CAMERA_COMPONENT")
        if not root:
            self.skipTest("set FASTCAM_CAMERA_COMPONENT to exact v2.1.3 source")
        raw = (Path(root) / "driver/cam_hal.c").read_text()
        source = transform("driver/cam_hal.c", diagnostics(jpeg(raw, percent=200), events=True))
        branch = source.split("} else if (cam_event == CAM_VSYNC_EVENT) {", 1)[1]
        branch = branch.split("\n                }\n            }\n            break;", 1)[0]
        stub = r"""
#include <assert.h>
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include <string.h>
#define FC_BOUNDARY_SLOTS 8
#define FC_BOUNDARY_OVERFLOW 4
#define CAM_STATE_IDLE 0
#define pdTRUE 1
#define ESP_CAMERA_ETS_PRINTF(...) ((void)0)
#define DRAM_STR(x) x
#define portENTER_CRITICAL(x) ((void)0)
#define portEXIT_CRITICAL(x) ((void)0)
typedef struct { unsigned len; uint8_t *buf; } camera_fb_t;
typedef struct { camera_fb_t fb; int en; } frame_t;
typedef struct {
    frame_t frames[3]; bool jpeg_mode, psram_mode;
    unsigned fb_size, dma_half_buffer_cnt, dma_half_buffer_size, recv_size, state;
    uint8_t *dma_buffer; void *frame_buffer_queue, *event_queue;
} cam_t;
typedef struct { unsigned end_vsync, end_wait, blocks, flags, bytes, last_eof, irq_raw, irq_enabled, rx_running, end_pending; } boundary_t;
static boundary_t fc_boundary_active, fc_boundary_slots[8];
static void fc_v25_tail_nodes(cam_t *c,boundary_t *f,unsigned n){(void)c;(void)f;(void)n;}
static uint32_t fc_arm_tail_us;
static cam_t cam, *cam_obj=&cam;
static uint8_t ring[16384], old[4096], other[4096], third[4096], fc_tail[2048];
static unsigned path, published, starts, attempts, pending, aborts, full, recover_on_arm,recover_after_arm;
static unsigned clock_us;
static unsigned esp_timer_get_time(void){return ++clock_us;}
static void ll_cam_stop(cam_t *c){(void)c;}
static void fc_integrity_inc(unsigned i){(void)i;}
static void fc_diag_inc(unsigned i){(void)i;}
static bool fc_recovery_requested(void){return pending;}
static void fc_abort_frame(cam_t *c){++aborts;c->state=CAM_STATE_IDLE;pending=0;}
static unsigned uxQueueMessagesWaiting(void *q){(void)q;return 0;}
static void fc_boundary_record(unsigned k,boundary_t *f,unsigned g,unsigned t,unsigned p){
    (void)k;(void)f;(void)g;(void)t;(void)p;
}
static size_t fc_timed_copy(cam_t *c,uint8_t *out,const uint8_t *in,size_t n,bool s,bool final){
    (void)c;(void)s;(void)final;for(size_t i=0;i<n/4;i++)out[i]=in[4*i];return n/4;
}
static bool cam_start_frame(int *pos){
    ++attempts;
    if(recover_on_arm){pending=1;return false;}
    for(int i=0;i<3;i++)if(cam.frames[i].en){
        *pos=i;++starts;memset(ring,0xee,sizeof(ring));if(recover_after_arm)pending=1;return true;
    }
    return false;
}
static int xQueueSend(void *q,void *ptr,int wait){
    (void)q;(void)wait;
    camera_fb_t *frame=*(camera_fb_t **)ptr;
    assert(frame==&cam.frames[0].fb && frame->len==4096);
    assert(frame->buf[2048]==0x5a && frame->buf[4095]==0x5a);
    assert(fc_boundary_slots[0].bytes==4096 && cam.frames[0].en==0);
    if(full){full=0;return 0;}
    ++published;return pdTRUE;
}
static int xQueueReceive(void *q,void *ptr,int wait){
    (void)q;(void)wait;*(camera_fb_t **)ptr=&cam.frames[1].fb;return pdTRUE;
}
static void cam_give(camera_fb_t *fb){assert(fb==&cam.frames[1].fb);cam.frames[1].en=1;}
static void fc_arm_path(unsigned p){path=p;}
static int run(void){
    int frame_pos=0,cnt=1;
    camera_fb_t *frame_buffer_event=&cam.frames[0].fb;
    size_t pixels_per_dma=2048;
    unsigned fc_sample_start=0,fc_dequeued_us=20;
    struct {unsigned enqueued_us,generation,raw,enabled,running;} queued={10,1,1,2,1};
    do {
"""
        cases = r"""
    } while(0);
    return frame_pos;
}
static void setup(void){
    memset(&cam,0,sizeof(cam));memset(ring,0x5a,sizeof(ring));memset(old,0,sizeof(old));
    cam.frames[0]=(frame_t){{2048,old},1};
    cam.frames[1]=(frame_t){{123,other},1};
    cam.frames[2]=(frame_t){{123,third},0};
    cam.jpeg_mode=true;cam.fb_size=4096;cam.dma_half_buffer_cnt=2;
    cam.dma_half_buffer_size=8192;cam.dma_buffer=ring;cam.state=1;
    path=published=starts=attempts=pending=aborts=full=recover_on_arm=recover_after_arm=0;
}
int main(void){
    // Arrange
    setup();
    // Act / Assert - early restart overwrites ring, but published tail is intact.
    assert(run()==1 && published==1 && starts==1 && path==13);
    assert(cam.frames[1].fb.len==0 && cam.frames[0].en==0);
    // Arrange - no spare buffer until queue eviction returns one.
    setup();cam.frames[1].en=0;full=1;
    // Act / Assert - fallback after publication; no double start or wrong slot.
    assert(run()==1 && published==1 && attempts==2 && starts==1 && path==14);
    // Arrange - overflow occurs at the early-restart recovery guard.
    setup();recover_on_arm=1;
    // Act / Assert - incomplete old frame never published; its slot released.
    assert(run()==0 && aborts==1 && published==0 && starts==0 && cam.frames[0].en==1);
    // Arrange - overflow races a successful replacement arm.
    setup();recover_after_arm=1;
    // Act
    int slot = run();
    // Assert - release the completed slot, abort replacement, no publication.
    assert(slot==0 && aborts==1 && published==0 && starts==1);
    assert(cam.frames[0].en==1 && cam.frames[1].en==1 && cam.state==CAM_STATE_IDLE);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as temp:
            src = Path(temp) / "tail.c"
            exe = Path(temp) / "tail"
            src.write_text(stub + branch + cases)
            # Act / Assert - execute actual source branch, not a Python model.
            subprocess.run([shutil.which("cc"), "-std=c11", "-Wall", "-Wextra", "-Werror",
                            str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

    def test_stale_boundary_event_is_counted(self):
        # Arrange
        from quality_matrix import BOUNDARY_COUNTER, DIAG_KEYS, counter_delta, fault_rate, integrity_flags
        before = {"fastcam_uptime_seconds": 1, "fastcam_frames_total": 0,
                  "fastcam_failed_frames_total": 0, "fastcam_jpeg_kib_total": 0,
                  **{key: 0 for key in DIAG_KEYS}, BOUNDARY_COUNTER: 5}
        after = dict(before, fastcam_uptime_seconds=2, fastcam_frames_total=1000)
        after[BOUNDARY_COUNTER] = 7
        # Act
        delta = counter_delta(before, after)
        # Assert - dropped stale events cannot make a run look clean.
        self.assertEqual(delta[BOUNDARY_COUNTER], 2)
        self.assertEqual(fault_rate(delta, 1000), 2)
        self.assertIn("capture-integrity", integrity_flags({"capture_only": True,
                                                            "capture_counters": delta}))
        # Act / Assert - v23 evidence with a missing stale counter is unverified.
        delta.pop(BOUNDARY_COUNTER)
        self.assertIn("capture-integrity-unverified", integrity_flags({
            "capture_only": True, "capture_counters": delta,
            "metrics_after": {"fastcam_dma_boundary_config": 1},
        }))

if __name__=="__main__":
    unittest.main()
