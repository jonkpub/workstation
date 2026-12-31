"""Import unpaired build outputs without loading code from a plugin checkout."""
import argparse
import fcntl
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tempfile
import tomllib

sys.path.insert(0, str(Path(__file__).resolve().parent))
from workspace_pair import ROOT, identity, read, require

FILES = ("switchblade-sdk", "switchblade.toml", "switchblade-template.wasm")
# Review the service endpoint, capabilities and command names before changing this.
MANIFEST = "e72436d79ab24ccd1946e5af6b845f5116a9abd141c377fe539a815429bc9cbb"


def snapshot(folder, *, installed=False):
    info = identity(folder)
    require(stat.S_ISDIR(info[2]), folder)
    if installed:
        require(set(os.listdir(folder)) == set(FILES), "unexpected files in local template")
    result = {name: read(folder / name)[1] for name in FILES}
    receipt, manifest, wasm = (result[name] for name in FILES)
    match = re.fullmatch(rb"(v[0-9]+\.[0-9]+\.[0-9]+) [0-9a-f]{40} ([0-9a-f]{64})\n", receipt)
    require(match and hashlib.sha256(wasm).hexdigest().encode() == match[2], "SDK receipt")
    require(hashlib.sha256(manifest).hexdigest() == MANIFEST, "unreviewed extension manifest")
    require(not tomllib.loads(manifest.decode())["capabilities"].get("http"),
            "resident HTTP capability held")
    require(wasm.startswith(b"\0asm\1\0\0\0") and b"DOTFILES_LOCAL_KEY_V1" not in wasm
            and b"127.0.0.1:47651" not in wasm and b"X-Workspace-Key" not in wasm, "expected a static no-HTTP WebAssembly template")
    require(identity(folder) == info, folder)
    return result


def install(source, replace):
    require(source.is_absolute() and source == source.resolve(), "use a canonical absolute build path")
    data = snapshot(source)
    build = ROOT / ".build"
    build.mkdir(mode=0o700, exist_ok=True)
    identity(build)
    target = build / "switchblade"
    lock = os.open(build, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        previous = None
        if target.exists() or target.is_symlink():
            previous = snapshot(target, installed=True)
            if data == previous:
                print("This template is already imported.")
                return
            require(replace, "different existing template; inspect it and use --replace to retain a backup")
        with tempfile.TemporaryDirectory(dir=build, prefix="import-") as tmp:
            stage = Path(tmp) / "template"
            stage.mkdir(mode=0o700)
            for name, payload in data.items():
                with (stage / name).open("xb") as output:
                    output.write(payload)
            require(snapshot(stage, installed=True) == data, "incomplete import")
            if previous:
                require(snapshot(target, installed=True) == previous, "template changed")
                backup = build / ("switchblade.previous-" + secrets.token_hex(8))
                target.rename(backup)
                print("Retained previous template:", backup)
            try:
                stage.rename(target)
            except OSError:
                if previous and not target.exists() and not target.is_symlink():
                    backup.rename(target)
                raise
    finally:
        os.close(lock)
    print("Imported static no-HTTP template for offline review; managed installation and launch remain held.")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="trusted workstation-switchblade .build directory")
    parser.add_argument("--replace", action="store_true", help="retain the previous template before changing it")
    args = parser.parse_args()
    try:
        install(args.source, args.replace)
    except (RuntimeError, ValueError, OSError) as exc:
        sys.exit(f"Import refused: {exc}")
