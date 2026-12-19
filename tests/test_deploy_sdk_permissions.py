"""Run in the actual disposable ESP-IDF container (root), not on Nimbus."""
import os
from pathlib import Path
import shlex
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"tools"))
from deploy import SDK_BOOTSTRAP

def main():
    # Arrange - stock root-owned SDK and an otherwise unprivileged UID.
    if os.geteuid()!=0 or Path(os.environ.get("IDF_PATH","/nonexistent")).resolve()!=Path("/opt/esp/idf"):
        raise RuntimeError("Run only inside the disposable pinned SDK container as root")
    patch=shlex.quote(str(ROOT/"tools/lwip_newreno.py"))
    python=shlex.quote(sys.executable)
    uid="12345"
    gid="12345"
    script=f"""
set -euo pipefail
test "$(id -u)" = {uid}
test "$(id -g)" = {gid}
{python} -B {patch} check-stock
{python} -B {patch} newreno
{python} -B {patch} check-newreno
{python} -B {patch} stock
{python} -B {patch} check-stock
"""
    # Act - invoke the exact Docker bootstrap with a non-root identity.
    env=dict(os.environ,HOME="/tmp",PYTHONDONTWRITEBYTECODE="1")
    result=subprocess.run([sys.executable,"-I","-c",SDK_BOOTSTRAP,uid,gid,script],env=env)
    # Assert - source mutation and verification passed as a non-root user,
    # followed by exact restoration to the stock SDK.
    assert result.returncode==0, "Non-root SDK patch/restore failed"
    print("Non-root SDK patch and restoration passed")

if __name__=="__main__":
    main()
