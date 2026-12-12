#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
// This demo owns one view, queue, pipeline and reusable vertex buffer.
int32_t host_pipeline(const char *source, const char *vertex, const char *fragment,
                      int32_t xyOffset, int32_t rgbaOffset, int32_t stride);
void *host_vertices(int32_t length);
void host_title(const char *utf8);
void host_tone(int32_t event);
void host_begin(void);
void host_draw(int32_t start, int32_t count, int32_t offset);
void host_commit(void);
#ifdef __cplusplus
int32_t pong_init(void);
void pong_tick(uint32_t keys, float *stats);
}
#endif
