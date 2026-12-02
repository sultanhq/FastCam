#pragma once
#include <stdint.h>

// Round the interval up so integer arithmetic never raises the requested cap.
static inline int64_t fc_frame_deadline_us(int64_t start,unsigned fps){
    return start+(1000000LL+fps-1)/fps; // settings validation guarantees fps >= 1
}
static inline uint32_t fc_pacing_remaining_us(int64_t deadline,int64_t now){
    return deadline>now?(uint32_t)(deadline-now):0;
}
static inline uint32_t fc_pacing_overshoot_us(int64_t deadline,int64_t now){
    return now>deadline?(uint32_t)(now-deadline):0;
}
