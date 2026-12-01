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
    // Arrange - retain existing persistent setting IDs and blob version.
    char cif[]="resolution=5\nfps=60";
    // Act
    assert(fc_settings_parse(&old,cif,&out));
    // Assert
    assert(out.version==1 && out.resolution==5 && out.fps==60);
    // Arrange / Act / Assert - QVGA and maximum valid FPS.
    char qvga[]="resolution=6\nfps=60";
    assert(fc_settings_parse(&old,qvga,&out)&&out.resolution==6&&out.fps==60);
    // Arrange / Act / Assert - reject out-of-range settings atomically.
    char bad_fps[]="resolution=5\nfps=61";out=old;
    assert(!fc_settings_parse(&old,bad_fps,&out)&&!memcmp(&old,&out,sizeof old));
    char bad_res[]="resolution=7";out=old;
    assert(!fc_settings_parse(&old,bad_res,&out)&&!memcmp(&old,&out,sizeof old));
    return 0;
}
