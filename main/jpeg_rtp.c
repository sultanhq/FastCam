#include "jpeg_rtp.h"
#include <string.h>
static unsigned be16(const uint8_t *p) { return ((unsigned)p[0]<<8)|p[1]; }
static void put16(uint8_t *p, unsigned v) {p[0]=v>>8;p[1]=v;}
static void put32(uint8_t *p, uint32_t v) {p[0]=v>>24;p[1]=v>>16;p[2]=v>>8;p[3]=v;}
bool jpeg_parse(const uint8_t *p, size_t n, jpeg_rtp_t *j) {
    if (!p || !j || n<4 || p[0]!=0xff || p[1]!=0xd8) return false;
    memset(j,0,sizeof(*j)); unsigned tables=0; bool sof=false;
    size_t i=2;
    while(i<n) {
        if(p[i++]!=0xff) return false;
        while(i<n && p[i]==0xff) i++;
        if(i>=n) return false;
        unsigned m=p[i++];
        if(i+2>n) return false;
        size_t len=be16(p+i); if(len<2 || len>n-i) return false;
        const uint8_t *s=p+i+2; size_t l=len-2;
        if(m==0xdb) {
            while(l) { if(l<65 || s[0]>1) return false;
                memcpy(j->tables+64*s[0],s+1,64); tables|=1u<<s[0]; s+=65;l-=65; }
        } else if(m==0xc0) {
            if(l!=15 || s[0]!=8 || s[5]!=3 || s[6]!=1 || s[9]!=2 || s[12]!=3 || s[8]!=0 || s[11]!=1 || s[14]!=1 || s[10]!=0x11 || s[13]!=0x11) return false;
            unsigned h=be16(s+1),w=be16(s+3);
            if(!w || !h || w>2040 || h>2040 || w%8 || h%8) return false;
            if(s[7]==0x21) j->type=0; else if(s[7]==0x22) j->type=1; else return false;
            j->width8=w/8;j->height8=h/8;sof=true;
        } else if(m==0xdd) { if(l!=2 || be16(s)!=0) return false; }
        else if(m==0xda) {
            if(!sof || tables!=3 || l!=10 || s[0]!=3 || s[1]!=1 || s[2]!=0 || s[3]!=2 || s[4]!=0x11 || s[5]!=3 || s[6]!=0x11 || s[7]!=0 || s[8]!=63 || s[9]!=0) return false;
            size_t start=i+len, k=start;
            // Baseline single scan: only stuffed FF bytes or EOI are permitted.
            while(k+1<n) {
                const uint8_t *marker=memchr(p+k,0xff,n-k-1);
                if(!marker) return false;
                k=(size_t)(marker-p);
                if(p[k+1]==0) {k+=2;continue;}
                if(p[k+1]==0xd9 && k>start && k-start<=0xffffff) {j->scan=p+start;j->length=k-start;return true;}
                return false;
            }
            return false;
        } else if(m>=0xc0 && m<=0xcf && m!=0xc4) return false;
        i+=len;
    }
    return false;
}
size_t jpeg_header(const jpeg_rtp_t *j,uint8_t *d,size_t header_cap,size_t cap,size_t *off,uint16_t *seq,uint32_t ts,uint32_t ssrc) {
    if(!j || !d || !off || !seq || *off>=j->length || *off>0xffffff) return 0;
    size_t h=*off?20:152; if(cap<=h || header_cap<h) return 0;
    size_t take=j->length-*off; if(take>cap-h) take=cap-h;
    d[0]=0x80;d[1]=26|((*off+take==j->length)?0x80:0);put16(d+2,(*seq)++);put32(d+4,ts);put32(d+8,ssrc);
    d[12]=0;d[13]=*off>>16;d[14]=*off>>8;d[15]=*off;d[16]=j->type;d[17]=255;d[18]=j->width8;d[19]=j->height8;
    if(!*off) {d[20]=0;d[21]=0;put16(d+22,128);memcpy(d+24,j->tables,128);}
    *off+=take;return h;
}

size_t jpeg_packet(const jpeg_rtp_t *j,uint8_t *d,size_t cap,size_t *off,uint16_t *seq,uint32_t ts,uint32_t ssrc) {
    if(!off) return 0;
    size_t before=*off;
    size_t h=jpeg_header(j,d,cap,cap,off,seq,ts,ssrc);
    if(!h) return 0;
    size_t n=*off-before; memcpy(d+h,j->scan+before,n); return h+n;
}
