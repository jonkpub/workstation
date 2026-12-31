"""Metadata-only diagnostics for retired resident credentials.

The legacy bearer transport is held. No credential bytes may be read,
created, returned or paired by this helper. Explicit metadata diagnostics
check private descriptors without interpreting their contents.
"""
import os
from pathlib import Path
import stat
import sys

sys.dont_write_bytecode = True
sys.path.insert(0,str(Path(__file__).resolve().parent))
import private_files as private


def diagnostic_guard():
    # Apple public XNU sys/resource.h: MATERIALIZE_DATALESS_FILES=3,
    # PROCESS=0, OFF=1. Match the native workstation policy and do not
    # inspect a supplied path on Darwin if exact process readback fails.
    if sys.platform == "darwin":
        import ctypes
        lib=ctypes.CDLL(None,use_errno=True)
        set_policy=lib.setiopolicy_np
        get_policy=lib.getiopolicy_np
        set_policy.argtypes=(ctypes.c_int,ctypes.c_int,ctypes.c_int)
        get_policy.argtypes=(ctypes.c_int,ctypes.c_int)
        set_policy.restype=get_policy.restype=ctypes.c_int
        if set_policy(3,0,1)!=0 or get_policy(3,0)!=1:
            raise ValueError("no verified no-hydration process policy")
    elif sys.platform != "linux":
        raise ValueError("unsupported diagnostic platform")


def private_directory(fd):
    private.verify_dir(fd,destination=True)
    if os.fstat(fd).st_mode & 0o077:
        raise ValueError("service directory is not owner-private")


def key_metadata(parent,name):
    with private.regular(parent,name) as fd:
        st=os.fstat(fd)
        if stat.S_IMODE(st.st_mode)!=0o600 or st.st_size!=64:
            raise ValueError("service key is not owner-private or has wrong size")
        private.unchanged(fd,parent,name)
        # No os.read, file content validation, or output.


def main():
    if len(sys.argv)>1 and sys.argv[1] in ("--read","--create","--pair"):
        sys.exit("Resident transport held: legacy credential access disabled.")
    if len(sys.argv)!=3 or sys.argv[1] not in ("--metadata","--directory"):
        return 2
    diagnostic_guard()
    mode,path=sys.argv[1:]
    if mode=="--directory":
        with private.directory(path) as fd:
            private_directory(fd)
        return 0
    parent,name=os.path.split(path)
    if name!="key":
        raise ValueError("unexpected service key filename")
    with private.directory(parent) as fd:
        private_directory(fd)
        key_metadata(fd,name)
    return 0


if __name__=="__main__":
    try:
        sys.exit(main())
    except (OSError,ValueError,AttributeError):
        sys.exit("Owner-private service metadata check failed.")
