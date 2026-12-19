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


static unsigned link_window(fc_adaptive_t *s,unsigned fps,unsigned bytes,unsigned write_us,unsigned overhead_us){
    uint64_t start=s->start_us;
    unsigned proposal=s->current;
    for(unsigned i=1;i<=fps;i++)
        proposal=fc_adaptive_link_observe(s,start+(uint64_t)i*1000000ULL/fps,bytes,write_us,overhead_us,false);
    return proposal;
}
static void test_link_policy(void){
    // Arrange - observed daylight link: five 80 KiB frames/s on a 15 FPS target.
    fc_adaptive_t s;
    fc_adaptive_link_init(&s,10,25,15,100,0);
    // Act / Assert - first pressure window is not enough; target is below mean.
    assert(link_window(&s,5,80*1024,180000,10000)==10);
    assert(s.link_valid&&s.measured_mfps==5000&&s.link_bps==3276800);
    assert(s.budget_bytes<35*1024&&s.goal_mfps==15000);
    assert(link_window(&s,5,80*1024,180000,10000)==14);
    assert(s.current==10&&s.reason==FC_ADAPT_SIZE_LATENCY);
    // Act - actual change is committed only on success, plus settling.
    fc_adaptive_applied(&s,14,s.start_us);
    assert(s.current==14&&s.pressure_windows==0);
    assert(fc_adaptive_link_observe(&s,s.start_us-1,80*1024,180000,10000,false)==14);
    assert(s.count==0);
    // Arrange - same delivered FPS but quality-biased priority tolerates it.
    fc_adaptive_link_init(&s,10,25,15,25,0);
    assert(s.goal_mfps==9375);
    for(unsigned i=0;i<3;i++)assert(link_window(&s,10,50*1024,75000,10000)==10);
    // Arrange / Assert - FPS-priority at same link reduces compression step.
    fc_adaptive_link_init(&s,10,25,15,100,0);
    assert(link_window(&s,10,50*1024,75000,10000)==10);
    assert(link_window(&s,10,50*1024,75000,10000)==14);
    // Arrange - pacing and camera starvation must not be classified as congestion.
    fc_adaptive_link_init(&s,10,25,30,100,0);
    for(unsigned i=0;i<4;i++)assert(link_window(&s,30,35*1024,5000,5000)==10);
    for(unsigned i=0;i<4;i++)assert(link_window(&s,5,35*1024,5000,180000)==10);
    // Arrange - Q24 limit at Q25; no indefinite quality degradation.
    fc_adaptive_link_init(&s,24,25,15,100,0);
    assert(link_window(&s,5,80*1024,180000,10000)==24);
    assert(link_window(&s,5,80*1024,180000,10000)==25);
    fc_adaptive_applied(&s,25,s.start_us);
    for(unsigned i=0;i<4;i++)assert(link_window(&s,5,80*1024,180000,10000)==25);
    assert(s.limit_reached);
    // Act / Assert - stable healthy windows recover gradually, no overshoot.
    for(unsigned i=0;i<9;i++)assert(link_window(&s,15,35*1024,10000,10000)==25);
    assert(link_window(&s,15,35*1024,10000,10000)==24);
    assert(s.reason==FC_ADAPT_RECOVERY);
    fc_adaptive_applied(&s,24,s.start_us);
    for(unsigned i=0;i<12;i++)assert(link_window(&s,15,35*1024,10000,10000)==24);
    // Arrange / Assert - fixed quality and manually requested worse Q respected.
    fc_adaptive_link_init(&s,10,35,15,0,0);
    assert(s.goal_mfps==0&&s.limit==10);
    assert(link_window(&s,5,80*1024,180000,10000)==10);
    fc_adaptive_link_init(&s,40,25,15,100,0);
    assert(s.limit==40);
    assert(link_window(&s,5,80*1024,180000,10000)==40);
    assert(link_window(&s,5,80*1024,180000,10000)==40&&s.limit_reached);
}

static unsigned fault_window(fc_adaptive_t *s,bool fault){
    uint64_t start=s->start_us;
    unsigned proposal=s->current;
    for(unsigned i=1;i<=15;i++)
        proposal=fc_adaptive_link_observe(s,start+(uint64_t)i*1000000ULL/15,
            50*1024,10000,10000,fault && i==2);
    return proposal;
}
static void test_integrity_feedback(void){
    // Arrange - healthy network and target FPS, but one observed camera fault.
    fc_adaptive_t s;
    fc_adaptive_link_init(&s,10,25,15,100,0);
    // Act
    unsigned proposal=fault_window(&s,true);
    // Assert - integrity independently triggers faster compression, not committed yet.
    assert(proposal==13 && s.current==10 && s.reason==FC_ADAPT_INTEGRITY);
    fc_adaptive_applied(&s,proposal,s.start_us);
    // Arrange - nine healthy windows then another fault; recovery is reset.
    for(unsigned i=0;i<9;i++)assert(fault_window(&s,false)==13);
    assert(fault_window(&s,true)==16 && s.good_windows==0);
    fc_adaptive_applied(&s,16,s.start_us);
    // Act / Assert - ten clean windows recover only one step.
    for(unsigned i=0;i<9;i++)assert(fault_window(&s,false)==16);
    assert(fault_window(&s,false)==15 && s.reason==FC_ADAPT_RECOVERY);
    // Arrange / Act / Assert - ceiling and fixed quality are never overridden.
    fc_adaptive_link_init(&s,24,25,15,100,0);
    assert(fault_window(&s,true)==25);
    fc_adaptive_applied(&s,25,s.start_us);
    assert(fault_window(&s,true)==25 && s.limit_reached);
    fc_adaptive_link_init(&s,10,25,15,0,0);
    assert(fault_window(&s,true)==10 && s.count==0);
    fc_adaptive_link_init(&s,30,25,15,50,0);
    assert(fault_window(&s,true)==30 && s.limit_reached);
    // Arrange - no evidence of write rate, but driver fault remains actionable.
    fc_adaptive_link_init(&s,10,25,15,100,0);
    // Act / Assert
    assert(fc_adaptive_link_observe(&s,1000000,50000,0,0,true)==13 && !s.link_valid);
}
static unsigned peak_window(fc_adaptive_t *s){
    uint64_t start=s->start_us;
    unsigned proposal=s->current;
    for(unsigned i=1;i<=13;i++){
        unsigned bytes=i==1?120000:22500;
        proposal=fc_adaptive_link_observe(s,start+(uint64_t)i*1000000ULL/13,
            bytes,55000,0,false);
    }
    return proposal;
}
static void test_peak_pressure(void){
    // Arrange - sustained below-goal FPS, pressured writes, one large frame
    // per window; same mean as the ordinary-pressure control below.
    fc_adaptive_t s;
    fc_adaptive_link_init(&s,10,25,15,100,0);
    // Act / Assert - isolated peak window is tolerated; repeating it adapts.
    assert(peak_window(&s)==10);
    assert(s.window_peak_bytes==120000 && s.peak_bytes==0);
    assert(peak_window(&s)==14 && s.reason==FC_ADAPT_SIZE_LATENCY);
    // Arrange / Act / Assert - same mean and rate, without the oversized
    // peak, should take the ordinary two-point step instead.
    fc_adaptive_link_init(&s,10,25,15,100,0);
    assert(link_window(&s,13,30000,55000,0)==10);
    assert(link_window(&s,13,30000,55000,0)==12);
    // Arrange - recovery cannot rely on a small mean when the peak is too big.
    fc_adaptive_link_init(&s,10,25,15,100,0);
    fc_adaptive_seed(&s,18);
    for(unsigned w=0;w<12;w++){
        uint64_t start=s.start_us;
        unsigned proposal=0;
        for(unsigned i=1;i<=15;i++)
            proposal=fc_adaptive_link_observe(&s,start+(uint64_t)i*1000000ULL/15,
                i==1?240000:30000,15000,1000,false);
        // Assert - no one-point recovery on a recurring oversized peak.
        assert(proposal==18 && s.good_windows==0);
    }
    // Arrange / Act / Assert - no false camera error from geometry changes.
    uint32_t before[9]={UINT32_MAX,2,3,4,5,6,7,8,9},after[9]={UINT32_MAX,2,3,4,5,6,8,9,10};
    assert(!fc_adaptive_driver_fault(before,after));
    after[0]=0;
    assert(fc_adaptive_driver_fault(before,after));
}

static void test_adaptive_preflight(void){
    // Arrange - FPS-priority UXGA starts at Q18 and clamps to user ceiling.
    assert(fc_adaptive_link_seed(true,4,15,10,25,100)==18);
    assert(fc_adaptive_link_seed(true,4,15,10,17,100)==17);
    assert(fc_adaptive_link_seed(true,4,15,10,25,75)==16);
    assert(fc_adaptive_link_seed(true,4,15,22,25,100)==22);
    assert(fc_adaptive_link_seed(true,4,15,30,25,100)==30);
    assert(fc_adaptive_link_seed(true,4,15,10,25,0)==10);
    assert(fc_adaptive_link_seed(true,4,15,10,25,50)==10);
    assert(fc_adaptive_link_seed(false,4,15,10,25,100)==10);
    assert(fc_adaptive_link_seed(true,2,15,10,25,100)==10);
    fc_adaptive_t s;
    fc_adaptive_link_init(&s,10,25,15,100,0);
    fc_adaptive_seed(&s,18);
    fc_adaptive_startup_begin(&s,0);
    // Act - first oversized frame, before any transport write.
    assert(s.startup_budget==66666);
    assert(fc_adaptive_startup_preflight(&s,10000,80000)==18);
    unsigned proposal=fc_adaptive_startup_preflight(&s,20000,240000);
    // Assert - no change until setter success, no queued-frame repeat.
    assert(proposal==22 && s.reason==FC_ADAPT_STARTUP && s.current==18 && s.startup_changes==0);
    fc_adaptive_applied(&s,proposal,20000);
    assert(fc_adaptive_startup_preflight(&s,500000,240000)==22);
    assert(fc_adaptive_startup_preflight(&s,1100000,240000)==25);
    fc_adaptive_applied(&s,25,1100000);
    assert(s.startup_changes==2 && fc_adaptive_startup_preflight(&s,2300000,240000)==25);
    // Arrange / Act / Assert - fixed and quality-biased modes never preflight.
    for(unsigned p=0;p<75;p+=25){
        fc_adaptive_link_init(&s,10,25,30,p,0);
        fc_adaptive_startup_begin(&s,0);
        assert(!s.startup_budget && fc_adaptive_startup_preflight(&s,10000,240000)==10);
    }
    // Arrange - ceiling higher than two startup steps.
    fc_adaptive_link_init(&s,10,35,15,100,0);
    fc_adaptive_startup_begin(&s,0);
    // Act - apply two severe proposals; a third is suppressed below the ceiling.
    for(unsigned i=0;i<2;i++){
        uint64_t now=10000+i*1100000ULL;
        unsigned next=fc_adaptive_startup_preflight(&s,now,240000);
        assert(next==14+4*i);
        fc_adaptive_applied(&s,next,now);
    }
    // Assert
    assert(s.current==18 && s.startup_changes==2);
    assert(fc_adaptive_startup_preflight(&s,2300000,240000)==18);
    // Arrange - all-resolution budget and deadline.
    fc_adaptive_link_init(&s,10,35,30,100,0);
    fc_adaptive_startup_begin(&s,0);
    // Act / Assert - moderate excess and deadline.
    assert(s.startup_budget==33333);
    assert(fc_adaptive_startup_preflight(&s,1000,60000)==12);
    assert(fc_adaptive_startup_preflight(&s,4000000,240000)==10);
    // Arrange - integrity-fault window is not healthy; clean window is.
    fc_adaptive_link_init(&s,10,25,15,100,0);
    fc_adaptive_startup_begin(&s,0);
    assert(fault_window(&s,true)==13 && !s.startup_healthy);
    fc_adaptive_applied(&s,13,s.start_us);
    assert(fault_window(&s,false)==13 && s.startup_healthy && s.startup_healthy_ms==3000);
    assert(fc_adaptive_startup_preflight(&s,3100000,240000)==13);
}
static void test_uxga_12_startup(void){
    // Arrange - dark UXGA/12 generated large initial JPEGs at Q8.
    // Act / Assert - FPS-priority 12 FPS seed is bounded, not global.
    assert(fc_adaptive_link_seed(true,4,12,8,25,100)==16);
    assert(fc_adaptive_link_seed(true,4,12,8,25,90)==16);
    assert(fc_adaptive_link_seed(true,4,12,8,25,89)==14);
    assert(fc_adaptive_link_seed(true,4,12,8,25,75)==14);
    assert(fc_adaptive_link_seed(true,4,12,8,25,74)==8);
    assert(fc_adaptive_link_seed(true,4,12,8,25,0)==8);
    assert(fc_adaptive_link_seed(false,4,12,8,25,100)==8);
    assert(fc_adaptive_link_seed(true,2,12,8,25,100)==8);
    assert(fc_adaptive_link_seed(true,4,10,8,25,100)==8);
    assert(fc_adaptive_link_seed(true,4,12,8,12,100)==12);
    assert(fc_adaptive_link_seed(true,4,12,18,25,100)==18);
    assert(fc_adaptive_link_seed(true,4,12,30,25,100)==30);

    // Arrange - initial seeded quality, retaining the user's Q8 recovery goal.
    fc_adaptive_t s;
    fc_adaptive_link_init(&s,8,25,12,100,0);
    fc_adaptive_seed(&s,fc_adaptive_link_seed(true,4,12,8,25,100));
    fc_adaptive_startup_begin(&s,0);
    // Act - oversized initial JPEG still triggers the bounded preflight.
    unsigned proposal=fc_adaptive_startup_preflight(&s,10000,180000);
    // Assert - budget, initial quality and user bounds remain independent.
    assert(s.startup_budget==83333 && s.preferred==8 && s.current==16);
    assert(proposal==20 && s.reason==FC_ADAPT_STARTUP && s.startup_changes==0);
    fc_adaptive_applied(&s,proposal,10000);
    assert(s.startup_changes==1 && s.current==20 && s.preferred==8);
}

int main(void){
    test_uxga_12_startup();
    test_adaptive_preflight();
    test_integrity_feedback();
    test_peak_pressure();
    test_link_policy();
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
