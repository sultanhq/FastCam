#include <assert.h>
#include "../main/frame_pacing.h"

int main(void){
    // Arrange - 15 FPS requires a rounded-up 66,667 us interval.
    int64_t start=1000000;
    // Act
    int64_t deadline=fc_frame_deadline_us(start,15);
    // Assert
    assert(deadline==1066667);
    assert(fc_frame_deadline_us(start,30)==1033334);
    assert(fc_frame_deadline_us(start,60)==1016667);
    assert(fc_frame_deadline_us(start,1)==2000000);

    // Arrange / Act / Assert - only wait for the remaining frame budget.
    assert(fc_pacing_remaining_us(deadline,1060000)==6667);
    assert(fc_pacing_remaining_us(deadline,deadline)==0);
    assert(fc_pacing_remaining_us(deadline,1070000)==0);
    // Arrange / Act / Assert - late frames never receive catch-up delays.
    assert(fc_pacing_overshoot_us(deadline,1060000)==0);
    assert(fc_pacing_overshoot_us(deadline,deadline)==0);
    assert(fc_pacing_overshoot_us(deadline,1070000)==3333);
    return 0;
}
