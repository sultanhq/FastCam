#include <assert.h>
#include "../main/pressure_diagnostics.h"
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
    return 0;
}
