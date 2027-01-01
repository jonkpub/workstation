"""Package a clean CI build, or verify an extracted package before linking."""
import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import stat
import struct
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / ".build"
RECEIPT = BUILD / "release.json"
HOSTS = {("Darwin", "arm64"): "macos-arm64", ("Linux", "x86_64"): "linux-x86_64",
         ("Linux", "aarch64"): "linux-arm64", ("Linux", "arm64"): "linux-arm64"}
TARGET = HOSTS.get((platform.system(), platform.machine()))
PRODUCT = "workstation"
PROGRAMS = ["workstation", "workspace-file-io", "workspace-notes", "search-tags",
            "search-watch", "workspace-appsearch"]
EXTRA = []
if TARGET == "macos-arm64":
    PROGRAMS += ["search-extract", "workspace-cloud-index", "workspace-transitions",
                 "workspace-drive", "workspace-assertion", "workspace-resources.dylib",
                 "Workspace Files.app/Contents/MacOS/workspace-window"]
    EXTRA.append("Workspace Files.app/Contents/Info.plist")
else:
    PROGRAMS += ["workspace-display", "workspace-reveal"]


def read(path, executable=False):
    s = path.lstat()
    if (path.resolve() != path or not stat.S_ISREG(s.st_mode) or s.st_nlink != 1
            or s.st_uid != os.getuid() or s.st_mode & 0o7022 or s.st_size > 128 * 1024 * 1024
            or (executable and not s.st_mode & 0o100)):
        raise ValueError(f"Unsafe package file: {path.name}")
    return path.read_bytes()


def minimum(data, name):
    if TARGET == "macos-arm64":
        kind = 6 if name == "workspace-resources.dylib" else 2  # MH_DYLIB / MH_EXECUTE
        if (not data.startswith(b"\xcf\xfa\xed\xfe\x0c\0\0\x01")
                or int.from_bytes(data[12:16], "little") != kind):
            raise ValueError(f"Expected Apple Silicon Mach-O: {name}")
        offset = 32
        for _ in range(struct.unpack_from("<I", data, 16)[0]):
            cmd, size = struct.unpack_from("<II", data, offset)
            if size < 8 or offset + size > len(data):
                break
            if cmd == 0x32:  # LC_BUILD_VERSION
                system, version = struct.unpack_from("<II", data, offset + 8)
                if system == 1:
                    return version >> 16, (version >> 8) & 255, version & 255
                break
            offset += size
        raise ValueError(f"Missing macOS deployment target: {name}")
    machine = 183 if TARGET == "linux-arm64" else 62
    if (not data.startswith(b"\x7fELF\x02\x01") or int.from_bytes(data[18:20], "little") != machine
            or int.from_bytes(data[16:18], "little") not in (2, 3)):
        raise ValueError(f"Wrong Linux executable format: {name}")
    versions = re.findall(rb"\bGLIBC_(\d+)\.(\d+)(?:\.(\d+))?\0", data)
    if not versions:
        raise ValueError(f"Missing glibc versions: {name}")
    return max(tuple(int(v or 0) for v in parts) for parts in versions)


def inspect(commit):
    if not TARGET or not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("Unsupported target or invalid source revision")
    # Only validate directories inside the extracted package. The caller
    # must first authenticate the entire archive, including these scripts.
    for folder in {BUILD, *((BUILD / name).parent for name in PROGRAMS + EXTRA)}:
        while folder != BUILD.parent:
            entry = folder.lstat()
            if (not stat.S_ISDIR(entry.st_mode) or entry.st_uid != os.getuid()
                    or entry.st_mode & 0o022):
                raise ValueError(f"Unsafe build directory: {folder.name}")
            folder = folder.parent
    files = {name: read(BUILD / name, name in PROGRAMS) for name in PROGRAMS + EXTRA}
    required = max(minimum(files[name], name) for name in PROGRAMS)
    if TARGET == "macos-arm64":
        version = platform.mac_ver()[0]
    else:
        runtime = os.confstr("CS_GNU_LIBC_VERSION") or ""
        if not runtime.startswith("glibc "):
            raise ValueError("Linux packages require glibc")
        version = runtime.removeprefix("glibc ")
    if tuple(map(int, version.split("."))) + (0,) < required:
        label = "macOS" if TARGET == "macos-arm64" else "glibc"
        raise ValueError(f"Requires {label} {'.'.join(map(str, required))} or newer")
    hashes = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    return files, {"product": PRODUCT, "commit": commit, "target": TARGET,
                   "minimum": ".".join(map(str, required)), "sha256": hashes}


def write_archive(destination, notices):
    # The runner uses a fresh checkout. Never include a working tree, a
    # compiler cache, service state, pairing material or unlisted outputs.
    def git(*args):
        return subprocess.check_output(["git", "-C", ROOT, *args])

    if git("status", "--porcelain", "-uall"):
        raise ValueError("Package from a clean checkout")
    commit = git("rev-parse", "HEAD").decode().strip()
    files, receipt = inspect(commit)
    files["release.json"] = (json.dumps(receipt, indent=2, sort_keys=True) + "\n").encode()
    for name in ("LICENSE", "THIRD-PARTY-NOTICES.md", "UNICODE-LICENSE.txt"):
        files["blood-notices/" + name] = read(notices.resolve() / name)
    stamp = int(git("show", "-s", "--format=%ct", commit))
    root = f"{PRODUCT}-{TARGET}-{commit[:12]}"
    path = destination / (root + ".tar.gz")
    sources = git("archive", "--format=tar", commit)
    destination.mkdir(mode=0o700)
    with (path.open("xb") as stream, gzip.GzipFile(filename="", mode="wb", fileobj=stream, mtime=0) as gz,
          tarfile.open(fileobj=gz, mode="w") as out, tarfile.open(fileobj=io.BytesIO(sources)) as src):
        for item in src:
            if item.isdir():
                continue
            if not item.isfile() or item.name.startswith(".build/"):
                raise ValueError(f"Unexpected tracked file: {item.name}")
            content = src.extractfile(item).read()
            item.pax_headers = {}
            item.name = root + "/" + item.name
            item.mode = 0o755 if item.mode & 0o111 else 0o644
            out.addfile(item, io.BytesIO(content))
        for name, data in files.items():
            info = tarfile.TarInfo(f"{root}/.build/{name}")
            info.mode = 0o755 if name in PROGRAMS else 0o644
            info.size, info.mtime = len(data), stamp
            out.addfile(info, io.BytesIO(data))
    line = f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
    path.with_suffix(".gz.sha256").write_text(line)
    print(line, end="")


def verify():
    # Check only the fixed names above. A receipt is an integrity check;
    # the archive itself must be obtained from a trusted build.
    receipt = json.loads(read(RECEIPT))
    if not isinstance(receipt, dict) or receipt.get("target") != TARGET:
        raise ValueError(f"Expected a {TARGET} package")
    _, expected = inspect(receipt.get("commit", ""))
    if receipt != expected:
        raise ValueError("Prebuilt file mismatch; unpack a clean verified archive")
    print(f"Verified {PRODUCT} {TARGET} at {receipt['commit']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--create", type=Path, nargs=2, metavar=("NEW_DIR", "BLOOD_LICENSE_DIR"))
    modes.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    try:
        if args.create:
            write_archive(*args.create)
        else:
            verify()
    except (OSError, ValueError, TypeError, RecursionError, struct.error) as exc:
        sys.exit(f"Package check failed: {exc}")
