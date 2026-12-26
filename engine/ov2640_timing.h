#pragma once
#include <stdint.h>
#include <stdbool.h>
// Include after esp_camera.h. Never called in the RTSP frame loop.
enum { FC_TIMING_SKIPPED=0, FC_TIMING_APPLIED=1, FC_TIMING_RESTORED=2, FC_TIMING_UNSAFE=-1 };
static inline int fc_trim_frame_length(sensor_t *s, unsigned lines) {
    // Sensor bank FLL/FLH, documented extra frame lines. Do not change
    // clocks, VSYNC width, or high byte; skip unexpected register settings.
    if (!s || !lines || lines>32) return FC_TIMING_SKIPPED;
    int clk=s->get_reg(s,0x111,0xff), mode=s->get_reg(s,0x112,0x70);
    int hi=s->get_reg(s,0x147,0xff), lo=s->get_reg(s,0x146,0xff);
    if (clk!=0 || mode!=0x40 || hi!=0 || lo<=0 || lo>255)
        return FC_TIMING_SKIPPED;
    int target=lo>(int)lines?lo-(int)lines:0;
    if (s->set_reg(s,0x146,0xff,target)==0 &&
        s->get_reg(s,0x146,0xff)==target &&
        s->get_reg(s,0x147,0xff)==0)
        return FC_TIMING_APPLIED;
    // Even a failed write can change the device. Verify recovery.
    if (s->set_reg(s,0x146,0xff,lo)==0 &&
        s->get_reg(s,0x146,0xff)==lo &&
        s->get_reg(s,0x147,0xff)==0)
        return FC_TIMING_RESTORED;
    return FC_TIMING_UNSAFE;
}
// The UXGA JPEG path normally uses R_DVP_SP=12. Only adjust the
// documented manual divider, without changing the sensor PLL or mode.
static inline int fc_hd_dvp_divider(sensor_t *s, unsigned divider) {
    if (!s || divider<8 || divider>=12) return FC_TIMING_SKIPPED;
    int mode=s->get_reg(s,0x112,0x70), old=s->get_reg(s,0x0d3,0xff);
    if(mode!=0 || old!=12)return FC_TIMING_SKIPPED;
    if(s->set_reg(s,0x0d3,0xff,(int)divider)==0 &&
       s->get_reg(s,0x0d3,0xff)==(int)divider)return FC_TIMING_APPLIED;
    if(s->set_reg(s,0x0d3,0xff,old)==0 &&
       s->get_reg(s,0x0d3,0xff)==old)return FC_TIMING_RESTORED;
    return FC_TIMING_UNSAFE;
}
// Slower manual DVP clock, independent of the requested XCLK.
// Readback verifies register state, not the physical PCLK waveform.
static inline int fc_uxga_dvp_divider(sensor_t *s, unsigned divider) {
    if (!s || !s->get_reg || !s->set_reg || (divider!=14 && divider!=16)) return FC_TIMING_SKIPPED;
    int mode=s->get_reg(s,0x112,0x70), old=s->get_reg(s,0x0d3,0xff);
    if(mode!=0 || old!=12)return FC_TIMING_SKIPPED;
    if(s->set_reg(s,0x0d3,0xff,(int)divider)==0 &&
       s->get_reg(s,0x0d3,0xff)==(int)divider)return FC_TIMING_APPLIED;
    if(s->set_reg(s,0x0d3,0xff,old)==0 &&
       s->get_reg(s,0x0d3,0xff)==old)return FC_TIMING_RESTORED;
    return FC_TIMING_UNSAFE;
}
typedef struct {
    int64_t previous, total, min, max;
    unsigned intervals, invalid;
} fc_frame_timing_t;
static inline void fc_frame_timing_add(fc_frame_timing_t *t, int64_t timestamp) {
    if (timestamp<=0) { t->invalid++; t->previous=0; return; }
    if (t->previous>0) {
        int64_t delta=timestamp-t->previous;
        if (delta<=0) t->invalid++;
        else {
            if (!t->intervals || delta<t->min) t->min=delta;
            if (delta>t->max) t->max=delta;
            t->total+=delta; t->intervals++;
        }
    }
    t->previous=timestamp;
}
