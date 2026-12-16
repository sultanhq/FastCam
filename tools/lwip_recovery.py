#!/usr/bin/env python3
"""Opt-in, source-pinned TCP recovery tracing for ESP-IDF v5.4.2.

No congestion-control or timer changes. Run in a disposable SDK container.
"""
import argparse
import hashlib
import os
from pathlib import Path
import tempfile

FILES = {
    "lwip/src/core/tcp.c": "add731715c74fbcb50f85ce504e32168f93dd66c0d4f8aa42d355227f53fe59d",
    "lwip/src/core/tcp_in.c": "387d39863ae183f538cf762d8b5ebddda173d53602fff4759d45c19bddcca7ae",
    "lwip/src/core/tcp_out.c": "f8d44fafd6f9dc81442317f9d196aec772f37e02bfdb8ef601601a73454e7660",
    "lwip/src/include/lwip/tcp.h": "3ad840499a0298a5700064ce857343cce90254f59e944169b8bbaf3223abcd33",
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def event(indent, name, ack="pcb->lastack"):
    # All call sites execute on the serialized TCP/IP core. Static per-site
    # budget bounds UART overhead; no heap allocation or per-ACK tracing.
    return "\n".join(indent + line for line in [
        "{ /* FASTCAM_RECOVERY_TRACE */",
        "  static unsigned fc_budget = 16;",
        "  if (pcb->local_port == 81 && pcb->state >= ESTABLISHED && fc_budget != 0) {",
        "    --fc_budget;",
        '    printf("FC_TCP %s tick=%lu port=%u ack=%lu una=%lu nxt=%lu "',
        '           "rtime=%d rto=%d nrtx=%u sa=%d sv=%d cwnd=%lu ssthresh=%lu "',
        '           "flags=%u remain=%u\\n",',
        f'           "{name}", (unsigned long)tcp_ticks, (unsigned)pcb->remote_port,',
        f"           (unsigned long)({ack}), (unsigned long)pcb->lastack,",
        "           (unsigned long)pcb->snd_nxt, (int)pcb->rtime, (int)pcb->rto,",
        "           (unsigned)pcb->nrtx, (int)pcb->sa, (int)pcb->sv,",
        "           (unsigned long)pcb->cwnd, (unsigned long)pcb->ssthresh,",
        "           (unsigned)pcb->flags, fc_budget);",
        "  }",
        "}",
    ]) + "\n"


def after(anchor, name, indent, ack="pcb->lastack"):
    return anchor, anchor + event(indent, name, ack)


def before(anchor, name, indent, ack="pcb->lastack"):
    return anchor, event(indent, name, ack) + anchor


EDITS = {
    "lwip/src/core/tcp.c": [
        after("        if (pcb->rtime >= pcb->rto) {\n", "rto-due", "          "),
        before("            tcp_rexmit_rto_commit(pcb);\n", "rto-commit", "            "),
    ],
    "lwip/src/core/tcp_in.c": [
        after("      if (pcb->flags & TF_INFR) {\n", "recovery-ack", "        ", "ackno"),
    ],
    "lwip/src/core/tcp_out.c": [
        after('      LWIP_DEBUGF(TCP_RTO_DEBUG, ("tcp_rexmit_rto: segment busy\\n"));\n',
              "rto-busy", "      "),
        after('    LWIP_DEBUGF(TCP_RTO_DEBUG, ("tcp_rexmit_rto: segment busy\\n"));\n',
              "rto-tail-busy", "    "),
        after('    LWIP_DEBUGF(TCP_RTO_DEBUG, ("tcp_rexmit busy\\n"));\n',
              "fast-busy", "    "),
        after("      tcp_set_flags(pcb, TF_INFR);\n", "fast-entry", "      "),
    ],
}


def replace_once(data, old, new):
    # Match whole lines, not a suffix of a more deeply indented line.
    lines = data.splitlines(keepends=True)
    target = old.splitlines(keepends=True)
    matches = [i for i in range(len(lines)) if lines[i:i+len(target)] == target]
    if len(matches) != 1:
        raise ValueError(f"Expected one exact anchor, found {len(matches)}: {old[:100]!r}")
    i = matches[0]
    return "".join(lines[:i]) + new + "".join(lines[i+len(target):])


def transform(data, edits, reverse=False):
    for old, new in reversed(edits) if reverse else edits:
        data = replace_once(data, new if reverse else old, old if reverse else new)
    return data


def inspect(root):
    result = {}
    for path, expected in FILES.items():
        raw = (root / path).read_bytes()
        original = raw.decode("utf-8")
        edits = EDITS.get(path, [])
        if digest(raw) == expected:
            result[path] = (original, transform(original, edits), "stock")
        elif edits:
            stock = transform(original, edits, reverse=True)
            if digest(stock.encode()) != expected or transform(stock, edits) != original:
                raise ValueError(f"Unrecognized SDK source: {path}")
            result[path] = (stock, original, "trace")
        else:
            raise ValueError(f"Unrecognized SDK source: {path}")
    return result


def write_atomic(path, content):
    mode = path.stat().st_mode & 0o777
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(content.encode())
            f.flush()
            os.chmod(tmp, mode)
            os.replace(tmp, path)
        finally:
            if tmp.exists():
                tmp.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["trace", "stock", "check-trace", "check-stock"])
    parser.add_argument("--root", type=Path, default=None,
                        help="ESP-IDF components/lwip directory")
    args = parser.parse_args()
    root = args.root
    if root is None:
        if not os.environ.get("IDF_PATH"):
            parser.error("set IDF_PATH or supply --root")
        root = Path(os.environ["IDF_PATH"]) / "components/lwip"
    try:
        # Validate every source file before making any changes.
        result = inspect(root)
        desired = args.mode.removeprefix("check-")
        if args.mode.startswith("check-"):
            for path, (_, _, state) in result.items():
                if path in EDITS and state != desired:
                    raise ValueError(f"{path}: expected {desired}, found {state}")
        else:
            for path, (stock, traced, state) in result.items():
                if path in EDITS and state != desired:
                    write_atomic(root / path, traced if desired == "trace" else stock)
            for path, (_, _, state) in inspect(root).items():
                if path in EDITS and state != desired:
                    raise ValueError(f"Verification failed: {path}")
        print(f"lwIP recovery source verified: {desired}")
    except (OSError, UnicodeError, ValueError) as exc:
        parser.exit(1, f"lwIP recovery source rejected: {exc}\n")


if __name__ == "__main__":
    main()
