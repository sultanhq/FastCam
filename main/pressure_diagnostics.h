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
