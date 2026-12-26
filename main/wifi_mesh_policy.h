#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#define FC_MESH_WEAK_RSSI (-70)
#define FC_MESH_MIN_CANDIDATE_RSSI (-75)
#define FC_MESH_MIN_GAIN_DB 10
#define FC_MESH_IDLE_SAMPLES 6
#define FC_MESH_MIN_CONNECTION_AGE 60
#define FC_MESH_AUTO_COOLDOWN 300
#define FC_MESH_MANUAL_COOLDOWN 60

typedef struct {
    uint8_t bssid[6];
    unsigned generation;
    unsigned samples;
} fc_mesh_idle_t;

// The scan is only useful if it observes a different, compatible AP with a
// meaningful signal advantage. RSSI is not a guarantee of throughput.
static inline bool fc_mesh_candidate(int current_rssi, int candidate_rssi, bool same_bssid,
                                     bool compatible, bool stable) {
    return stable && compatible && !same_bssid &&
        current_rssi <= FC_MESH_WEAK_RSSI &&
        candidate_rssi >= FC_MESH_MIN_CANDIDATE_RSSI &&
        candidate_rssi-current_rssi >= FC_MESH_MIN_GAIN_DB;
}

// Invalid observations break the run. Streaming can provide passive samples.
// Changing BSSID or associating recently requires a fresh observed run.
static inline bool fc_mesh_observe(fc_mesh_idle_t *s, bool eligible, unsigned age,
                                   const uint8_t bssid[6], int rssi) {
    if(!eligible || age<FC_MESH_MIN_CONNECTION_AGE || rssi>FC_MESH_WEAK_RSSI) {
        s->samples=0;
        return false;
    }
    if(!s->samples || memcmp(s->bssid,bssid,6)) {
        memcpy(s->bssid,bssid,6);
        s->samples=1;
    } else if(s->samples<FC_MESH_IDLE_SAMPLES) ++s->samples;
    return s->samples>=FC_MESH_IDLE_SAMPLES;
}

// Only the telemetry task updates this history. Readiness never grants ownership.
static inline bool fc_mesh_due(fc_mesh_idle_t *s, unsigned generation, unsigned age,
                               const uint8_t bssid[6], int rssi, bool online,
                               bool busy, bool streaming, bool trial) {
    if(s->generation!=generation) {
        s->generation=generation;
        s->samples=0;
    }
    bool eligible=online && !trial && (!busy || streaming);
    return fc_mesh_observe(s,eligible,age,bssid,rssi) && !busy && !streaming;
}

static inline bool fc_mesh_still_valid(const fc_mesh_idle_t *request, unsigned generation,
                                      const uint8_t bssid[6], int rssi, bool online, bool trial) {
    return online && !trial && request->generation==generation &&
        !memcmp(request->bssid,bssid,6) && rssi<=FC_MESH_WEAK_RSSI;
}

static inline bool fc_mesh_cooldown(unsigned now, unsigned previous, unsigned seconds) {
    // Zero is the sentinel for no previous attempt. An attempt recorded
    // in the first boot second uses 1; avoid underflow before that second.
    return !previous || (now>=previous && now-previous>=seconds);
}
