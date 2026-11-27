#include <sys/socket.h>
#include <sys/uio.h>
#include <errno.h>
#include <stddef.h>
ssize_t __real_sendmsg(int fd, const struct msghdr *m, int flags);
ssize_t __wrap_sendmsg(int fd, const struct msghdr *m, int flags){
    static unsigned calls;
    if(++calls%11==0){errno=EINTR;return -1;}
    // Force partial writes inside a header or across header/payload boundary.
    size_t budget=calls%3==0?7:211;
    struct iovec v[16];struct msghdr copy=*m;size_t used=0;
    for(size_t i=0;i<m->msg_iovlen&&budget;i++){
        v[used]=m->msg_iov[i];if(v[used].iov_len>budget)v[used].iov_len=budget;
        budget-=v[used++].iov_len;
    }
    copy.msg_iov=v;copy.msg_iovlen=used;
    return __real_sendmsg(fd,&copy,flags);
}

ssize_t __real_send(int fd,const void *buf,size_t len,int flags);
ssize_t __wrap_send(int fd,const void *buf,size_t len,int flags){
    static unsigned calls;
    if(++calls%11==0){errno=EINTR;return -1;}
    size_t budget=calls%3==0?7:211;
    return __real_send(fd,buf,len<budget?len:budget,flags);
}
