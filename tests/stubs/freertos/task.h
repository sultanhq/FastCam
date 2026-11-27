#pragma once
#include <unistd.h>
static inline void vTaskDelay(int ms){usleep(ms*1000);}
static inline int xTaskCreate(void(*f)(void*),const char*n,int s,void*a,int p,void*h){(void)n;(void)s;(void)p;(void)h;f(a);return 1;}
