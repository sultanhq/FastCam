#pragma once
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>

static inline bool fc_jpeg_framed(const uint8_t *buf,size_t len){
    return buf && len>=4 && buf[0]==0xff && buf[1]==0xd8 && buf[len-2]==0xff && buf[len-1]==0xd9;
}
static inline int fc_mjpeg_header(char *buf,size_t cap,size_t len){
    return snprintf(buf,cap,"--fastcam\r\nContent-Type: image/jpeg\r\nContent-Length: %zu\r\n\r\n",len);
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
