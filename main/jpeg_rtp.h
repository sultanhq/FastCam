#pragma once
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
typedef struct {
    const uint8_t *scan;
    size_t length;
    uint8_t tables[128], type, width8, height8;
} jpeg_rtp_t;
bool jpeg_parse(const uint8_t *p, size_t n, jpeg_rtp_t *out);
// Writes one RTP packet; returns packet length, updates offset and sequence.
size_t jpeg_packet(const jpeg_rtp_t *j, uint8_t *dst, size_t cap, size_t *offset,
                   uint16_t *seq, uint32_t timestamp, uint32_t ssrc);

// Writes only RTP/JPEG headers; payload remains in the original frame buffer.
// Returns header length, advances offset by payload size, and advances sequence.
size_t jpeg_header(const jpeg_rtp_t *j, uint8_t *dst, size_t header_cap,
                   size_t packet_cap, size_t *offset, uint16_t *seq,
                   uint32_t timestamp, uint32_t ssrc);
