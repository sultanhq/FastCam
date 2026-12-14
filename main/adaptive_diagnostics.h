#pragma once
#include <stdint.h>
#include <stdatomic.h>
#include "adaptive_quality.h"

// Exclusive histogram, in bytes. Fixed static storage; single writer.
// Occupancy is time at the last commanded quality, not frame read-back.
#define FC_JPEG_BINS 10
#define FC_QUALITY_LEVELS 64
static const unsigned fc_jpeg_bounds[FC_JPEG_BINS-1]={
    32*1024,48*1024,64*1024,80*1024,96*1024,128*1024,160*1024,192*1024,256*1024
};
typedef struct {
    atomic_uint bins[FC_JPEG_BINS], quality_ms[FC_QUALITY_LEVELS];
    atomic_uint size_changes, latency_changes, recovery_changes;
    atomic_uint transition_windows, transition_truncated, transition_ms;
    atomic_uint transition_eof, transition_vsync, transition_soi, transition_eoi;
    // Owned by video task; never accessed by metrics readers.
    uint64_t quality_since_ms, transition_since_us;
    uint32_t driver_before[4];
    bool transition_open;
} fc_adaptive_diag_t;
static inline void fc_adaptive_diag_reset(fc_adaptive_diag_t *d,uint64_t now){
    for(unsigned i=0;i<FC_JPEG_BINS;i++)atomic_store(&d->bins[i],0);
    for(unsigned i=0;i<FC_QUALITY_LEVELS;i++)atomic_store(&d->quality_ms[i],0);
    atomic_store(&d->size_changes,0);atomic_store(&d->latency_changes,0);
    atomic_store(&d->recovery_changes,0);atomic_store(&d->transition_windows,0);
    atomic_store(&d->transition_truncated,0);atomic_store(&d->transition_ms,0);
    atomic_store(&d->transition_eof,0);atomic_store(&d->transition_vsync,0);
    atomic_store(&d->transition_soi,0);atomic_store(&d->transition_eoi,0);
    d->quality_since_ms=now/1000;d->transition_open=false;
}
static inline void fc_adaptive_diag_frame(fc_adaptive_diag_t *d,unsigned len){
    unsigned i=0;
    while(i<FC_JPEG_BINS-1 && len>fc_jpeg_bounds[i])i++;
    atomic_fetch_add(&d->bins[i],1);
}
static inline void fc_adaptive_diag_occupancy(fc_adaptive_diag_t *d,unsigned quality,uint64_t now){
    uint64_t ms=now/1000;
    if(quality<FC_QUALITY_LEVELS && ms>=d->quality_since_ms)
        atomic_fetch_add(&d->quality_ms[quality],(unsigned)(ms-d->quality_since_ms));
    d->quality_since_ms=ms;
}
static inline void fc_adaptive_diag_changed(fc_adaptive_diag_t *d,fc_adaptive_reason_t reason){
    if(reason==FC_ADAPT_SIZE)atomic_fetch_add(&d->size_changes,1);
    else if(reason==FC_ADAPT_SIZE_LATENCY)atomic_fetch_add(&d->latency_changes,1);
    else if(reason==FC_ADAPT_RECOVERY)atomic_fetch_add(&d->recovery_changes,1);
}
// Snapshot the driver counters before a setter attempt. Only start a window
// after success; close before the next attempt or at teardown. Unsigned
// deltas handle the driver's boot-lifetime 32-bit counter wrap.
static inline void fc_adaptive_diag_begin(fc_adaptive_diag_t *d,const uint32_t *v,uint64_t now){
    d->driver_before[0]=v[0];d->driver_before[1]=v[1];
    d->driver_before[2]=v[3];d->driver_before[3]=v[4];
    d->transition_since_us=now;d->transition_open=true;
}
static inline void fc_adaptive_diag_end(fc_adaptive_diag_t *d,const uint32_t *v,uint64_t now){
    if(!d->transition_open)return;
    uint64_t elapsed=now-d->transition_since_us;
    atomic_fetch_add(&d->transition_windows,1);
    if(elapsed<1000000)atomic_fetch_add(&d->transition_truncated,1);
    atomic_fetch_add(&d->transition_ms,(unsigned)(elapsed/1000));
    atomic_fetch_add(&d->transition_eof,v[0]-d->driver_before[0]);
    atomic_fetch_add(&d->transition_vsync,v[1]-d->driver_before[1]);
    atomic_fetch_add(&d->transition_soi,v[3]-d->driver_before[2]);
    atomic_fetch_add(&d->transition_eoi,v[4]-d->driver_before[3]);
    d->transition_open=false;
}
