#pragma once
#include <stdbool.h>
#include <stdint.h>
// Slow is strictly over 100ms, matching existing transmission counters.
static inline unsigned fc_pressure_group(uint32_t write_us){return write_us>100000u?1u:0u;}
// Reject counter resets/wraps and intervals where accounting lag makes the
// delta greater than elapsed wall time; do not manufacture utilisation.
static inline bool fc_runtime_percent(uint64_t previous,uint64_t current,uint64_t elapsed,unsigned *out){
    if(!elapsed || current<previous || current-previous>elapsed || current-previous>UINT64_MAX/100u)return false;
    *out=(unsigned)((current-previous)*100u/elapsed);
    return true;
}

/* Session-local freshness for cumulative TCP protocol counters.
 * One outstanding callback may outlive a stream. Keep its pending flag
 * through reset, discard it on completion unless the request belongs to the
 * still-open session. Caller serializes every operation with a short lock. */
typedef struct {
    unsigned xmit,recv,drop,memerr,err;
} fc_tcp_counters_t;
typedef struct {
    unsigned generation,requested_generation,samples,skips;
    bool open,pending;
    fc_tcp_counters_t counters;
} fc_tcp_session_t;
static inline void fc_tcp_start(fc_tcp_session_t *s){
    ++s->generation;
    s->open=true;
    s->samples=0;
    s->skips=0;
    s->counters=(fc_tcp_counters_t){0};
}
static inline void fc_tcp_finish(fc_tcp_session_t *s){s->open=false;}
static inline bool fc_tcp_request(fc_tcp_session_t *s){
    if(!s->open)return false;
    if(s->pending){++s->skips;return false;}
    s->pending=true;
    s->requested_generation=s->generation;
    return true;
}
static inline void fc_tcp_post_failed(fc_tcp_session_t *s){
    if(s->pending && s->open && s->requested_generation==s->generation)++s->skips;
    s->pending=false;
}
static inline void fc_tcp_complete(fc_tcp_session_t *s,fc_tcp_counters_t counters){
    if(!s->pending)return;
    if(s->open && s->requested_generation==s->generation){
        s->counters=counters;
        ++s->samples;
    }
    s->pending=false;
}
