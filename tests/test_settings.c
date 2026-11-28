#include <assert.h>
#include "../main/settings.h"
int main(void){
    // Arrange - valid known reference profile.
    fc_settings_t old={.version=1,.resolution=4,.xclk=20,.fps=30,.quality=16,.auto_exposure=1,.auto_gain=1,.auto_wb=1};
    fc_settings_t out=old;
    char valid[]="xclk=24\nquality=22\nbrightness=-2";
    // Act / Assert - validated atomic batch.
    assert(fc_settings_parse(&old,valid,&out)&&out.xclk==24&&out.quality==22&&out.brightness==-2);
    char bad[]="quality=18\nxclk=25";out=old;
    assert(!fc_settings_parse(&old,bad,&out)&&!memcmp(&old,&out,sizeof old));
    char unknown[]="password=1";assert(!fc_settings_parse(&old,unknown,&out));
    char fractional[]="fps=2.5";assert(!fc_settings_parse(&old,fractional,&out));
    char fractional_clock[]="xclk=21";assert(!fc_settings_parse(&old,fractional_clock,&out));
    char invalid[]="quality=9999999999999999999999";assert(!fc_settings_parse(&old,invalid,&out));
    return 0;
}
