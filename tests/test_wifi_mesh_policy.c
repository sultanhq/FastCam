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
    // Arrange / Act / Assert - a stream, recent association, improved RSSI,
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
    return 0;
}
