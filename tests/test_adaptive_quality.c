#include <assert.h>
#include "../main/adaptive_quality.h"

static unsigned window(fc_adaptive_t *s, uint64_t start, unsigned bytes, unsigned write_us){
    unsigned proposal=s->current;
    for(unsigned i=1;i<=10;i++)proposal=fc_adaptive_observe(s,start+i*100000,bytes,write_us);
    return proposal;
}

static void test_startup_scope_and_bounds(void){
    // Arrange - the opt-in seed targets the measured UXGA/15 FPS workload.
    // Act / Assert - all non-stream, disabled, resolution and FPS paths
    // preserve the requested compression.
    assert(fc_adaptive_start_quality(true,true,4,15,10,25)==14);
    assert(fc_adaptive_start_quality(false,true,4,15,10,25)==10);
    assert(fc_adaptive_start_quality(true,false,4,15,10,25)==10);
    assert(fc_adaptive_start_quality(true,true,2,15,10,25)==10);
    assert(fc_adaptive_start_quality(true,true,4,12,10,25)==10);
    assert(fc_adaptive_start_quality(true,true,4,30,10,25)==10);
    assert(fc_adaptive_start_quality(true,true,4,15,10,12)==12);
    assert(fc_adaptive_start_quality(true,true,4,15,20,25)==20);
    assert(fc_adaptive_start_quality(true,true,4,15,30,25)==30);
    assert(fc_adaptive_start_quality(true,true,4,15,25,25)==25);
}

static void test_seed_preserves_recovery_target(void){
    // Arrange - initialise at Q14 after camera warmup but request Q10.
    fc_adaptive_t s;
    fc_adaptive_init(&s,10,25,70*1024,90*1024,55*1024,66667,0);
    // Act
    fc_adaptive_seed(&s,14);
    // Assert - unchanged requested quality, limit and feedback timing.
    assert(s.current==14 && s.preferred==10 && s.limit==25);
    assert(s.start_us==0 && s.count==0 && s.good_windows==0);
    // Act - healthy windows permit recovery, but do not commit a proposal.
    for(unsigned i=0;i<9;i++)assert(window(&s,i*1000000ULL,50*1024,20000)==14);
    assert(window(&s,9000000,50*1024,20000)==13);
    // Assert
    assert(s.reason==FC_ADAPT_RECOVERY && s.current==14 && s.preferred==10);
    fc_adaptive_applied(&s,13,10000000);
    assert(s.current==13 && s.preferred==10 && s.start_us==11000000);
    // Assert - even invalid seed input cannot exceed the configured bounds.
    fc_adaptive_seed(&s,1);assert(s.current==10);
    fc_adaptive_seed(&s,63);assert(s.current==25);
}

int main(void){
    test_startup_scope_and_bounds();
    test_seed_preserves_recovery_target();
    // Arrange - preferred Q10, bounds and 15 FPS budget.
    fc_adaptive_t s;
    fc_adaptive_init(&s,10,25,70*1024,90*1024,55*1024,66667,0);
    // Act - large JPEG window.
    unsigned next=window(&s,0,100*1024,10000);
    // Assert - proposal is not committed until successful sensor update.
    assert(next==12 && s.current==10 && s.reason==FC_ADAPT_SIZE);
    fc_adaptive_applied(&s,next,1000000);
    assert(s.current==12);
    // Arrange / Act - samples during settling do not change policy.
    assert(fc_adaptive_observe(&s,1500000,200*1024,100000)==12);
    assert(s.count==0);
    // Assert - pressure inside band with sustained late writes increases compression.
    assert(window(&s,2000000,75*1024,70000)==14 && s.reason==FC_ADAPT_SIZE_LATENCY);
    fc_adaptive_applied(&s,14,3000000);
    // Assert - isolated or sustained latency with small JPEGs does not increase quality.
    assert(window(&s,4000000,50*1024,100000)==14);
    assert(s.good_windows==0);
    // Arrange / Act - ten healthy windows before a single recovery step.
    for(unsigned i=0;i<9;i++)assert(window(&s,5000000+i*1000000ULL,50*1024,20000)==14);
    assert(window(&s,14000000,50*1024,20000)==13 && s.reason==FC_ADAPT_RECOVERY);
    fc_adaptive_applied(&s,13,15000000);
    // Assert - sparse or long windows cannot count towards recovery.
    assert(fc_adaptive_observe(&s,19000000,30*1024,1000)==13);
    assert(s.good_windows==0);
    // Arrange - limit clamps step and preferred never gets overridden.
    fc_adaptive_init(&s,24,25,70*1024,90*1024,55*1024,66667,0);
    assert(window(&s,0,100*1024,10000)==25);
    fc_adaptive_applied(&s,25,1000000);
    assert(window(&s,2000000,100*1024,10000)==25);
    fc_adaptive_init(&s,30,25,70*1024,90*1024,55*1024,66667,0);
    assert(window(&s,0,100*1024,10000)==30);
    for(unsigned i=1;i<=12;i++)assert(window(&s,i*1000000ULL,30*1024,1000)==30);
    return 0;
}
