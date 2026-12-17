#!/usr/bin/env python3
"""Run real pinned lwIP TCP code on an isolated host port, stock and patched."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import lwip_newreno as nr
from lwip_recovery import FILES

CORE = ("init", "def", "mem", "memp", "pbuf", "stats", "netif", "ip",
        "inet_chksum", "tcp", "tcp_in", "tcp_out")


def run(root):
    # Arrange - exact SDK, disposable copy. Never modify the installed SDK.
    nr.apply(root, "check-stock")
    with tempfile.TemporaryDirectory(prefix="fastcam-lwip-host-") as d:
        work = Path(d)
        src = work / "lwip/src"
        shutil.copytree(root / "lwip/src", src)
        fixture = ROOT / "tests/lwip_host"

        # Act / Assert - compile and execute the same harness against real
        # stock and patched tcp_input/tcp_output/tcp_slowtmr implementations.
        for mode in ("stock", "newreno"):
            nr.apply(work, mode)
            nr.apply(work, "check-" + mode)
            sources = [src / "core" / (name + ".c") for name in CORE]
            sources += [src / "core/ipv4" / name for name in ("ip4.c", "ip4_addr.c")]
            for timer in (50,25):
                executable = work / f"test-{mode}-{timer}"
                cmd = ["cc", "-std=c11", "-O1", "-g", f"-DTCP_TMR_INTERVAL={timer}",
                       "-I" + str(fixture / "include"), "-I" + str(src / "include"),
                       str(fixture / "test_recovery.c")]
                subprocess.run(cmd + [str(s) for s in sources] + ["-o", str(executable)], check=True)
                subprocess.run([str(executable), mode], check=True)

        # Assert - exact source rollback and rejection of an unknown source.
        nr.apply(work, "stock")
        nr.apply(work, "check-stock")
        for path, sha in FILES.items():
            assert hashlib.sha256((work / path).read_bytes()).hexdigest() == sha
        first = work / next(iter(FILES))
        first.write_bytes(first.read_bytes() + b"\n/* unknown */\n")
        before = {p: (work / p).read_bytes() for p in FILES}
        try:
            nr.apply(work, "newreno")
        except ValueError:
            pass
        else:
            raise AssertionError("Unknown source accepted")
        assert before == {p: (work / p).read_bytes() for p in FILES}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    args = parser.parse_args()
    if args.root is None and not os.environ.get("IDF_PATH"):
        parser.error("set IDF_PATH or supply --root")
    run(args.root or Path(os.environ["IDF_PATH"]) / "components/lwip")
