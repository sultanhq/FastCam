#include <assert.h>
#include "../main/ota_protocol.h"

int main(void) {
    // Arrange - a well-formed digest and two-slot capacity.
    char hex[65], encoded[65];
    memset(hex,'a',64); hex[64]=0;
    uint8_t digest[32];
    // Act - parse and re-encode digest; evaluate upload bounds.
    assert(fc_ota_parse_sha(hex,digest));
    fc_ota_hex(digest,encoded);
    // Assert - round trip and exact slot size boundary.
    assert(!strcmp(hex,encoded));
    assert(fc_ota_length_valid(FC_OTA_SLOT_BYTES,FC_OTA_SLOT_BYTES));
    assert(!fc_ota_length_valid(FC_OTA_SLOT_BYTES+1,FC_OTA_SLOT_BYTES));
    assert(!fc_ota_length_valid(287,FC_OTA_SLOT_BYTES));
    assert(!fc_ota_length_valid(1024,1024));

    // Arrange - malformed hex and short header.
    hex[3]='z';
    // Act / Assert - malformed values cannot be accepted.
    assert(!fc_ota_parse_sha(hex,digest));
    assert(!fc_ota_parse_sha("abc",digest));

    // Arrange - a marker split across every possible HTTP read boundary.
    const char *marker=FC_OTA_PROTOCOL;
    size_t n=strlen(marker);
    for(size_t i=0;i<n;i++) {
        fc_ota_marker_t state={0};
        // Act - process independently received chunks with preceding garbage.
        fc_ota_marker_feed(&state,(const uint8_t *)"garbageF",8);
        fc_ota_marker_feed(&state,(const uint8_t *)marker,i);
        fc_ota_marker_feed(&state,(const uint8_t *)marker+i,n-i);
        // Assert - valid marker detected.
        assert(state.found);
    }
    // Arrange - truncated marker.
    fc_ota_marker_t state={0};
    // Act - feed partial marker followed by noise.
    fc_ota_marker_feed(&state,(const uint8_t *)marker,n-1);
    fc_ota_marker_feed(&state,(const uint8_t *)"noise",5);
    // Assert - no false positive.
    assert(!state.found);
    return 0;
}
