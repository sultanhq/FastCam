#pragma once
#include <stdint.h>
#include <stdbool.h>

// One owner (video task). No allocation, clocks or driver calls in policy.
// Quality is a compression setting: larger values mean lower fidelity.
typedef enum {
    FC_ADAPT_NONE=0, FC_ADAPT_SIZE, FC_ADAPT_SIZE_LATENCY, FC_ADAPT_RECOVERY
} fc_adaptive_reason_t;
typedef struct {
    fc_adaptive_reason_t reason;
    unsigned preferred, limit, current, target, upper, recovery, frame_us;
    unsigned count, late, good_windows;
    uint64_t bytes, start_us;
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
    s->current=quality;
    s->good_windows=0;s->bytes=0;s->count=0;s->late=0;
    s->start_us=now+1000000;
}
