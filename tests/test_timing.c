#include <assert.h>
#include <stdio.h>
#include <string.h>
typedef struct sensor sensor_t;
struct sensor {
    int (*get_reg)(sensor_t *,int,int);
    int (*set_reg)(sensor_t *,int,int,int);
};
#include "../main/ov2640_timing.h"
static int regs[512], writes, fail_first, fail_restore, read_mismatch;
static int read_reg(sensor_t *s,int reg,int mask){
    (void)s;
    if((reg==0x146 || reg==0x0d3) && writes==1 && read_mismatch)return (regs[reg]+1)&mask;
    return regs[reg]&mask;
}
static int write_reg(sensor_t *s,int reg,int mask,int value){
    (void)s;
    assert((reg==0x146 || reg==0x0d3) && mask==255);
    writes++;regs[reg]=value;
    return ((writes==1&&fail_first)||(writes==2&&fail_restore))?-1:0;
}
static void reset(int lines){
    memset(regs,0,sizeof regs);regs[0x112]=0x40;regs[0x146]=lines;
    writes=fail_first=fail_restore=read_mismatch=0;
}
int main(void){
    sensor_t s={read_reg,write_reg};
    // Arrange - stock clock, SVGA, 34 added lines.
    reset(34);
    // Act / Assert - remove only the requested documented extra lines.
    assert(fc_trim_frame_length(&s,16)==FC_TIMING_APPLIED);
    assert(regs[0x146]==18 && writes==1);
    // Arrange / Act / Assert - zero blanking, unexpected clock, mode, and
    // high-byte settings remain untouched; trim saturates at zero.
    reset(0);assert(fc_trim_frame_length(&s,16)==FC_TIMING_SKIPPED && !writes);
    reset(4);assert(fc_trim_frame_length(&s,16)==FC_TIMING_APPLIED && regs[0x146]==0);
    reset(34);regs[0x111]=1;assert(fc_trim_frame_length(&s,16)==FC_TIMING_SKIPPED && !writes);
    reset(34);regs[0x112]=0;assert(fc_trim_frame_length(&s,16)==FC_TIMING_SKIPPED && !writes);
    reset(34);regs[0x147]=1;assert(fc_trim_frame_length(&s,16)==FC_TIMING_SKIPPED && !writes);
    reset(34);assert(fc_trim_frame_length(&s,33)==FC_TIMING_SKIPPED && !writes);
    // Arrange - a failed write that still changed the register.
    reset(34);fail_first=1;
    // Act / Assert - verify rollback, including readback mismatch.
    assert(fc_trim_frame_length(&s,16)==FC_TIMING_RESTORED && regs[0x146]==34 && writes==2);
    reset(34);read_mismatch=1;assert(fc_trim_frame_length(&s,16)==FC_TIMING_RESTORED && regs[0x146]==34);
    reset(34);fail_first=fail_restore=1;assert(fc_trim_frame_length(&s,16)==FC_TIMING_UNSAFE);
    // Arrange - stock UXGA JPEG bus; no writes to sensor clock.
    reset(0);regs[0x112]=0;regs[0x0d3]=12;
    // Act / Assert - apply only the DSP output divider.
    assert(fc_hd_dvp_divider(&s,10)==FC_TIMING_APPLIED && regs[0x0d3]==10 && writes==1);
    reset(0);regs[0x0d3]=12;assert(fc_hd_dvp_divider(&s,8)==FC_TIMING_SKIPPED && !writes);
    reset(0);regs[0x112]=0;regs[0x0d3]=12;fail_first=1;
    assert(fc_hd_dvp_divider(&s,8)==FC_TIMING_RESTORED && regs[0x0d3]==12);
    reset(0);regs[0x112]=0;regs[0x0d3]=12;fail_first=fail_restore=1;
    assert(fc_hd_dvp_divider(&s,8)==FC_TIMING_UNSAFE);
    // Arrange - both slower experimental settings with stock UXGA registers.
    for(unsigned divider=14; divider<=16; divider+=2){
        reset(0);regs[0x112]=0;regs[0x0d3]=12;
        // Act / Assert - one write and correct readback.
        assert(fc_uxga_dvp_divider(&s,divider)==FC_TIMING_APPLIED);
        assert(writes==1 && regs[0x0d3]==(int)divider);
    }
    // Arrange / Act / Assert - unsupported settings never write.
    reset(0);regs[0x112]=0;regs[0x0d3]=12;
    assert(fc_uxga_dvp_divider(&s,0)==FC_TIMING_SKIPPED && !writes);
    assert(fc_uxga_dvp_divider(&s,15)==FC_TIMING_SKIPPED && !writes);
    assert(fc_uxga_dvp_divider(NULL,14)==FC_TIMING_SKIPPED);
    sensor_t missing={NULL,write_reg};
    assert(fc_uxga_dvp_divider(&missing,14)==FC_TIMING_SKIPPED && !writes);
    regs[0x112]=0x40;
    assert(fc_uxga_dvp_divider(&s,14)==FC_TIMING_SKIPPED && !writes);
    regs[0x112]=0;regs[0x0d3]=10;
    assert(fc_uxga_dvp_divider(&s,14)==FC_TIMING_SKIPPED && !writes);
    // Arrange - failed write or readback, including failed restoration.
    reset(0);regs[0x112]=0;regs[0x0d3]=12;fail_first=1;
    // Act / Assert - verify the original register is restored.
    assert(fc_uxga_dvp_divider(&s,14)==FC_TIMING_RESTORED && regs[0x0d3]==12 && writes==2);
    reset(0);regs[0x112]=0;regs[0x0d3]=12;read_mismatch=1;
    assert(fc_uxga_dvp_divider(&s,16)==FC_TIMING_RESTORED && regs[0x0d3]==12 && writes==2);
    reset(0);regs[0x112]=0;regs[0x0d3]=12;fail_first=fail_restore=1;
    assert(fc_uxga_dvp_divider(&s,14)==FC_TIMING_UNSAFE && writes==2);
    // Arrange - capture timestamps with a skipped frame and duplicate.
    fc_frame_timing_t t={0};
    // Act
    fc_frame_timing_add(&t,100000);fc_frame_timing_add(&t,140000);
    fc_frame_timing_add(&t,220000);fc_frame_timing_add(&t,220000);
    fc_frame_timing_add(&t,0);fc_frame_timing_add(&t,300000);
    // Assert - no invented intervals across invalid samples.
    assert(t.intervals==2 && t.invalid==2 && t.min==40000 && t.max==80000 && t.total==120000);
    puts("OV2640 timing tests passed");
}

