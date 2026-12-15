#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <string.h>

// Extended capture-only endpoint accepts exactly seconds=10..600.
// No sign, whitespace, trailing parameters, overflow or ambiguous values.
static inline bool fc_capture_duration(const char *query,unsigned *seconds){
    if(!query || !seconds || strncmp(query,"seconds=",8))return false;
    const char *p=query+8;
    unsigned n=0,digits=0;
    while(*p){
        if(*p<'0'||*p>'9'||++digits>3)return false;
        n=n*10u+(unsigned)(*p++-'0');
    }
    if(!digits || n<10 || n>600)return false;
    *seconds=n;return true;
}
