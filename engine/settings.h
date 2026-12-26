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
            wb_mode,ae_level,hmirror,vflip,auto_exposure,auto_gain,auto_wb,aec_value,agc_gain,
            adaptive_priority,adaptive_max_quality;
} fc_settings_t;
// Keep the exact v1 prefix/key for downgrade and OTA rollback compatibility.
#define FC_SETTINGS_V1_BYTES offsetof(fc_settings_t,adaptive_priority)
#ifdef __cplusplus
static_assert(FC_SETTINGS_V1_BYTES==17*sizeof(int32_t),"settings_v1 layout changed");
#else
_Static_assert(FC_SETTINGS_V1_BYTES==17*sizeof(int32_t),"settings_v1 layout changed");
#endif
typedef struct { int32_t priority,max_quality; } fc_adapt_prefs_t;
static inline bool fc_adapt_prefs_valid(const fc_adapt_prefs_t *p) {
    return p->priority>=0 && p->priority<=100 && p->max_quality>=1 && p->max_quality<=63;
}
static inline fc_adapt_prefs_t fc_adapt_prefs(const fc_settings_t *s) {
    fc_adapt_prefs_t prefs={s->adaptive_priority,s->adaptive_max_quality};
    return prefs;
}
static inline bool fc_adapt_prefs_apply(fc_settings_t *s,const fc_adapt_prefs_t *p) {
    if(!fc_adapt_prefs_valid(p))return false;
    s->adaptive_priority=p->priority;s->adaptive_max_quality=p->max_quality;
    return true;
}
#define FC_FIELDS(X) \
    X(resolution,0,6) X(xclk,20,24) X(fps,1,60) X(quality,0,63) \
    X(brightness,-2,2) X(contrast,-2,2) X(saturation,-2,2) X(wb_mode,0,4) \
    X(ae_level,-2,2) X(hmirror,0,1) X(vflip,0,1) \
    X(auto_exposure,0,1) X(auto_gain,0,1) X(auto_wb,0,1) X(aec_value,0,1200) X(agc_gain,0,30) \
    X(adaptive_priority,0,100) X(adaptive_max_quality,1,63)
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
