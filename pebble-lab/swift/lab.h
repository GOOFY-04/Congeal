#pragma once
#ifdef __cplusplus
extern "C" {
#endif
int lab_start(int scripted);
int lab_input(int *state);
int lab_mesh(const void *bytes, int n);
int lab_draw(const float *pose);
int lab_end(void);
#ifdef __cplusplus
}
#endif
