#pragma once
#include <stdint.h>
#include <stdbool.h>

// One owner (video task). No allocation, clocks or driver calls in policy.
// Quality is a compression setting: larger values mean lower fidelity.
typedef enum {
    FC_ADAPT_NONE=0, FC_ADAPT_SIZE, FC_ADAPT_SIZE_LATENCY, FC_ADAPT_RECOVERY,
    FC_ADAPT_INTEGRITY, FC_ADAPT_STARTUP
} fc_adaptive_reason_t;
typedef struct {
    fc_adaptive_reason_t reason;
    unsigned preferred, limit, current, target, upper, recovery, frame_us;
    unsigned count, late, good_windows;
    // Link-aware mode state. Never used by the legacy fixed-size controller.
    unsigned goal_mfps, priority, pressure_windows, link_bps, write_bps,
        budget_bytes, measured_mfps, peak_bytes, window_peak_bytes;
    bool link_valid, limit_reached, window_integrity_fault;
    uint64_t write_total_us, overhead_total_us;
    uint64_t bytes, start_us;
    uint64_t startup_begin_us;
    unsigned startup_budget, startup_changes, startup_healthy_ms;
    bool startup_healthy;
} fc_adaptive_t;

static inline void fc_adaptive_init(fc_adaptive_t *s, unsigned preferred,
        unsigned limit, unsigned target, unsigned upper, unsigned recovery,
        unsigned frame_us, uint64_t now) {
    *s=(fc_adaptive_t){.preferred=preferred,.limit=limit>preferred?limit:preferred,
        .current=preferred,.target=target,.upper=upper,.recovery=recovery,
        .frame_us=frame_us,.start_us=now};
}

// Startup seed applies only to the measured workload. Do not lower the
// requested compression setting or exceed the existing adaptive limit.
// Use camera initialization, not a live setter on queued JPEG frames.
static inline unsigned fc_adaptive_start_quality(bool enabled, bool mjpeg,
        unsigned resolution, unsigned fps, unsigned preferred, unsigned limit) {
    if(!enabled || !mjpeg || resolution!=4 || fps!=15 || preferred>=limit)
        return preferred;
    const unsigned seed=14;
    unsigned initial=preferred>seed?preferred:seed;
    return initial>limit?limit:initial;
}

// Initial sensor configuration has already been applied before the warmup
// and queue drain. Preserve preferred/limit and begin ordinary feedback
// immediately, unlike a live setter which requires a settling interval.
static inline void fc_adaptive_seed(fc_adaptive_t *s, unsigned initial) {
    s->current=initial<s->preferred?s->preferred:
        (initial>s->limit?s->limit:initial);
}

// Observe completed framed JPEGs only. Return a proposal; caller commits
// only on a successful sensor write. A full second of settling after a
// change excludes most queued frames from the next feedback window.
static inline unsigned fc_adaptive_observe(fc_adaptive_t *s, uint64_t now,
        unsigned bytes, unsigned write_us) {
    s->reason=FC_ADAPT_NONE;
    if(now<s->start_us)return s->current;
    s->bytes+=bytes;
    s->count++;
    if(write_us>=s->frame_us)s->late++;
    uint64_t elapsed=now-s->start_us;
    if(elapsed<1000000)return s->current;
    unsigned mean=(unsigned)(s->bytes/s->count);
    bool pressure=mean>s->upper ||
        (mean>s->target && s->late*4u>=s->count);
    bool recovery=mean<s->recovery && !s->late &&
        s->count>=4 && elapsed<=2000000;
    s->bytes=0;s->count=0;s->late=0;s->start_us=now;
    if(pressure){
        s->good_windows=0;
        unsigned next=s->current+2;
        if(next>s->limit)next=s->limit;
        if(next!=s->current)s->reason=mean>s->upper?FC_ADAPT_SIZE:FC_ADAPT_SIZE_LATENCY;
        return next;
    }
    if(!recovery){s->good_windows=0;return s->current;}
    if(s->current==s->preferred){s->good_windows=0;return s->current;}
    if(++s->good_windows>=10){s->good_windows=0;s->reason=FC_ADAPT_RECOVERY;return s->current-1;}
    return s->current;
}

static inline void fc_adaptive_applied(fc_adaptive_t *s, unsigned quality,
        uint64_t now) {
    if(s->reason==FC_ADAPT_STARTUP)s->startup_changes++;
    s->current=quality;
    s->good_windows=0;s->bytes=0;s->count=0;s->late=0;
    s->pressure_windows=0;s->write_total_us=0;s->overhead_total_us=0;
    s->peak_bytes=0;s->window_integrity_fault=false;
    s->start_us=now+1000000;
}

// Successful application payload accepted by the HTTP/TCP write path, not
// PHY bitrate or remote decode/ACK throughput. A paced stream with spare send
// capacity must not interpret its own FPS cap as a network limitation.
static inline unsigned fc_link_rate(uint64_t bytes,uint64_t us) {
    if(!us)return 0;
    uint64_t rate=bytes*8000000ULL/us;
    return rate>100000000ULL?100000000u:(unsigned)rate;
}
static inline unsigned fc_adaptive_goal(unsigned fps,unsigned priority) {
    // 0 is explicitly fixed quality. Nonzero settings target 50–100% of cap.
    return priority?fps*(500u+5u*priority):0;
}
static inline void fc_adaptive_link_init(fc_adaptive_t *s,unsigned preferred,
        unsigned limit,unsigned fps,unsigned priority,uint64_t now) {
    fc_adaptive_init(s,preferred,priority?limit:preferred,0,0,0,
        (1000000u+fps-1u)/fps,now);
    s->priority=priority;s->goal_mfps=fc_adaptive_goal(fps,priority);
}
// FPS-biased UXGA/12 and /15 start closer to a usable compression level.
// The 12 FPS seed is deliberately lower (more frame time) and experimental.
// Fixed quality, snapshots and the quality-biased slider are unchanged.
static inline unsigned fc_adaptive_link_seed(bool mjpeg,unsigned resolution,
        unsigned fps,unsigned preferred,unsigned limit,unsigned priority) {
    if(!mjpeg || resolution!=4 || (fps!=12 && fps!=15) || priority<75 || preferred>=limit)
        return preferred;
    unsigned seed=fps==15?(priority>=90?18u:16u):(priority>=90?16u:14u);
    unsigned initial=preferred>seed?preferred:seed;
    return initial>limit?limit:initial;
}
// Conservative *initial* 10 Mbps assumption with 20% headroom; not a
// bandwidth measurement. Once available, use the ordinary measured budget.
static inline void fc_adaptive_startup_begin(fc_adaptive_t *s,uint64_t now) {
    s->startup_begin_us=now;
    if(s->priority<75 || !s->goal_mfps || s->current>=s->limit)return;
    uint64_t budget=1000000000ULL/s->goal_mfps;
    if(budget<1024)budget=1024;
    if(budget>512u*1024u)budget=512u*1024u;
    s->startup_budget=(unsigned)budget;
}
// Inspect a complete JPEG before sending any part of it. At most two
// changes in four seconds, never during the usual one-second settling
// interval. The caller returns the framebuffer before applying a proposal.
static inline unsigned fc_adaptive_startup_preflight(fc_adaptive_t *s,
        uint64_t now,unsigned bytes) {
    s->reason=FC_ADAPT_NONE;
    if(!s->startup_budget || s->startup_healthy || s->startup_changes>=2 ||
            now<s->startup_begin_us || now-s->startup_begin_us>=4000000ULL ||
            now<s->start_us || s->current>=s->limit)return s->current;
    unsigned budget=s->link_valid?s->budget_bytes:s->startup_budget;
    if((uint64_t)bytes*2u<=(uint64_t)budget*3u)return s->current;
    unsigned step=bytes>2u*budget?4u:2u;
    unsigned next=s->current+step;
    s->reason=FC_ADAPT_STARTUP;
    return next>s->limit?s->limit:next;
}
// Six boot-lifetime driver fault counters, not buffer geometry. Any change
// (including wrap) means the window cannot be considered integrity-clean.
static inline bool fc_adaptive_driver_fault(const uint32_t *before,const uint32_t *after) {
    for(unsigned i=0;i<6;i++)if(before[i]!=after[i])return true;
    return false;
}
static inline unsigned fc_adaptive_link_observe(fc_adaptive_t *s,uint64_t now,
        unsigned bytes,unsigned write_us,unsigned overhead_us,bool integrity_fault) {
    s->reason=FC_ADAPT_NONE;
    if(!s->goal_mfps || now<s->start_us)return s->current;
    s->bytes+=bytes;s->count++;
    if(bytes>s->peak_bytes)s->peak_bytes=bytes;
    s->window_integrity_fault|=integrity_fault;
    s->write_total_us+=write_us;s->overhead_total_us+=overhead_us;
    uint64_t elapsed=now-s->start_us;
    if(elapsed<1000000ULL)return s->current;
    uint64_t sent=s->bytes,writes=s->write_total_us,overheads=s->overhead_total_us;
    unsigned count=s->count;
    unsigned peak=s->peak_bytes;
    bool camera_fault=s->window_integrity_fault;
    s->window_peak_bytes=peak;
    s->peak_bytes=0;s->window_integrity_fault=false;
    s->bytes=0;s->write_total_us=0;s->overhead_total_us=0;s->count=0;s->start_us=now;
    if(!writes || !sent){
        s->link_valid=false;s->good_windows=0;s->pressure_windows=0;
        s->limit_reached=camera_fault && s->current>=s->limit;
        if(camera_fault && s->current<s->limit){
            unsigned next=s->current+(s->priority>=75?3u:2u);
            s->reason=FC_ADAPT_INTEGRITY;
            return next>s->limit?s->limit:next;
        }
        return s->current;
    }
    s->link_bps=fc_link_rate(sent,elapsed);
    s->write_bps=fc_link_rate(sent,writes);
    s->measured_mfps=(unsigned)((uint64_t)count*1000000000ULL/elapsed);
    s->link_valid=true;
    unsigned mean=(unsigned)(sent/count);
    uint64_t goal_us=1000000000ULL/s->goal_mfps;
    uint64_t overhead=overheads/count;
    uint64_t usable=goal_us>overhead?goal_us-overhead:goal_us/4;
    // Server write-service rate is optimistic due to TCP buffering. Under
    // actual congestion also cap by measured completion goodput. Headroom
    // avoids continually filling all available transmit capacity.
    uint64_t budget=(uint64_t)s->write_bps*usable/8000000ULL;
    bool below_goal=(uint64_t)s->measured_mfps*100u<(uint64_t)s->goal_mfps*95u;
    bool send_limited=writes>=elapsed*40u/100u;
    bool pressure=below_goal && send_limited;
    if(pressure){
        uint64_t delivered=(uint64_t)s->link_bps*goal_us/8000000ULL;
        if(delivered<budget)budget=delivered;
    }
    budget=budget*(100u-s->priority/10u)/100u;
    if(budget<1024)budget=1024;
    if(budget>512u*1024u)budget=512u*1024u;
    s->budget_bytes=(unsigned)budget;
    // Camera errors are independent of Wi-Fi congestion. Respond on the
    // next settled observation window even on a strong link. Never bypass
    // the explicit compression ceiling or modify priority-zero streams.
    bool oversized=mean>s->budget_bytes || (uint64_t)peak*2u>(uint64_t)budget*3u;
    bool size_pressure=pressure && oversized;
    if(s->startup_budget && !s->startup_healthy && !camera_fault && !below_goal &&
            count>=4 && elapsed<=2000000ULL && peak<=budget){
        s->startup_healthy=true;
        uint64_t ms=(now-s->startup_begin_us)/1000u;
        s->startup_healthy_ms=ms>UINT32_MAX?UINT32_MAX:(unsigned)ms;
    }
    s->limit_reached=(camera_fault || size_pressure) && s->current>=s->limit;
    if(camera_fault){
        s->good_windows=0;s->pressure_windows=0;
        if(s->current>=s->limit)return s->current;
        unsigned next=s->current+(s->priority>=75?3u:2u);
        s->reason=FC_ADAPT_INTEGRITY;
        return next>s->limit?s->limit:next;
    }
    if(size_pressure){
        s->good_windows=0;
        // Require two consecutive pressured windows. Sustained severe mean
        // or peak excess gets a larger bounded step in FPS-priority mode.
        if(s->pressure_windows<2)s->pressure_windows++;
        if(s->pressure_windows<2 || s->current>=s->limit)return s->current;
        bool severe=(uint64_t)mean*2u>budget*3u || peak>budget*2u;
        unsigned step=s->priority>=75 && severe?4u:s->priority>=50?2u:1u;
        unsigned next=s->current+step;
        if(next>s->limit)next=s->limit;
        s->reason=FC_ADAPT_SIZE_LATENCY;
        return next;
    }
    s->pressure_windows=0;
    // Avoid mistaking camera starvation for spare link capacity.
    bool recovery=!below_goal && count>=4 && elapsed<=2000000ULL &&
        writes*100u<=elapsed*65u && (uint64_t)mean*125u<=budget*100u &&
        peak<=budget;
    if(!recovery || s->current==s->preferred){
        s->good_windows=0;
        return s->current;
    }
    if(++s->good_windows>=10){s->good_windows=0;s->reason=FC_ADAPT_RECOVERY;return s->current-1;}
    return s->current;
}
