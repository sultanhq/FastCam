#include <assert.h>
#include <stdio.h>
#include "../main/settings.h"
int main(void){
    // Arrange - valid known reference profile.
    fc_settings_t old={.version=1,.resolution=4,.xclk=20,.fps=30,.quality=16,.auto_exposure=1,.auto_gain=1,.auto_wb=1,.adaptive_priority=50,.adaptive_max_quality=25};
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
    // Arrange - exercise the entire newly supported JPEG quality range.
    const int qualities[]={0,2,4,6,8,10,40,63};
    for(size_t i=0;i<sizeof qualities/sizeof qualities[0];i++){
        char body[16];snprintf(body,sizeof body,"quality=%d",qualities[i]);
        // Act
        bool accepted=fc_settings_parse(&old,body,&out);
        // Assert
        assert(accepted&&out.quality==qualities[i]&&out.resolution==old.resolution&&out.version==old.version);
    }
    // Arrange - reject invalid quality even after a valid field.
    char too_low[]="resolution=1\nquality=-1";out=old;
    // Act / Assert
    assert(!fc_settings_parse(&old,too_low,&out)&&!memcmp(&old,&out,sizeof old));
    char too_high[]="quality=64";out=old;
    assert(!fc_settings_parse(&old,too_high,&out)&&!memcmp(&old,&out,sizeof old));
    // Arrange - a valid original v1 blob must retain its exact size; the
    // separate adaptive record preserves rollback compatibility.
    assert(FC_SETTINGS_V1_BYTES==68);
    fc_settings_t restored=old;
    restored.adaptive_priority=75;restored.adaptive_max_quality=35;
    // Act - restore just the legacy bytes.
    memcpy(&restored,&old,FC_SETTINGS_V1_BYTES);
    // Assert - preferences are unchanged, including after old firmware writes.
    assert(fc_settings_valid(&restored)&&restored.adaptive_priority==75&&restored.adaptive_max_quality==35);
    // Arrange / Act - preference record accepts full slider range.
    fc_adapt_prefs_t pref={100,35};
    assert(fc_adapt_prefs_apply(&restored,&pref));
    assert(restored.adaptive_priority==100&&restored.adaptive_max_quality==35);
    fc_adapt_prefs_t invalid_pref={101,40};
    assert(!fc_adapt_prefs_apply(&restored,&invalid_pref));
    assert(restored.adaptive_priority==100&&restored.adaptive_max_quality==35);
    char slider[]="adaptive_priority=0\nadaptive_max_quality=30";
    // Act / Assert - HTTP key=value settings are validated as one batch.
    assert(fc_settings_parse(&old,slider,&out)&&out.adaptive_priority==0&&out.adaptive_max_quality==30);
    char invalid_slider[]="quality=20\nadaptive_priority=101";out=old;
    assert(!fc_settings_parse(&old,invalid_slider,&out)&&!memcmp(&old,&out,sizeof old));
    char invalid_cap[]="adaptive_max_quality=64";out=old;
    assert(!fc_settings_parse(&old,invalid_cap,&out)&&!memcmp(&old,&out,sizeof old));
    char zero_cap[]="adaptive_max_quality=0";
    assert(!fc_settings_parse(&old,zero_cap,&out));
    return 0;
}
