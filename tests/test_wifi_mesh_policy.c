#include <assert.h>
#include "../main/wifi_mesh_policy.h"
int main(void) {
    // Arrange - current weak node and a better same-SSID compatible candidate.
    const int current=-79, stronger=-65;
    // Act / Assert - only substantial improvement, stable association and compatible AP qualify.
    assert(fc_mesh_candidate(current,stronger,false,true,true));
    assert(!fc_mesh_candidate(current,-75,false,true,true));
    assert(!fc_mesh_candidate(-85,-76,false,true,true));
    assert(!fc_mesh_candidate(current,stronger,true,true,true));
    assert(!fc_mesh_candidate(current,stronger,false,false,true));
    assert(!fc_mesh_candidate(current,stronger,false,true,false));
    assert(!fc_mesh_candidate(-65,-50,false,true,true));
    assert(fc_mesh_candidate(-85,-75,false,true,true)); // exact inclusive thresholds
    // Arrange - unchanged weak AP, sufficient age.
    const uint8_t a[6]={1,2,3,4,5,6},b[6]={1,2,3,4,5,7};
    fc_mesh_idle_t idle={0};
    // Act / Assert - fewer than six observations never trigger.
    for(unsigned i=0;i<5;i++)assert(!fc_mesh_observe(&idle,true,60,a,-79));
    assert(fc_mesh_observe(&idle,true,60,a,-79));
    // Arrange / Act / Assert - an invalid observation, recent association, improved RSSI,
    // or BSSID change all require a fresh weak-idle run.
    assert(!fc_mesh_observe(&idle,false,90,a,-79));assert(idle.samples==0);
    assert(!fc_mesh_observe(&idle,true,59,a,-79));assert(idle.samples==0);
    assert(!fc_mesh_observe(&idle,true,90,a,-69));assert(idle.samples==0);
    assert(!fc_mesh_observe(&idle,true,90,a,-79));assert(idle.samples==1);
    assert(!fc_mesh_observe(&idle,true,90,b,-79));assert(idle.samples==1);
    // Arrange / Act / Assert - first attempt allowed, exact cooldown boundary.
    assert(fc_mesh_cooldown(1,0,300));
    assert(!fc_mesh_cooldown(0,1,300));
    assert(!fc_mesh_cooldown(399,100,300));
    assert(fc_mesh_cooldown(400,100,300));
    // Arrange - Frigate holds the camera while the same AP stays weak.
    fc_mesh_idle_t run={0};
    bool attempted=false;
    // Act - observe beyond the threshold, then sample again after release.
    for(unsigned i=0;i<100;i++)
        attempted |= fc_mesh_due(&run,7,60+i*10,a,-70,true,true,true,false);
    bool due=fc_mesh_due(&run,7,1060,a,-70,true,false,false,false);
    // Assert - passive observations saturate, only the idle sample can trigger.
    assert(!attempted && due && run.samples==FC_MESH_IDLE_SAMPLES);

    // Arrange - replay a qualified run across changes in link or ownership.
    fc_mesh_idle_t cases[6]={run,run,run,run,run,run};
    // Act - reassociate, switch AP, recover, lose IP, capture or trial.
    bool triggered=fc_mesh_due(&cases[0],8,120,a,-75,true,false,false,false);
    triggered |= fc_mesh_due(&cases[1],7,120,b,-75,true,false,false,false);
    triggered |= fc_mesh_due(&cases[2],7,120,a,-69,true,false,false,false);
    triggered |= fc_mesh_due(&cases[3],7,120,a,-75,false,false,false,false);
    triggered |= fc_mesh_due(&cases[4],7,120,a,-75,true,true,false,false);
    triggered |= fc_mesh_due(&cases[5],7,120,a,-75,true,true,true,true);
    // Assert - reject stale history even on the same BSSID.
    assert(!triggered && cases[0].samples==1 && cases[1].samples==1);
    for(unsigned i=2;i<6;i++)assert(!cases[i].samples);

    // Arrange - the worker received a request for association 7.
    const fc_mesh_idle_t request=run;
    // Act - vary the current state before a scan or disconnect.
    bool valid=fc_mesh_still_valid(&request,7,a,-70,true,false);
    bool stale=fc_mesh_still_valid(&request,8,a,-70,true,false) ||
        fc_mesh_still_valid(&request,7,b,-70,true,false) ||
        fc_mesh_still_valid(&request,7,a,-69,true,false) ||
        fc_mesh_still_valid(&request,7,a,-70,false,false) ||
        fc_mesh_still_valid(&request,7,a,-70,true,true);
    // Assert - only a still-weak, connected, unchanged station qualifies.
    assert(valid && !stale);
    return 0;
}
