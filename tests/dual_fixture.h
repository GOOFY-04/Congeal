// Shared by the native Metal and Windows Vulkan probes.
#pragma once
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    const char *name;
    unsigned textures, lanes;
} Fixture;

static const Fixture fixtures[] = {{"nested",6,16}, {"two_arrays",8,32}, {"local_table",4,16}};
static const uint16_t indices[] = {99,99,1,2,3,99};
enum { WIDTH = 1920, HEIGHT = 1080, FRAME_BYTES = WIDTH * HEIGHT * 4 };

// RGBA16Float values are binary16 words for integers 0 through 8.
static void texture_pair(unsigned slot, uint16_t pair[8]) {
    const uint16_t h[] = {0,0x3c00,0x4000,0x4200,0x4400,0x4500,0x4600,0x4700,0x4800};
    const uint16_t data[8] = {h[slot],0,0,h[1], h[slot],h[1],h[slot+1],h[1]};
    memcpy(pair, data, sizeof data);
}

// Preserve an adjacent slice and mip and update one texel after shader writes.
static const float adjacent[16] = {11,12,13,14, 15,16,17,18, 19,20,21,22, 23,24,25,26};
static const float last_mip[4] = {31,32,33,34};
static const float update[4] = {41,42,43,44};

static void emit(const void *data, size_t bytes) {
    if (!data || fwrite(data, 1, bytes, stdout) != bytes) exit(22);
}
