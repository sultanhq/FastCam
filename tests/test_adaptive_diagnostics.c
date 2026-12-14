#include <assert.h>
#include "../main/adaptive_diagnostics.h"

int main(void){
    // Arrange - fresh session; samples exactly on a boundary and above it.
    fc_adaptive_diag_t d={0};
    fc_adaptive_diag_reset(&d,1000000);
    // Act
    fc_adaptive_diag_frame(&d,32768);
    fc_adaptive_diag_frame(&d,32769);
    fc_adaptive_diag_frame(&d,300000);
    fc_adaptive_diag_occupancy(&d,10,2500000);
    fc_adaptive_diag_occupancy(&d,12,3500000);
    fc_adaptive_diag_changed(&d,FC_ADAPT_SIZE);
    fc_adaptive_diag_changed(&d,FC_ADAPT_SIZE_LATENCY);
    fc_adaptive_diag_changed(&d,FC_ADAPT_RECOVERY);
    // Assert - exclusive bins, commanded time, reason counters.
    assert(atomic_load(&d.bins[0])==1 && atomic_load(&d.bins[1])==1);
    assert(atomic_load(&d.bins[9])==1);
    assert(atomic_load(&d.quality_ms[10])==1500 && atomic_load(&d.quality_ms[12])==1000);
    assert(atomic_load(&d.size_changes)==1 && atomic_load(&d.latency_changes)==1 && atomic_load(&d.recovery_changes)==1);
    // Arrange - wrap and a truncated transition.
    uint32_t before[9]={UINT32_MAX,20,0,30,40}, after[9]={1,21,0,33,44};
    // Act
    fc_adaptive_diag_begin(&d,before,4000000);
    fc_adaptive_diag_end(&d,after,4500000);
    fc_adaptive_diag_end(&d,after,5000000);
    // Assert - count once, exact deltas including wrap.
    assert(atomic_load(&d.transition_windows)==1 && atomic_load(&d.transition_truncated)==1);
    assert(atomic_load(&d.transition_ms)==500 && atomic_load(&d.transition_eof)==2);
    assert(atomic_load(&d.transition_vsync)==1 && atomic_load(&d.transition_soi)==3 && atomic_load(&d.transition_eoi)==4);
    fc_adaptive_diag_begin(&d,after,6000000);
    fc_adaptive_diag_end(&d,after,7200000);
    assert(atomic_load(&d.transition_windows)==2 && atomic_load(&d.transition_truncated)==1);
    assert(atomic_load(&d.transition_ms)==1700);
    // Assert - session reset clears all state.
    fc_adaptive_diag_reset(&d,8000000);
    assert(!d.transition_open && !atomic_load(&d.transition_windows) && !atomic_load(&d.bins[0]));
    assert(!atomic_load(&d.quality_ms[10]) && !atomic_load(&d.recovery_changes));
    return 0;
}
