#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <ctype.h>
#include <unistd.h>
#include <sys/socket.h>
#include <sys/uio.h>
#include <sys/select.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_timer.h"
#include "esp_random.h"
#include "esp_log.h"
#include "fastcam.h"
#include "jpeg_rtp.h"

#ifndef PORT
#define PORT 554
#endif
#define PACKET 1400
#define INPUT 2048
#ifndef CONFIG_FC_RTP_BATCH
#define CONFIG_FC_RTP_BATCH 4
#endif
#define BATCH CONFIG_FC_RTP_BATCH
#ifndef CONFIG_FC_RTP_PACKED
#define CONFIG_FC_RTP_PACKED 0
#endif
static const char *TAG="rtsp";
static bool send_all(int fd,const void *data,size_t len){const uint8_t *p=data;while(len){ssize_t n=send(fd,p,len,0);if(n<0&&errno==EINTR)continue;if(n<=0)return false;p+=n;len-=n;}return true;}
// TCP can short-write across either vector; advance both correctly.
static bool send_vectors(int fd,struct iovec *v,unsigned count){
    unsigned i=0;
    while(i<count){
        struct msghdr m={.msg_iov=v+i,.msg_iovlen=count-i};
        ssize_t sent=sendmsg(fd,&m,0);
        if(sent<0&&errno==EINTR)continue;
        if(sent<=0)return false;
        size_t left=(size_t)sent;
        while(i<count&&left>=v[i].iov_len){left-=v[i].iov_len;i++;}
        if(i<count&&left){v[i].iov_base=(uint8_t *)v[i].iov_base+left;v[i].iov_len-=left;}
    }
    return true;
}
static bool reply(int fd,int seq,int code,const char *reason,const char *extra,const char *body){char h[768];size_t len=body?strlen(body):0;int n=snprintf(h,sizeof h,"RTSP/1.0 %d %s\r\nCSeq: %d\r\nServer: FastCam/0.6.1\r\n%sContent-Length: %u\r\n\r\n",code,reason,seq,extra?extra:"",(unsigned)len);return n>0&&(size_t)n<sizeof h&&send_all(fd,h,n)&&(!len||send_all(fd,body,len));}
static const char *header(const char *r,const char *key){size_t k=strlen(key);const char *p=strstr(r,"\r\n");while(p){p+=2;if(!*p||*p=='\r')break;if(!strncasecmp(p,key,k)&&p[k]==':'){p+=k+1;while(*p==' '||*p=='\t')p++;return p;}p=strstr(p,"\r\n");}return NULL;}
static bool token(const char *p,const char *s){if(!p)return false;const char *e=strstr(p,"\r\n");const char *f=strstr(p,s);return e&&f&&f+strlen(s)<=e;}
static bool session_valid(const char *r,const char *sid){const char *p=header(r,"Session");size_t n=strlen(sid);return p&&!strncmp(p,sid,n)&&(p[n]=='\r'||p[n]==';'||p[n]==' ');}
static bool path_valid(const char *uri){const char *p=strstr(uri,"://");p=p?strchr(p+3,'/'):uri;return p&&(!strcmp(p,"/live")||!strcmp(p,"/live/")||!strcmp(p,"/live/trackID=0"));}
static bool serve(int fd){
    char input[INPUT+1]={0},sid[16],extra[360],sdp[400];uint8_t packet[BATCH][156];struct iovec vectors[BATCH*2];size_t used=0;
    // Keep the experimental scratch buffer off the task stack; fall back on low memory.
    uint8_t *packed=CONFIG_FC_RTP_PACKED?malloc(BATCH*(PACKET+4)):NULL;
    uint32_t ssrc=esp_random(),base=esp_random();uint16_t seq=(uint16_t)esp_random();snprintf(sid,sizeof sid,"%08lx",(unsigned long)esp_random());
    bool setup=false,playing=false,claimed=false,ok=true;unsigned channel=0;int64_t last=esp_timer_get_time(),epoch=last;unsigned bad_frames=0;
    while(ok){
        fd_set readset;FD_ZERO(&readset);FD_SET(fd,&readset);struct timeval tv={.tv_sec=playing?0:1,.tv_usec=0};
        int ready=select(fd+1,&readset,NULL,NULL,&tv);if(ready<0){if(errno==EINTR)continue;break;}
        if(ready){if(used==INPUT)break;ssize_t n=recv(fd,input+used,INPUT-used,0);if(n<=0)break;used+=n;input[used]=0;last=esp_timer_get_time();}
        while(used&&ok){
            if(input[0]=='$'){if(used<4)break;size_t n=4+((unsigned)(uint8_t)input[2]<<8)+(uint8_t)input[3];if(n>INPUT){ok=false;break;}if(used<n)break;memmove(input,input+n,used-n);used-=n;input[used]=0;continue;}
            char *end=strstr(input,"\r\n\r\n");if(!end){if(used==INPUT)ok=false;break;}
            size_t head=end-input+4;const char *cl=header(input,"Content-Length");long body=cl?strtol(cl,NULL,10):0;if(body<0||body>INPUT-head){ok=false;break;}if(used<head+(size_t)body)break;
            char method[24],uri[256],version[20];const char *cs=header(input,"CSeq");int cseq=cs?atoi(cs):0;
            if(sscanf(input,"%23s %255s %19s",method,uri,version)!=3||strcmp(version,"RTSP/1.0")||!cs){reply(fd,cseq,400,"Bad Request",NULL,NULL);ok=false;break;}
            if(!strcmp(method,"OPTIONS"))ok=reply(fd,cseq,200,"OK","Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN, GET_PARAMETER\r\n",NULL);
            else if(!path_valid(uri))ok=reply(fd,cseq,404,"Not Found",NULL,NULL);
            else if(!strcmp(method,"DESCRIBE")){
                snprintf(sdp,sizeof sdp,"v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=FastCam\r\nc=IN IP4 0.0.0.0\r\nt=0 0\r\na=control:*\r\nm=video 0 RTP/AVP 26\r\na=rtpmap:26 JPEG/90000\r\na=control:trackID=0\r\n");
                snprintf(extra,sizeof extra,"Content-Type: application/sdp\r\nContent-Base: %s%s\r\n",uri,uri[strlen(uri)-1]=='/'?"":"/");ok=reply(fd,cseq,200,"OK",extra,sdp);
            }else if(!strcmp(method,"SETUP")){
                const char *tr=header(input,"Transport");const char *p=tr?strstr(tr,"interleaved="):NULL;unsigned a=0,b=1;
                if(!token(tr,"RTP/AVP/TCP")||(p&&(!token(tr,"interleaved=")||sscanf(p,"interleaved=%u-%u",&a,&b)!=2||a>254||b!=a+1)))ok=reply(fd,cseq,461,"Unsupported Transport",NULL,NULL);
                else if(playing)ok=reply(fd,cseq,455,"Method Not Valid in This State",NULL,NULL);
                else {channel=a;setup=true;snprintf(extra,sizeof extra,"Transport: RTP/AVP/TCP;unicast;interleaved=%u-%u;ssrc=%08lx\r\nSession: %s\r\n",a,b,(unsigned long)ssrc,sid);ok=reply(fd,cseq,200,"OK",extra,NULL);}
            }else if(!strcmp(method,"PLAY")){
                if(!setup||!session_valid(input,sid))ok=reply(fd,cseq,454,"Session Not Found",NULL,NULL);
                else if(!playing&&!fc_claim())ok=reply(fd,cseq,503,"Service Unavailable",NULL,NULL);
                else {claimed=true;playing=true;snprintf(extra,sizeof extra,"Session: %s\r\n",sid);ok=reply(fd,cseq,200,"OK",extra,NULL);}
            }else if(!strcmp(method,"GET_PARAMETER")){if(setup&&!session_valid(input,sid))ok=reply(fd,cseq,454,"Session Not Found",NULL,NULL);else{snprintf(extra,sizeof extra,"Session: %s\r\n",sid);ok=reply(fd,cseq,200,"OK",setup?extra:NULL,NULL);}}
            else if(!strcmp(method,"TEARDOWN")){if(!setup||!session_valid(input,sid))ok=reply(fd,cseq,454,"Session Not Found",NULL,NULL);else{reply(fd,cseq,200,"OK",NULL,NULL);ok=false;}}
            else ok=reply(fd,cseq,405,"Method Not Allowed",NULL,NULL);
            size_t consumed=head+(size_t)body;memmove(input,input+consumed,used-consumed);used-=consumed;input[used]=0;
        }
        if(!ok)break;
        if(!playing){if(esp_timer_get_time()-last>15000000)break;continue;}
        int64_t start=esp_timer_get_time();camera_fb_t *fb=esp_camera_fb_get();if(!fb){fc_count(0,false);if(++bad_frames>=30)break;vTaskDelay(pdMS_TO_TICKS(100));continue;}
        int64_t captured=esp_timer_get_time();jpeg_rtp_t j;if(!jpeg_parse(fb->buf,fb->len,&j)){fc_count(0,false);esp_camera_fb_return(fb);if(++bad_frames>=30)break;fc_pace(start);continue;}
        int64_t parsed=esp_timer_get_time();bad_frames=0;size_t off=0;uint32_t ts=base+(uint32_t)((start-epoch)*9/100);
        while(off<j.length&&ok){
            unsigned count=0;
            while(count<BATCH&&off<j.length){
                size_t before=off;uint8_t *p=packet[count];
                size_t h=jpeg_header(&j,p+4,sizeof packet[0]-4,PACKET,&off,&seq,ts,ssrc);
                if(!h){ok=false;break;}
                size_t n=h+off-before;p[0]='$';p[1]=channel;p[2]=n>>8;p[3]=n;
                vectors[count*2]=(struct iovec){.iov_base=p,.iov_len=h+4};
                vectors[count*2+1]=(struct iovec){.iov_base=(void *)(j.scan+before),.iov_len=off-before};
                count++;
            }
            if(ok&&packed){
                size_t len=0;
                for(unsigned i=0;i<count*2;i++){
                    memcpy(packed+len,vectors[i].iov_base,vectors[i].iov_len);
                    len+=vectors[i].iov_len;
                }
                if(!send_all(fd,packed,len))ok=false;
            }else if(ok&&!send_vectors(fd,vectors,count*2))ok=false;
        }
        int64_t finished=esp_timer_get_time();
        fc_count(fb->len,ok);esp_camera_fb_return(fb);
        if(ok){fc_observe(captured-start,parsed-captured,finished-parsed);fc_pace(start);}
    }
    if(claimed)fc_release();
    free(packed);
    return ok;
}
static void server(void *arg){(void)arg;for(;;){int listener=socket(AF_INET,SOCK_STREAM,IPPROTO_TCP);if(listener<0){vTaskDelay(pdMS_TO_TICKS(1000));continue;}int yes=1;setsockopt(listener,SOL_SOCKET,SO_REUSEADDR,&yes,sizeof yes);struct sockaddr_in addr={.sin_family=AF_INET,.sin_port=htons(PORT),.sin_addr.s_addr=htonl(INADDR_ANY)};
    if(bind(listener,(struct sockaddr *)&addr,sizeof addr)||listen(listener,1)){close(listener);vTaskDelay(pdMS_TO_TICKS(1000));continue;}
    ESP_LOGI(TAG,"RTSP listening on port %d",PORT);for(;;){int fd=accept(listener,NULL,NULL);if(fd<0)break;struct timeval timeout={.tv_sec=3};setsockopt(fd,SOL_SOCKET,SO_SNDTIMEO,&timeout,sizeof timeout);setsockopt(fd,IPPROTO_TCP,TCP_NODELAY,&yes,sizeof yes);serve(fd);shutdown(fd,SHUT_RDWR);close(fd);}close(listener);}}
void rtsp_start(void){if(xTaskCreate(server,"rtsp",8192,NULL,5,NULL)!=pdPASS)ESP_LOGE(TAG,"RTSP task creation failed");}
