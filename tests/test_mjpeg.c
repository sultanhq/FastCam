#include <assert.h>
#include <string.h>
#include "../main/mjpeg_frame.h"
struct writer {char out[32];size_t used;int fail;};
static int partial_write(void *ctx,const char *buf,size_t len){
    struct writer *w=ctx;
    if(w->fail)return w->fail;
    size_t n=len>2?2:len;
    memcpy(w->out+w->used,buf,n);w->used+=n;return (int)n;
}
int main(void){
    // Arrange - small framed JPEG and an invalid boundary.
    uint8_t jpeg[]={0xff,0xd8,0x01,0x02,0xff,0xd9};
    char header[112];
    // Act / Assert - preserve the JPEG and generate multipart framing.
    assert(fc_jpeg_framed(jpeg,sizeof jpeg));
    int n=fc_mjpeg_header(header,sizeof header,sizeof jpeg);
    assert(n==(int)strlen(header));
    assert(!strcmp(header,"--fastcam\r\nContent-Type: image/jpeg\r\nContent-Length: 6\r\n\r\n"));
    // Act / Assert - reject missing EOI, short and null inputs.
    jpeg[5]=0;
    assert(!fc_jpeg_framed(jpeg,sizeof jpeg));
    assert(!fc_jpeg_framed(jpeg,2));
    assert(!fc_jpeg_framed(NULL,6));
    // Arrange - mock partial writes.
    struct writer w={0};
    // Act
    assert(fc_write_all(partial_write,&w,"abcdef",6));
    // Assert - preserve all bytes.
    assert(w.used==6 && !memcmp(w.out,"abcdef",6));
    // Arrange / Act / Assert - stop on failure.
    w.fail=-1;
    assert(!fc_write_all(partial_write,&w,"x",1));
    assert(w.used==6);
    assert(strstr(FC_DIRECT_HTTP_HEADER,"Connection: close\r\n"));
    assert(!strstr(FC_DIRECT_HTTP_HEADER,"Transfer-Encoding"));
    // Arrange - non-divisible payload and bounded staging, partial writes.
    char stage[3];w=(struct writer){0};
    // Act
    assert(fc_write_staged(partial_write,&w,"abcdefg",7,stage,sizeof stage));
    // Assert - exact output, including tail segment.
    assert(w.used==7 && !memcmp(w.out,"abcdefg",7));
    // Arrange / Act / Assert - missing staging uses the original direct path.
    w=(struct writer){0};
    assert(fc_write_staged(partial_write,&w,"abc",3,NULL,0));
    assert(w.used==3 && !memcmp(w.out,"abc",3));
    // Arrange / Act / Assert - errors are not retried.
    w.fail=-1;
    assert(!fc_write_staged(partial_write,&w,"abcdefg",7,stage,sizeof stage));
    assert(w.used==3);
    // Arrange / Act / Assert - protect reserve and contiguous space.
    assert(fc_stage_can_allocate(FC_STAGE_RESERVE+4096,4096,4096));
    assert(!fc_stage_can_allocate(FC_STAGE_RESERVE+4095,4096,4096));
    assert(!fc_stage_can_allocate(FC_STAGE_RESERVE+8192,4095,4096));
    assert(!fc_stage_can_allocate(100000,100000,0));
    // Arrange - prefixed second header with deferred CRLF.
    char next[112];
    // Act
    int next_n=fc_mjpeg_header_prefix(next,sizeof next,6,true);
    // Assert - exact wire bytes, including previous frame separator.
    assert(next_n==(int)strlen(next));
    assert(!strcmp(next,"\r\n--fastcam\r\nContent-Type: image/jpeg\r\nContent-Length: 6\r\n\r\n"));
    // Arrange - uneven segment size and partial writes.
    w=(struct writer){0};
    // Act
    assert(fc_write_segmented(partial_write,&w,"abcdefg",7,3));
    // Assert - no duplicated or missing bytes.
    assert(w.used==7 && !memcmp(w.out,"abcdefg",7));
    // Arrange / Act / Assert - immediate failure does not replay data.
    w.fail=-1;
    assert(!fc_write_segmented(partial_write,&w,"xyz",3,2));
    assert(w.used==7);
    return 0;
}
