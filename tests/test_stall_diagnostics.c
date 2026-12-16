#include <assert.h>
#include "../main/stall_diagnostics.h"

static void test_threshold_and_capture_only(void){
    // Arrange - threshold is exclusive; capture may be slow even if writing is fast.
    fc_stall_log_t log;
    fc_stall_reset(&log);
    fc_stall_event_t event={.capture_us=100000,.write_us=99999,.attempt=1};
    // Act
    fc_stall_offer(&log,&event);
    event.capture_us=100001;
    event.attempt=2;
    event.write_offset_us=UINT64_C(5000000000);
    fc_stall_offer(&log,&event);
    // Assert
    assert(log.total==1 && log.count==1);
    assert(log.events[0].attempt==2 && log.events[0].write_offset_us==UINT64_C(5000000000));
}

static void test_bounded_retention(void){
    // Arrange - more slow frames than storage, followed by a worse and a tied event.
    fc_stall_log_t log;
    fc_stall_reset(&log);
    // Act
    for(uint32_t i=0;i<FC_STALL_CAPACITY+3;i++){
        fc_stall_event_t event={.attempt=i,.write_us=110000+i};
        fc_stall_offer(&log,&event);
    }
    fc_stall_event_t worst={.attempt=100,.write_us=475145,.success=0};
    fc_stall_offer(&log,&worst);
    fc_stall_event_t tied={.attempt=101,.write_us=110004};
    fc_stall_offer(&log,&tied);
    // Assert - exact total, bounded size, no replacement by an equally slow event.
    assert(log.count==FC_STALL_CAPACITY && log.total==FC_STALL_CAPACITY+5);
    unsigned found=0;
    for(uint32_t i=0;i<log.count;i++){
        assert(log.events[i].write_us>=110004);
        assert(log.events[i].attempt!=101);
        if(log.events[i].attempt==100){assert(log.events[i].success==0);found++;}
    }
    assert(found==1);
}

static void test_reset(void){
    // Arrange
    fc_stall_log_t log;
    fc_stall_reset(&log);
    fc_stall_event_t event={.capture_us=150000,.write_us=200000};
    fc_stall_offer(&log,&event);
    // Act
    fc_stall_reset(&log);
    // Assert
    assert(log.count==0 && log.total==0 && log.events[0].write_us==0);
}

int main(void){
    test_threshold_and_capture_only();
    test_bounded_retention();
    test_reset();
    return 0;
}
