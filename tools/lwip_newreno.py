#!/usr/bin/env python3
"""Experimental port-81 NewReno-style recovery, pinned ESP-IDF 5.4.2.

Run only in a disposable SDK container. Mutually exclusive with trace mode.
"""
import argparse
import os
from pathlib import Path
from lwip_recovery import FILES, digest, transform, write_atomic

EDITS = {
    "lwip/src/include/lwip/tcp.h": [
        ("/** the TCP protocol control block */\n",
         "#define FASTCAM_NEWRENO_EXPERIMENT 1\n/** the TCP protocol control block */\n"),
        ("  u8_t dupacks;\n", """  u8_t dupacks;
  /* FASTCAM_NEWRENO: zero-initialized by tcp_alloc, boundary is exclusive. */
  u8_t fc_nr_valid, fc_nr_active, fc_nr_partial;
  u32_t fc_nr_end;
"""),
    ],
    "lwip/src/core/tcp_in.c": [
        ("              if (pcb->dupacks > 3) {\n", """              if (pcb->fc_nr_active || (pcb->dupacks > 3 &&
                  (pcb->local_port != 81 || pcb->state != ESTABLISHED || (pcb->flags & TF_INFR)))) {
"""),
        ("      tcpwnd_size_t acked;\n", """      tcpwnd_size_t acked;
      const int fc_partial = pcb->fc_nr_active && TCP_SEQ_LT(ackno, pcb->fc_nr_end);
      const int fc_full = pcb->fc_nr_active && !fc_partial;
      /* Clear a stale boundary once ACK progress passes it (also across wrap). */
      if (pcb->fc_nr_valid && TCP_SEQ_GT(ackno, pcb->fc_nr_end)) {
        pcb->fc_nr_valid = 0;
      }
"""),
        ("      if (pcb->flags & TF_INFR) {\n", """      if ((pcb->flags & TF_INFR) && !fc_partial) {
        pcb->fc_nr_active = 0;
"""),
        ("""      /* Reset the number of retransmissions. */
      pcb->nrtx = 0;

      /* Reset the retransmission time-out. */
      pcb->rto = (s16_t)((pcb->sa >> 3) + pcb->sv);
""", """      /* Preserve retry and RTO state during partial recovery. */
      if (!fc_partial) {
        pcb->nrtx = 0;
        pcb->rto = (s16_t)((pcb->sa >> 3) + pcb->sv);
      }
"""),
        ("""      if (pcb->state >= ESTABLISHED) {
        if (pcb->cwnd < pcb->ssthresh) {
""", """      if (fc_partial) {
        pcb->cwnd = pcb->cwnd > acked ? pcb->cwnd - acked : 0;
        if (acked >= pcb->mss) {
          TCP_WND_INC(pcb->cwnd, pcb->mss);
        }
        /* Permit the missing segment, not a burst of new data. */
        pcb->cwnd = LWIP_MAX(pcb->cwnd, pcb->mss);
        pcb->bytes_acked = 0;
      } else if (fc_full) {
        u32_t flight = pcb->snd_nxt - ackno;
        pcb->cwnd = (tcpwnd_size_t)LWIP_MIN((u32_t)pcb->ssthresh,
            LWIP_MAX(flight, (u32_t)pcb->mss) + pcb->mss);
      } else if (pcb->state >= ESTABLISHED) {
        if (pcb->cwnd < pcb->ssthresh) {
"""),
        ("""      if (pcb->unacked == NULL) {
        pcb->rtime = -1;
      } else {
        pcb->rtime = 0;
      }
""", """      if (fc_partial) {
        /* Both queues have now been pruned. If the earliest retransmit
           is already queued after an output error, don't skip over it. */
        if (pcb->unacked != NULL &&
            (pcb->unsent == NULL || TCP_SEQ_LT(lwip_ntohl(pcb->unacked->tcphdr->seqno),
                                             lwip_ntohl(pcb->unsent->tcphdr->seqno)))) {
          (void)tcp_rexmit(pcb); /* busy pbuf: leave it for ordinary RTO */
        }
        if (!pcb->fc_nr_partial || pcb->rtime < 0) {
          pcb->rtime = 0;
        }
        pcb->fc_nr_partial = 1;
      } else if (pcb->unacked == NULL) {
        pcb->rtime = -1;
      } else {
        pcb->rtime = 0;
      }
"""),
    ],
    "lwip/src/core/tcp_out.c": [
        ("  if (pcb->rttest == 0) {\n", "  if (pcb->rttest == 0 && !pcb->fc_nr_active) {\n"),
        ("""  /* concatenate unsent queue after unacked queue */
  seg->next = pcb->unsent;
""", """  /* FASTCAM_NEWRENO: a failed partial retransmit can be at the head
     of unsent, before the remaining unacked queue. Preserve sequence order. */
  if (pcb->fc_nr_active && pcb->unsent != NULL &&
      TCP_SEQ_LT(lwip_ntohl(pcb->unsent->tcphdr->seqno), lwip_ntohl(seg->tcphdr->seqno))) {
    struct tcp_seg *a = pcb->unacked, *b = pcb->unsent;
    struct tcp_seg **tail = &pcb->unsent;
    while (a != NULL && b != NULL) {
      struct tcp_seg **pick = TCP_SEQ_LT(lwip_ntohl(a->tcphdr->seqno),
                                       lwip_ntohl(b->tcphdr->seqno)) ? &a : &b;
      *tail = *pick;
      *pick = (*pick)->next;
      tail = &(*tail)->next;
    }
    *tail = a != NULL ? a : b;
#if TCP_OVERSIZE
    if (a != NULL) {
      pcb->unsent_oversize = 0;
#if TCP_OVERSIZE_DBGCHECK
      seg->oversize_left = 0;
#endif
    }
#endif
    pcb->unacked = NULL;
    tcp_set_flags(pcb, TF_RTO);
    pcb->rto_end = pcb->snd_nxt;
    pcb->rttest = 0;
    return ERR_OK;
  }
  /* concatenate unsent queue after unacked queue */
  seg->next = pcb->unsent;
"""),
        ("""  /* increment number of retransmissions */
  if (pcb->nrtx < 0xFF) {
""", """  if (pcb->fc_nr_active || (pcb->local_port == 81 && pcb->state == ESTABLISHED)) {
    pcb->fc_nr_end = pcb->snd_nxt;
    pcb->fc_nr_valid = 1;
    pcb->fc_nr_active = pcb->fc_nr_partial = 0;
    tcp_clear_flags(pcb, TF_INFR);
    pcb->dupacks = 0;
  }
  /* increment number of retransmissions */
  if (pcb->nrtx < 0xFF) {
"""),
        ("  if (pcb->unacked != NULL && !(pcb->flags & TF_INFR)) {\n", """  const int fc_enabled = pcb->local_port == 81 && pcb->state == ESTABLISHED;
  if (fc_enabled && pcb->fc_nr_valid && !TCP_SEQ_GT(pcb->lastack, pcb->fc_nr_end)) {
    return;
  }
  if (pcb->unacked != NULL && !(pcb->flags & TF_INFR)) {
"""),
        ("      pcb->ssthresh = LWIP_MIN(pcb->cwnd, pcb->snd_wnd) / 2;\n", """      if (fc_enabled) {
        pcb->fc_nr_end = pcb->snd_nxt;
        pcb->fc_nr_valid = pcb->fc_nr_active = 1;
        pcb->fc_nr_partial = 0;
        pcb->ssthresh = (tcpwnd_size_t)((pcb->snd_nxt - pcb->lastack) / 2);
      } else {
        pcb->ssthresh = LWIP_MIN(pcb->cwnd, pcb->snd_wnd) / 2;
      }
"""),
    ],
}


def inspect(root):
    result = {}
    states = set()
    for path, expected in FILES.items():
        raw = (root / path).read_bytes()
        source = raw.decode("utf-8")
        edits = EDITS.get(path, [])
        if digest(raw) == expected:
            result[path] = (source, transform(source, edits))
            if edits:
                states.add("stock")
        elif edits:
            original = transform(source, edits, reverse=True)
            if digest(original.encode()) != expected or transform(original, edits) != source:
                raise ValueError(f"Unrecognized SDK source: {path}")
            result[path] = (original, source)
            states.add("newreno")
        else:
            raise ValueError(f"Unrecognized SDK source: {path}")
    if len(states) != 1:
        raise ValueError("Mixed NewReno source state; use a fresh SDK container")
    return states.pop(), result


def apply(root, mode):
    current, result = inspect(root)
    desired = mode.removeprefix("check-")
    if mode.startswith("check-"):
        if current != desired:
            raise ValueError(f"Expected {desired}, found {current}")
    elif desired != current:
        for path in EDITS:
            write_atomic(root / path, result[path][desired == "newreno"])
        if inspect(root)[0] != desired:
            raise ValueError("Post-write verification failed")
    return desired


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=["newreno", "stock", "check-newreno", "check-stock"])
    p.add_argument("--root", type=Path)
    a = p.parse_args()
    if a.root is None and not os.environ.get("IDF_PATH"):
        p.error("set IDF_PATH or supply --root")
    root = a.root or Path(os.environ["IDF_PATH"]) / "components/lwip"
    try:
        print("lwIP NewReno source verified:", apply(root, a.mode))
    except (ValueError, OSError, UnicodeError) as exc:
        p.exit(1, f"lwIP NewReno source rejected: {exc}\n")


if __name__ == "__main__":
    main()
