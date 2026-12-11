#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stdatomic.h>
#include <stddef.h>

// Exclusive upper-bound bins in microseconds; final bin is unbounded.
static const uint32_t fc_latency_bounds[] = {
    1000, 2000, 5000, 10000, 20000, 33000, 50000, 67000,
    83000, 100000, 150000, 250000, 500000, 1000000
};
#define FC_LATENCY_BOUNDS (sizeof fc_latency_bounds / sizeof fc_latency_bounds[0])
#define FC_LATENCY_BINS (FC_LATENCY_BOUNDS + 1)
typedef struct {
    atomic_uint bins[FC_LATENCY_BINS];
    atomic_uint peak;
    atomic_uint samples;
} fc_latency_t;

// Single writer, concurrent atomic readers; reset only by the owning task.
static inline void fc_latency_reset(fc_latency_t *h) {
    for (size_t i=0;i<FC_LATENCY_BINS;i++) atomic_store(&h->bins[i],0);
    atomic_store(&h->peak,0);
    atomic_store(&h->samples,0);
}
static inline void fc_latency_record(fc_latency_t *h,uint32_t us) {
    size_t i=0;
    while(i<FC_LATENCY_BOUNDS && us>fc_latency_bounds[i]) i++;
    atomic_fetch_add(&h->bins[i],1);
    if(us>atomic_load(&h->peak)) atomic_store(&h->peak,us);
    atomic_fetch_add(&h->samples,1);
}
