#include <assert.h>
#include "../main/pressure_diagnostics.h"
static void test_tcp_session(void){
    // Arrange - first stream and one successfully queued TCP snapshot.
    fc_tcp_session_t state={0};
    fc_tcp_start(&state);
    assert(fc_tcp_request(&state));
    // Act - publish a valid sample; a second request is still pending at exit.
    fc_tcp_complete(&state,(fc_tcp_counters_t){.xmit=12});
    assert(state.samples==1 && state.counters.xmit==12);
    assert(fc_tcp_request(&state));
    fc_tcp_finish(&state);
    // Assert - completed results stay stable, even if a callback is outstanding.
    assert(state.pending && state.samples==1);
    assert(!fc_tcp_request(&state));
    // Act - reset for a new stream while the previous request is outstanding.
    fc_tcp_start(&state);
    assert(!fc_tcp_request(&state));
    fc_tcp_complete(&state,(fc_tcp_counters_t){.xmit=999});
    // Assert - late old-session sample is ignored; pending releases.
    assert(!state.pending && state.samples==0 && state.counters.xmit==0 && state.skips==1);
    // Act - exercise failed enqueue and retry, independent of task snapshots.
    assert(fc_tcp_request(&state));
    fc_tcp_post_failed(&state);
    assert(!state.pending && state.skips==2);
    assert(fc_tcp_request(&state));
    fc_tcp_complete(&state,(fc_tcp_counters_t){.xmit=23,.memerr=1});
    // Assert - only a fresh sample is visible.
    assert(state.samples==1 && state.counters.xmit==23 && state.counters.memerr==1);
    // Act - callback arrives after exit but before another session starts.
    assert(fc_tcp_request(&state));
    fc_tcp_finish(&state);
    fc_tcp_complete(&state,(fc_tcp_counters_t){.xmit=456});
    // Assert - final metrics are frozen, even when the delayed callback runs.
    assert(!state.pending && state.samples==1 && state.counters.xmit==23);
}
int main(void){
    // Arrange - known frame write boundary and runtime interval.
    unsigned percent=999;
    // Act / Assert - boundary matches existing slow write metric.
    assert(fc_pressure_group(100000)==0);
    assert(fc_pressure_group(100001)==1);
    assert(fc_runtime_percent(100,750,1000,&percent) && percent==65);
    // Arrange / Act / Assert - reject reset, zero duration, and accounting lag.
    assert(!fc_runtime_percent(750,100,1000,&percent));
    assert(!fc_runtime_percent(100,100,0,&percent));
    assert(!fc_runtime_percent(100,1101,1000,&percent));
    assert(fc_runtime_percent(100,1100,1000,&percent) && percent==100);
    test_tcp_session();
    return 0;
}
