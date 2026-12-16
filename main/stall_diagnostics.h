#ifndef FC_STALL_DIAGNOSTICS_H
#define FC_STALL_DIAGNOSTICS_H
#include <stdint.h>
#include <stdbool.h>
#include <string.h>

#define FC_STALL_CAPACITY 12u
#define FC_STALL_THRESHOLD_US 100000u

// Owned by the video task; caller serializes access. Keep the largest
// capture/write delays, not every frame. No pointers or packet contents.
typedef struct {
    uint64_t write_offset_us;
    uint32_t attempt, jpeg_bytes, capture_us, write_us;
    uint32_t header_us, payload_us, trailer_us, return_us;
    uint32_t heap_before, heap_after, dma_after, quality, success;
} fc_stall_event_t;

typedef struct {
    uint32_t count, total;
    fc_stall_event_t events[FC_STALL_CAPACITY];
} fc_stall_log_t;

static inline uint32_t fc_stall_score(uint32_t capture_us,uint32_t write_us){
    return capture_us>write_us?capture_us:write_us;
}
static inline bool fc_stall_slow(uint32_t capture_us,uint32_t write_us){
    return fc_stall_score(capture_us,write_us)>FC_STALL_THRESHOLD_US;
}
static inline void fc_stall_reset(fc_stall_log_t *log){
    memset(log,0,sizeof *log);
}
static inline void fc_stall_offer(fc_stall_log_t *log,const fc_stall_event_t *event){
    uint32_t score=fc_stall_score(event->capture_us,event->write_us);
    if(score<=FC_STALL_THRESHOLD_US)return;
    if(log->total<UINT32_MAX)log->total++;
    if(log->count<FC_STALL_CAPACITY){
        log->events[log->count++]=*event;
        return;
    }
    uint32_t lowest=0;
    for(uint32_t i=1;i<log->count;i++){
        if(fc_stall_score(log->events[i].capture_us,log->events[i].write_us)<
           fc_stall_score(log->events[lowest].capture_us,log->events[lowest].write_us))lowest=i;
    }
    if(score>fc_stall_score(log->events[lowest].capture_us,log->events[lowest].write_us))
        log->events[lowest]=*event;
}
#endif
