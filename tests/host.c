#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <signal.h>
#include "fastcam.h"
#include "jpeg_rtp.h"
#include "esp_timer.h"
static camera_fb_t fb;
bool fc_claim(void){return true;}
void fc_release(void){}
void fc_count(size_t bytes,bool sent){(void)bytes;if(!sent)fprintf(stderr,"Failed frame\n");}
void fc_observe(uint32_t c,uint32_t p,uint32_t s){(void)c;(void)p;(void)s;}
void fc_pace(int64_t start){int64_t left=66667-(esp_timer_get_time()-start);if(left>0)usleep(left);}
camera_fb_t *esp_camera_fb_get(void){return &fb;}
void esp_camera_fb_return(camera_fb_t *f){(void)f;}
int main(int argc,char **argv){signal(SIGPIPE,SIG_IGN);if(argc!=2)return 1;FILE *f=fopen(argv[1],"rb");if(!f)return 2;fseek(f,0,SEEK_END);fb.len=ftell(f);rewind(f);fb.buf=malloc(fb.len);if(fread(fb.buf,1,fb.len,f)!=fb.len)return 3;fclose(f);jpeg_rtp_t j;if(!jpeg_parse(fb.buf,fb.len,&j)){fprintf(stderr,"Invalid fixture\n");return 4;}rtsp_start();}
