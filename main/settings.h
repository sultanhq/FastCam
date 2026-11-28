#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <errno.h>
#include <limits.h>

// All fields have fixed width for the versioned NVS blob.
typedef struct {
    int32_t version,resolution,xclk,fps,quality,brightness,contrast,saturation,
            wb_mode,ae_level,hmirror,vflip,auto_exposure,auto_gain,auto_wb,aec_value,agc_gain;
} fc_settings_t;
#define FC_FIELDS(X) \
    X(resolution,0,4) X(xclk,20,24) X(fps,1,30) X(quality,10,40) \
    X(brightness,-2,2) X(contrast,-2,2) X(saturation,-2,2) X(wb_mode,0,4) \
    X(ae_level,-2,2) X(hmirror,0,1) X(vflip,0,1) \
    X(auto_exposure,0,1) X(auto_gain,0,1) X(auto_wb,0,1) X(aec_value,0,1200) X(agc_gain,0,30)
static inline bool fc_settings_valid(const fc_settings_t *s) {
    if(s->version!=1 || (s->xclk!=20 && s->xclk!=24))return false;
#define CHECK(k,lo,hi) if(s->k<(lo)||s->k>(hi))return false;
    FC_FIELDS(CHECK)
#undef CHECK
    return true;
}
// Apply a bounded batch transaction to a copy. No partial changes on errors.
static inline bool fc_settings_parse(const fc_settings_t *old,char *body,fc_settings_t *out) {
    fc_settings_t next=*old;
    if(!body || !*body)return false;
    char *p=body;
    while(*p){
        char *end=strchr(p,'\n');if(end)*end=0;
        char *eq=strchr(p,'=');if(!eq||eq==p)return false;
        *eq++=0;
        if(!*eq || (*eq!='-' && (*eq<'0'||*eq>'9')))return false;
        char *tail;errno=0;long v=strtol(eq,&tail,10);
        if(errno||*tail||v<INT32_MIN||v>INT32_MAX)return false;
        bool found=false;
#define SET(k,lo,hi) if(!strcmp(p,#k)){if(v<(lo)||v>(hi))return false;next.k=(int32_t)v;found=true;}
        FC_FIELDS(SET)
#undef SET
        if(!found)return false;
        if(!end)break;
        p=end+1;
    }
    if(!fc_settings_valid(&next))return false;
    *out=next;return true;
}
