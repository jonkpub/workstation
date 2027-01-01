"""Build host adapters independently. The Blood compiler owns the core cache."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(".build")
CONTENTS = OUT / "Workspace Files.app" / "Contents"
PLIST = CONTENTS / "Info.plist"
MAC = sys.platform == "darwin"
CC = os.environ.get("CC", "cc")


def output(*command):
    return subprocess.check_output(command, text=True).strip()


def recipes(args):
    """One source and one command for each helper available on this host."""
    common = ["-O2", "-Wall", "-Wextra"]
    commands = {}

    def add(name, *flags, cc=CC, suffix="c"):
        commands[name] = [cc, *common, *flags, f"native/{name}.{suffix}"]

    objc = ["-x", "objective-c"]
    add("workspace-file-io", *(objc + ["-framework", "Foundation"] if MAC else []))
    add("workspace-notes")
    add("search-watch", "-std=c11", "-Werror",
        *(["-framework", "CoreServices", "-framework", "CoreFoundation"] if MAC else []))
    add("search-tags", "-std=c11", "-Werror", *(["-framework", "CoreFoundation"] if MAC else []))
    if MAC:
        commands["workspace-resources.dylib"] = [
            CC, *common, "-Werror", "-dynamiclib", "-Wl,-install_name,@rpath/workspace-resources.dylib",
            "native/workspace-resources.c"]
        add("workspace-cloud-index")
        add("workspace-transitions")
        add("workspace-drive", "-framework", "DiskArbitration", "-framework", "IOKit",
            "-framework", "CoreFoundation")
        add("workspace-appsearch", *objc, "-fobjc-arc", "-framework", "AppKit")
        add("workspace-assertion", *objc, "-framework", "IOKit", "-framework", "CoreFoundation",
            "-framework", "CoreGraphics", "-framework", "CoreAudio", "-framework", "AppKit")
        add("search-extract", "-fobjc-arc", "-Werror", "-framework", "Foundation",
            "-framework", "CoreGraphics", "-framework", "PDFKit", "-framework", "ImageIO",
            "-framework", "Vision", cc="/usr/bin/clang", suffix="m")
        if "workspace-window" in args.names:
            add("workspace-window", "-fobjc-arc", "-Werror", "-framework", "Cocoa",
                "-framework", "Quartz", cc="/usr/bin/clang", suffix="m")
    elif shutil.which("pkg-config") and not subprocess.call(["pkg-config", "--exists", "gio-unix-2.0"]):
        for name in ("workspace-display", "workspace-reveal", "workspace-appsearch"):
            pkg = "gio-2.0" if name == "workspace-appsearch" else "gio-unix-2.0"
            # Keep libraries after the source for linkers using --as-needed.
            add(name)
            commands[name].extend(shlex.split(output("pkg-config", "--cflags", "--libs", pkg)))
    return commands


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def binary(name):
    if name == "workspace-window":
        return CONTENTS / "MacOS" / name
    return OUT / name


def check_dir(path):
    if path.is_symlink() or (path.exists() and (
            not path.is_dir() or path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o022)):
        raise SystemExit(f"Unsafe build directory: {path}")


def window_info():
    for directory in [CONTENTS.parent, CONTENTS, CONTENTS / "MacOS"]:
        check_dir(directory)
    safe(PLIST)
    return plistlib.dumps({
        "CFBundleExecutable": "workspace-window", "CFBundleIdentifier": "local.workstation.files-window",
        "CFBundleName": "Workspace Files", "CFBundlePackageType": "APPL",
        "CFBundleVersion": "1", "NSHighResolutionCapable": True,
    })


def compiler_id(command):
    compiler = shutil.which(command)
    if not compiler:
        raise SystemExit(f"Missing compiler: {command}")
    path = Path(compiler).resolve()
    st = path.stat()
    return [str(path), st.st_size, st.st_mtime_ns, st.st_ctime_ns, output(command, "--version")]


def local_headers():
    # Only read headers from the project's source directories. Receipt data
    # can select a digest from this map, never a file to open.
    headers = {}
    for directory in (Path("native"), Path("core")):
        for path in directory.iterdir():
            if path.suffix in {".h", ".inc"}:
                if path.is_symlink() or not path.is_file():
                    raise SystemExit(f"Unsafe header: {path}")
                headers[str(path)] = digest(path)
    return headers


def dependencies(depfile, source, headers):
    # GCC and Clang record transitive includes, including conditional ones.
    # SDK metadata and Linux package versions are part of the host key.
    line = depfile.read_text().replace("\\\n", " ")
    paths = {os.path.relpath(p.replace("$$", "$")) for p in shlex.split(line)[1:]}
    local = {p for p in paths if not p.startswith("../")}
    if source not in local or local - {source} - headers.keys():
        raise SystemExit(f"Unexpected local compiler dependencies for {source}: {sorted(local)}")
    return sorted(local - {source})


def inputs(context, source_hash, headers, used):
    selected = [(name, headers.get(name)) for name in used]
    return hashlib.sha256(json.dumps([context, source_hash, sorted(headers), selected]).encode()).hexdigest()


def current(record, target, context, source_hash, headers):
    if not (isinstance(record, list) and len(record) == 3 and isinstance(record[2], list)
            and all(isinstance(p, str) and p in headers for p in record[2])):
        return False
    key, checksum, used = record
    return (target.is_file() and stat.S_IMODE(target.stat().st_mode) == 0o755
            and key == inputs(context, source_hash, headers, used) and checksum == digest(target))


def safe(path):
    if path.is_symlink():
        raise SystemExit(f"Refusing redirected build output: {path}")
    if path.exists():
        st = path.stat()
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.getuid():
            raise SystemExit(f"Refusing unsafe build output: {path}")


def build(args, selected):
    receipt = OUT / "adapters.json"
    safe(receipt)
    records = {}
    if (receipt.exists() and not receipt.stat().st_mode & 0o022
            and receipt.stat().st_size < 65536):
        try:
            previous = json.loads(receipt.read_bytes())
            if isinstance(previous, dict):
                records = previous
        except (ValueError, RecursionError):
            pass
    env = ["CPATH", "C_INCLUDE_PATH", "OBJC_INCLUDE_PATH", "LIBRARY_PATH", "SDKROOT",
           "MACOSX_DEPLOYMENT_TARGET", "DEVELOPER_DIR", "ARCHFLAGS", "COMPILER_PATH",
           "GCC_EXEC_PREFIX", "SOURCE_DATE_EPOCH"]
    host = [sys.platform, platform.machine(), platform.release(), digest(Path(__file__)),
            [os.getenv(name) for name in env]]
    if MAC:
        sdk = Path(output("xcrun", "--sdk", "macosx", "--show-sdk-path"))
        host.extend([str(sdk), digest(sdk / "SDKSettings.json")])
    plist = window_info() if "workspace-window" in selected else None
    update_info = plist and (not PLIST.exists() or PLIST.read_bytes() != plist
                             or PLIST.stat().st_mode & 0o7022)
    headers = local_headers()
    compilers = {}
    pending = {}
    for name, command in selected.items():
        target = binary(name)
        safe(target)
        cc = command[0]
        if cc not in compilers:
            compilers[cc] = compiler_id(cc)
        context = [host, command, compilers[cc]]
        if not MAC and name in ("workspace-display", "workspace-reveal", "workspace-appsearch"):
            context.append(output("pkg-config", "--modversion", "gio-2.0"))
        source = next(a for a in command if a.startswith("native/"))
        source_hash = digest(Path(source))
        if not args.force and current(records.get(name), target, context, source_hash, headers):
            continue
        pending[name] = command, context, source, source_hash
    print(f"Native: {len(pending)} to build, {len(selected) - len(pending)} current", flush=True)
    if update_info:
        print("UPDATE", PLIST)
    if args.plan or not (pending or update_info):
        for name in pending:
            print("BUILD", name)
        return
    with tempfile.TemporaryDirectory(prefix="adapters.", dir=OUT) as directory:
        stage = Path(directory)
        for name, (command, context, source, source_hash) in pending.items():
            print("BUILD", name, flush=True)
            depfile = stage / "includes.d"
            subprocess.run([*command, "-MMD", "-MF", depfile, "-MT", "adapter",
                            "-o", stage / name], check=True)
            used = dependencies(depfile, source, headers)
            depfile.unlink()
            (stage / name).chmod(0o755)
            key = inputs(context, source_hash, headers, used)
            records[name] = [key, digest(stage / name), used]
        # Do not replace a working set if a compile failed or its inputs changed.
        if (headers != local_headers() or any(compiler_id(c) != val for c, val in compilers.items())
                or host[3] != digest(Path(__file__))):
            raise SystemExit("Build inputs changed. Retry.")
        for name, (_, _, source, source_hash) in pending.items():
            if digest(Path(source)) != source_hash:
                raise SystemExit(f"Inputs changed during build: {name}. Retry.")
            safe(binary(name))
        if plist:
            window_info()
            (CONTENTS / "MacOS").mkdir(parents=True, exist_ok=True)
        if update_info:
            (stage / PLIST.name).write_bytes(plist)
            subprocess.run(["/usr/bin/plutil", "-lint", "-s", stage / PLIST.name], check=True)
        safe(receipt)
        (stage / receipt.name).write_text(json.dumps(records, sort_keys=True) + "\n")
        for name in pending:
            os.replace(stage / name, binary(name))
        if update_info:
            os.replace(stage / PLIST.name, PLIST)
        if pending:
            os.replace(stage / receipt.name, receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", action="store_true", help="list stale adapters without writing")
    parser.add_argument("--force", action="store_true", help="ignore local receipts")
    parser.add_argument("names", nargs="*", help="limit the build to these adapters")
    args = parser.parse_args()
    os.chdir(ROOT)
    check_dir(OUT)
    commands = recipes(args)
    if not MAC and (not args.names or "search-extract" in args.names):
        for utility in ("pdftotext", "pdftoppm", "tesseract"):
            if not shutil.which(utility):
                print(f"Optional extraction tool missing: {utility}")
        if args.names:
            args.names.remove("search-extract")
            if not args.names:
                return
    if set(args.names) - commands.keys():
        parser.error("unknown or unavailable adapter")
    selected = {n: commands[n] for n in args.names} if args.names else commands
    if args.plan:
        return build(args, selected)
    OUT.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(OUT, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        build(args, selected)
    finally:
        os.close(fd)


if __name__ == "__main__":
    main()
