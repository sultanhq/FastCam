#include <assert.h>
#include "../main/capture_duration.h"
int main(void){
    // Arrange - valid boundary values and malformed queries.
    unsigned s=0;
    // Act / Assert
    assert(fc_capture_duration("seconds=10",&s) && s==10);
    assert(fc_capture_duration("seconds=600",&s) && s==600);
    assert(!fc_capture_duration("seconds=9",&s));
    assert(!fc_capture_duration("seconds=601",&s));
    assert(!fc_capture_duration("seconds=6000",&s));
    assert(!fc_capture_duration("seconds=+10",&s));
    assert(!fc_capture_duration("seconds=10&seconds=20",&s));
    assert(!fc_capture_duration("seconds=",&s));
    assert(!fc_capture_duration("seconds= 10",&s));
    assert(!fc_capture_duration(NULL,&s));
    return 0;
}
