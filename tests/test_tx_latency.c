#include <assert.h>
#include "../main/tx_latency.h"
int main(void){
    // Arrange - a zeroed histogram and boundary-crossing observations.
    fc_latency_t h={0};
    // Act
    fc_latency_record(&h,0);
    fc_latency_record(&h,1000);
    fc_latency_record(&h,1001);
    fc_latency_record(&h,100000);
    fc_latency_record(&h,1000001);
    // Assert - exclusive bins and exact peak.
    assert(atomic_load(&h.bins[0])==2);
    assert(atomic_load(&h.bins[1])==1);
    assert(atomic_load(&h.bins[9])==1);
    assert(atomic_load(&h.bins[FC_LATENCY_BINS-1])==1);
    assert(atomic_load(&h.samples)==5);
    assert(atomic_load(&h.peak)==1000001);
    // Act - begin a fresh session.
    fc_latency_reset(&h);
    // Assert - no previous samples survive.
    assert(atomic_load(&h.samples)==0 && atomic_load(&h.peak)==0);
    for(size_t i=0;i<FC_LATENCY_BINS;i++)assert(atomic_load(&h.bins[i])==0);
    return 0;
}
