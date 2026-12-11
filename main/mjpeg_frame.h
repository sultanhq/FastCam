#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>

static inline bool fc_jpeg_framed(const uint8_t *buf,size_t len){
    return buf && len>=4 && buf[0]==0xff && buf[1]==0xd8 && buf[len-2]==0xff && buf[len-1]==0xd9;
}
static inline int fc_mjpeg_header_prefix(char *buf,size_t cap,size_t len,bool prefix){
    return snprintf(buf,cap,"%s--fastcam\r\nContent-Type: image/jpeg\r\nContent-Length: %zu\r\n\r\n",prefix?"\r\n":"",len);
}

static inline int fc_mjpeg_header(char *buf,size_t cap,size_t len){
    return fc_mjpeg_header_prefix(buf,cap,len,false);
}

#define FC_DIRECT_HTTP_HEADER "HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=fastcam\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n"
typedef int (*fc_write_fn)(void *ctx,const char *buf,size_t len);
static inline bool fc_write_all(fc_write_fn fn,void *ctx,const char *buf,size_t len){
    while(len){
        int n=fn(ctx,buf,len);
        if(n<=0 || (size_t)n>len)return false;
        buf+=n;len-=(size_t)n;
    }
    return true;
}

// Limit each synchronous write request without allocating or copying.
static inline bool fc_write_segmented(fc_write_fn fn,void *ctx,const char *buf,size_t len,size_t cap){
    if(!cap)return fc_write_all(fn,ctx,buf,len);
    while(len){
        size_t n=len<cap?len:cap;
        if(!fc_write_all(fn,ctx,buf,n))return false;
        buf+=n;len-=n;
    }
    return true;
}

// Copy only one bounded segment at a time. Never retry the original payload
// after a write failure: some of its bytes may already be on the wire.
static inline bool fc_write_staged(fc_write_fn fn,void *ctx,const char *buf,size_t len,char *stage,size_t cap){
    if(!stage || !cap)return fc_write_all(fn,ctx,buf,len);
    while(len){
        size_t n=len<cap?len:cap;
        memcpy(stage,buf,n);
        if(!fc_write_all(fn,ctx,stage,n))return false;
        buf+=n;len-=n;
    }
    return true;
}
#define FC_STAGE_RESERVE 49152u
static inline bool fc_stage_can_allocate(size_t free_bytes,size_t largest,size_t cap){
    return cap && largest>=cap && free_bytes>=FC_STAGE_RESERVE && free_bytes-FC_STAGE_RESERVE>=cap;
}
