#pragma once
/* Minimal isolated IPv4/raw TCP host port. Not the ESP32 Wi-Fi/RTOS port. */
#define NO_SYS 1
#define SYS_LIGHTWEIGHT_PROT 0
#define LWIP_IPV4 1
#define LWIP_IPV6 0
#define LWIP_ARP 0
#define LWIP_ETHERNET 0
#define LWIP_ICMP 0
#define LWIP_UDP 0
#define LWIP_RAW 0
#define LWIP_TCP 1
#define LWIP_DHCP 0
#define LWIP_DNS 0
#define LWIP_AUTOIP 0
#define LWIP_IGMP 0
#define LWIP_TIMERS 0
#define LWIP_NETCONN 0
#define LWIP_SOCKET 0
#define LWIP_STATS 1
#define MEM_LIBC_MALLOC 1
#define MEMP_MEM_MALLOC 1
#define TCP_MSS 1440
#define TCP_SND_BUF 32120
#define TCP_WND 5760
#define TCP_SND_QUEUELEN 128
#ifndef TCP_TMR_INTERVAL
#define TCP_TMR_INTERVAL 50
#endif
#define LWIP_TCP_RTO_TIME 1500
#define LWIP_WND_SCALE 0
#define TCP_QUEUE_OOSEQ 1
#define LWIP_TCP_TIMESTAMPS 0
#define LWIP_TCP_SACK_OUT 0
#define CHECKSUM_CHECK_TCP 0
#define CHECKSUM_GEN_TCP 0
#define LWIP_NETIF_TX_SINGLE_PBUF 0
#define LWIP_SINGLE_NETIF 1
#define IP_REASSEMBLY 0
#define IP_FRAG 0
#define LWIP_HAVE_LOOPIF 0
#define LWIP_NETIF_LOOPBACK 0
#define LWIP_TCP_KEEPALIVE 0
