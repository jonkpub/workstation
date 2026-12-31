"""Transport hold: the exact native entrypoint must refuse before reading a key.
No socket, service launch, real user path or credentials.
"""
import os
from pathlib import Path
import subprocess
import tempfile

ROOT=Path(__file__).resolve().parents[1]
WS=Path(os.environ.get("WS",ROOT/".build/workstation"))
with tempfile.TemporaryDirectory() as temp:
    home=Path(temp).resolve()
    env={**os.environ,"HOME":str(home)}
    # Keep stdin open; a daemon that tries to read a reusable bearer first
    # blocks and fails this test. The valid refusal has no output or side effect.
    p=subprocess.Popen([str(WS),"serve",str(ROOT),"--key-stdin"],env=env,
                       stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    try:
        assert p.wait(timeout=3)!=0
        assert not p.stdout.read()
        assert b"Resident transport held" in p.stderr.read()
        assert not (home/".local").exists()
    finally:
        if p.poll() is None:
            p.kill();p.wait()
        p.stdin.close()
    result=subprocess.run([str(WS),"local-query",str(ROOT),"sync"],env=env,capture_output=True,timeout=3)
    assert result.returncode!=0 and not result.stdout
    assert not (home/".local").exists()
print("Native direct serve and mutation query held without credential input.")
