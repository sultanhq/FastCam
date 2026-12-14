#pragma once
#include <stdint.h>
#include <stdbool.h>

// One owner (video task). No allocation, clocks or driver calls in policy.
// Quality is a compression setting: larger values mean lower fidelity.
typedef struct {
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

// Observe completed framed JPEGs only. Return a proposal; caller commits
// only on a successful sensor write. A full second of settling after a
// change excludes most queued frames from the next feedback window.
static inline unsigned fc_adaptive_observe(fc_adaptive_t *s, uint64_t now,
        unsigned bytes, unsigned write_us) {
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
        return next<s->limit?next:s->limit;
    }
    if(!recovery){s->good_windows=0;return s->current;}
    if(s->current==s->preferred){s->good_windows=0;return s->current;}
    if(++s->good_windows>=10){s->good_windows=0;return s->current-1;}
    return s->current;
}

static inline void fc_adaptive_applied(fc_adaptive_t *s, unsigned quality,
        uint64_t now) {
    s->current=quality;
    s->good_windows=0;s->bytes=0;s->count=0;s->late=0;
    s->start_us=now+1000000;
}
