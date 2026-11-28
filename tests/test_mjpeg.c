#include <assert.h>
#include <string.h>
#include "../main/mjpeg_frame.h"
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
    return 0;
}
