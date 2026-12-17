#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "lwip/init.h"
#include "lwip/tcp.h"
#include "lwip/priv/tcp_priv.h"
#include "lwip/ip.h"
#include "lwip/prot/ip4.h"
#include "lwip/netif.h"

static struct netif net;
void tcp_timer_needed(void) {} /* Tests advance the actual slow timer explicitly. */
static ip4_addr_t local, remote, mask, gw;
static u32_t sent[256];
static unsigned nsent;
static int fail_output;

static err_t output(struct netif *n, struct pbuf *p, const ip4_addr_t *dest) {
    struct ip_hdr iph; struct tcp_hdr th;
    (void)n; (void)dest;
    assert(pbuf_copy_partial(p,&iph,sizeof iph,0)==sizeof iph);
    assert(pbuf_copy_partial(p,&th,sizeof th,IPH_HL_BYTES(&iph))==sizeof th);
    if(p->tot_len>IPH_HL_BYTES(&iph)+TCPH_HDRLEN_BYTES(&th)) {
        if(fail_output)return ERR_IF;
        assert(nsent<256);
        sent[nsent++]=lwip_ntohl(th.seqno);
    }
    return ERR_OK;
}

static err_t init_net(struct netif *n) {
    n->name[0]='t'; n->name[1]='s'; n->output=output; n->mtu=1500;
    return ERR_OK;
}

/* Start with a real allocated PCB in a deterministic established state.
   The synthetic peer supplies cumulative ACKs, not a second TCP stack. */
static struct tcp_pcb *session(u32_t start) {
    struct tcp_pcb *p=tcp_new(); assert(p);
    assert(p->rto * TCP_SLOW_INTERVAL == LWIP_TCP_RTO_TIME);
    p->state=ESTABLISHED;
    ip_addr_copy_from_ip4(p->local_ip,local);
    ip_addr_copy_from_ip4(p->remote_ip,remote);
    p->local_port=81; p->remote_port=50000;
    p->snd_nxt=start; p->lastack=start; p->snd_lbb=start;
    p->snd_wl2=start; p->snd_wl1=100;
    p->rcv_nxt=100; p->rcv_ann_right_edge=100+TCP_WND;
    p->snd_wnd=p->snd_wnd_max=20000; p->mss=TCP_MSS;
    p->cwnd=12000; p->ssthresh=12000; p->sa=8; p->sv=4; p->rto=5;
    TCP_REG_ACTIVE(p); nsent=0;
    return p;
}

static void ack(struct tcp_pcb *p,u32_t a) {
    struct pbuf *b=pbuf_alloc(PBUF_RAW,TCP_HLEN,PBUF_RAM); assert(b);
    struct tcp_hdr *h=b->payload; memset(h,0,TCP_HLEN);
    h->src=lwip_htons(p->remote_port); h->dest=lwip_htons(p->local_port);
    h->seqno=lwip_htonl(p->rcv_nxt); h->ackno=lwip_htonl(a);
    h->wnd=lwip_htons(20000); TCPH_HDRLEN_FLAGS_SET(h,5,TCP_ACK);
    ip_addr_copy_from_ip4(ip_data.current_iphdr_src,remote);
    ip_addr_copy_from_ip4(ip_data.current_iphdr_dest,local);
    ip_data.current_netif=&net; ip_data.current_input_netif=&net;
    tcp_input(b,&net);
}

#define M TCP_MSS
static struct tcp_pcb *send_window(u32_t start, unsigned port) {
    struct tcp_pcb *p=session(start); p->local_port=port;
    unsigned char data[6*M]={0};
    assert(tcp_write(p,data,sizeof data,TCP_WRITE_FLAG_COPY)==ERR_OK);
    assert(tcp_output(p)==ERR_OK); assert(nsent==6);
    return p;
}
static void dup3(struct tcp_pcb *p,u32_t a) {
    for(int i=0;i<3;i++)ack(p,a);
}
static void test_recovery(u32_t start,unsigned first,int experimental) {
    // Arrange - six transmitted segments, adjacent or separated missing data.
    struct tcp_pcb *p=send_window(start,81);
    // Act - three duplicate ACKs then a partial cumulative ACK.
    dup3(p,start);
    assert(nsent==7 && sent[6]==start && (p->flags&TF_INFR));
    p->rtime=2;
    ack(p,start+first*M);
    // Assert - stock exits; experiment retransmits first remaining segment.
    if(!experimental) {
        assert(nsent==7 && !(p->flags&TF_INFR));
        tcp_abort(p); return;
    }
    assert(nsent==8 && sent[7]==start+first*M && (p->flags&TF_INFR));
    assert(p->rtime==0 && p->nrtx==2);
    p->rtime=2;
    // Act - a further partial ACK, followed by a full ACK.
    ack(p,start+(first+1)*M);
    // Assert - only the first partial ACK resets the timer.
    assert(nsent==9 && sent[8]==start+(first+1)*M && (p->flags&TF_INFR));
    assert(p->rtime==2 && p->nrtx==3);
    ack(p,start+6*M);
    // Assert - queues/accounting fully recovered.
    assert(!(p->flags&TF_INFR) && p->unacked==NULL && p->unsent==NULL);
    assert(p->rtime==-1 && p->snd_buf==TCP_SND_BUF && p->snd_queuelen==0);
    tcp_abort(p);
}
static void test_single(unsigned port) {
    // Arrange / Act - one loss followed by a full ACK.
    u32_t start=10000;
    struct tcp_pcb *p=send_window(start,port); dup3(p,start);
    assert(nsent==7); ack(p,start+6*M);
    // Assert
    assert(!(p->flags&TF_INFR) && p->unacked==NULL && p->snd_buf==TCP_SND_BUF);
    tcp_abort(p);
}
static void test_no_loss(void) {
    // Arrange / Act - all six segments acknowledged in order.
    u32_t start=10000; struct tcp_pcb *p=send_window(start,81);
    for(unsigned i=1;i<=6;i++)ack(p,start+i*M);
    // Assert - no spurious retransmits and full buffer credit returned.
    assert(nsent==6 && p->snd_buf==TCP_SND_BUF && p->snd_queuelen==0);
    tcp_abort(p);
}
static void test_other_port(void) {
    // Arrange / Act - port 80 remains Reno.
    u32_t start=10000; struct tcp_pcb *p=send_window(start,80);
    dup3(p,start); ack(p,start+2*M);
    // Assert
    assert(nsent==7 && !(p->flags&TF_INFR)); tcp_abort(p);
}
static void test_timeout(int busy,int failed) {
    // Arrange - loss followed by busy buffer, output failure, or lost retransmit.
    u32_t start=10000; struct tcp_pcb *p=send_window(start,81); dup3(p,start);
    struct pbuf *held=NULL;
    if(busy) {
        struct tcp_seg *seg=p->unacked;
        while(seg && lwip_ntohl(seg->tcphdr->seqno)!=start+2*M)seg=seg->next;
        assert(seg); held=seg->p; pbuf_ref(held);
    }
    fail_output=failed;
    // Act - partial ACK; next segment may not be retransmittable yet.
    ack(p,start+2*M);
    assert(p->flags&TF_INFR); assert(nsent==(busy||failed?7u:8u));
    if(failed)assert(p->unsent && lwip_ntohl(p->unsent->tcphdr->seqno)==start+2*M);
    if(held)pbuf_free(held);
    fail_output=0;
    // Act - actual slow timer, forcing expiry; retransmit oldest pending segment.
    p->rtime=p->rto-1; tcp_slowtmr();
    // Assert - exit recovery, keep ordinary RTO and transmit oldest first.
    assert(!(p->flags&TF_INFR) && p->cwnd==M && sent[nsent-1]==start+2*M);
    assert(p->rto>=5);
    unsigned count=nsent;
    dup3(p,start+2*M); ack(p,start+2*M);
    assert(nsent==count && !(p->flags&TF_INFR) && p->cwnd==M);
    ack(p,start+6*M);
    assert(p->snd_buf==TCP_SND_BUF && p->snd_queuelen==0);
    tcp_abort(p);
}
static void test_rto_ticks(void) {
    // Arrange - historical low-RTT estimator state (sa=7, sv=3).
    u32_t start=10000;
    tcp_slowtmr(); // Ensure nonzero timestamp for the RTT sample.
    struct tcp_pcb *p=send_window(start,81);
    p->sa=7; p->sv=3; p->rttest=tcp_ticks; p->rtseq=start;
    // Act - acknowledge first segment within the same slow tick.
    ack(p,start+M);
    // Assert - real estimator computes three ticks; no early retry.
    assert(p->rto==3 && p->rtime==0 && p->rttest==0);
    for (int i=0;i<2;i++) { tcp_slowtmr(); assert(nsent==6); }
    tcp_slowtmr();
    assert(nsent==7 && sent[6]==start+M && p->rto==6 && p->nrtx==1);
    // Act - lose that retransmission, then advance the actual timer again.
    for (int i=0;i<5;i++) { tcp_slowtmr(); assert(nsent==7); }
    tcp_slowtmr();
    // Assert - exponential backoff remains intact at either interval.
    assert(nsent==8 && sent[7]==start+M && p->rto==12 && p->nrtx==2);
    printf("RTO test: slow tick %d ms; 3/6/12 ticks = %d/%d/%d ms\n",
           TCP_SLOW_INTERVAL,3*TCP_SLOW_INTERVAL,6*TCP_SLOW_INTERVAL,12*TCP_SLOW_INTERVAL);
    tcp_abort(p);
}
int main(int argc,char **argv) {
    int experimental=argc==2 && strcmp(argv[1],"newreno")==0;
#ifdef FASTCAM_NEWRENO_EXPERIMENT
    assert(experimental);
#else
    assert(!experimental);
#endif
    lwip_init();
    IP4_ADDR(&local,10,0,0,1); IP4_ADDR(&remote,10,0,0,2);
    IP4_ADDR(&mask,255,255,255,0); IP4_ADDR(&gw,0,0,0,0);
    assert(netif_add(&net,&local,&mask,&gw,NULL,init_net,ip4_input));
    netif_set_default(&net); netif_set_up(&net); netif_set_link_up(&net);
    assert(TCP_SLOW_INTERVAL == 2*TCP_TMR_INTERVAL);
    test_rto_ticks();
    test_no_loss(); test_single(81); test_other_port();
    test_recovery(10000,1,experimental); test_recovery(10000,2,experimental);
    test_recovery(0xfffff000,2,experimental);
    if(experimental) {
        test_timeout(1,0); test_timeout(0,1); test_timeout(0,0);
    }
    puts(experimental?"NewReno real lwIP tests passed":"Stock real lwIP tests passed");
    return 0;
}
