"""Opt-in desktop smoke test against an installed Switchblade executable.

Use a private home, synthetic roots and a hidden development host. Only load
the current unpaired, no-HTTP guest template. Never use live settings.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import tomllib
import time

ROOT = Path(__file__).resolve().parents[1]
COMMANDS = {
    "files": ("Search Files", "cmd:search_files"),
    "screenshots": ("Search Screenshots", "cmd:search_screenshots"),
    "power": ("Keep Awake", "cmd:keep_awake"),
}


def main(host, tmp):
    base = tmp / "h"
    state = base / "s"
    sock = state / "control.sock"
    if len(os.fsencode(sock)) >= 103:
        raise RuntimeError("Use a shorter private TMPDIR")
    pack = state / "config/extensions/dotfiles"
    tree = base / "repo"
    sources = tree / ".build/switchblade"
    for path in (tree / "core", tree / "docs", base / "cache", base / "tmp",
                 tree / "lib", sources, pack, state / "cache", state / "share"):
        path.mkdir(parents=True, mode=0o700)
    env = dict(HOME=str(base), PATH="/usr/local/bin:/usr/bin:/bin", LANG="en_US.UTF-8",
               SWITCHBLADE_HOME=str(state), TMPDIR=str(base / "tmp"),
               XDG_CONFIG_HOME=str(base / ".config"), XDG_CACHE_HOME=str(base / "cache"),
               XDG_DATA_HOME=str(base / "share"))
    if sys.platform == "linux":
        for name in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
                     "XAUTHORITY", "WGPU_BACKEND", "VK_DRIVER_FILES"):
            if name in os.environ:
                env[name] = os.environ[name]
    original = ("# switchblade-overrides v2\nW\t1\nV\t0\nU\t0\nQ\t0\nCS\t0\n"
                "B\t0\nMN\t0\nCT\t0\nFS\t1\nK\tcmd+ctrl+alt+shift+9\n").encode()
    settings = state / "config/overrides.tsv"
    settings.write_bytes(original)
    # Give the synthetic user a nondefault order and a disabled extension
    # card. Pinning commands must leave both preferences alone.
    widgets = state / "config/widgets.tsv"
    order = [("sessions", True), ("summary", False), ("catalog", True),
             ("todos", True), ("apps", False), ("review", False)]
    layout = ("SWITCHBLADE_WIDGETS_V1\nPRICE\tAAPL\n" + "".join(
        f"SLOT\tplugin:dotfiles/{name}\t{int(enabled)}\n" for name, enabled in order
    )).encode()
    widgets.write_bytes(layout)
    script = tree / "lib/workspace-routing.py"
    shutil.copyfile(ROOT / "lib/workspace-routing.py", script)
    launcher = tree / "lib/workspace-launcher.py"
    shutil.copyfile(ROOT / "lib/workspace-launcher.py", launcher)
    shutil.copyfile(ROOT / "lib/workspace_pair.py", tree / "lib/workspace_pair.py")
    shutil.copyfile(ROOT / "lib/private_files.py", tree / "lib/private_files.py")
    # The resident transport is held. Verify the exact newly built static
    # guest receipt, no HTTP capability, no endpoint or reusable key marker.
    # Do not generate a key, pair a module, reserve a TCP port or launch a
    # legacy installed pack. Host routing still exercises the offline guest.
    manifest = (ROOT / ".build/switchblade/switchblade.toml").read_bytes()
    module = (ROOT / ".build/switchblade/switchblade-template.wasm").read_bytes()
    assert not tomllib.loads(manifest.decode())["capabilities"].get("http")
    assert b"127.0.0.1:47651" not in module and b"DOTFILES_LOCAL_KEY_V1" not in module
    tag, revision, original_digest = (ROOT / ".build/switchblade/switchblade-sdk").read_text().split()
    assert original_digest == hashlib.sha256(module).hexdigest()
    for location in (sources, pack):
        (location / "switchblade.toml").write_bytes(manifest)
    (pack / "plugin.wasm").write_bytes(module)
    token = secrets.token_hex(8)
    for i, parent in enumerate(["core", "docs", "cache", "core/.hidden", "docs/node_modules"]):
        folder = tree / parent
        folder.mkdir(mode=0o700, exist_ok=True)
        (folder / f"fixture{token}{i}.md").write_text("test\n")

    def route(*args, home=False):
        options = ["--home"] if home else ["--pin", *COMMANDS, "--hide-builtins"]
        result = subprocess.run([sys.executable, "-I", script, *options, *args], env=env, cwd=base,
                                timeout=10, capture_output=True)
        if result.returncode:
            raise RuntimeError("Routing operation refused: " + result.stderr.decode()[:120])
        return result.stdout

    def ctl(*args):
        p = subprocess.run([host, "ctl", "--socket", sock, *args], env=env, cwd=base,
                           capture_output=True, timeout=6, check=True)
        result = json.loads(p.stdout)
        assert result["ok"]
        return result["data"]

    def keys(query):
        return [v.get("key") for v in ctl("search", query)]

    def verify(edited, expected=order, saved=layout):
        # A Linux dev host can persist its last Quit action. Start each
        # direct-launch fixture with a fresh session, keeping its settings.
        (state / "dev-session.tsv").unlink(missing_ok=True)
        with (tmp / "host.log").open("wb") as log:
            app = subprocess.Popen([host, "--hidden", "--dev", "--socket", sock,
                                    "--root", tree / "core", "--root", tree / "docs",
                                    "--hotkey", "cmd+ctrl+alt+shift+9"], cwd=base, env=env,
                                   stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + 14
            while not sock.is_socket():
                assert app.poll() is None and time.monotonic() < deadline, "Host did not start"
                time.sleep(0.05)
            status = ctl("status")
            assert status["running"] and not status["visible"] and status["socket"] == str(sock)
            assert status["clipboard_count"] == 0
            assert status["files"] == 2, ("custom root count", status["files"])
            attempt = subprocess.run([sys.executable, "-I", launcher, host, "--start"],
                                     env=env, capture_output=True, timeout=8)
            assert attempt.returncode and b"Resident transport held" in attempt.stderr
            for slug, (title, builtin) in COMMANDS.items():
                assert "ext:dotfiles/" + slug in keys("Dotfiles " + slug.capitalize())
                supported = sys.platform == "darwin" or slug == "files"
                assert (builtin in keys(title)) == (supported and not edited), (
                    "built-in visibility", slug, edited)
            if edited:
                assert keys("")[:3] == ["ext:dotfiles/" + name for name in COMMANDS], "Missing root pins"
            ctl("mode", "widgets")
            menu = ctl("inspect")
            assert not menu.get("audit_warnings")
            rows = [e for e in menu["elements"] if e["ref"].startswith("row:")]
            assert [(e["key"], e["checked"]) for e in rows[:len(expected)]] == [
                ("widget:plugin:dotfiles/" + name, enabled) for name, enabled in expected
            ], "Widget order or enabled state changed"
            assert not ctl("status")["visible"]
            print("Verified two roots and", "three pins and hidden duplicates" if edited else "original commands")
            ctl("quit")
            assert app.wait(timeout=8) == 0
            assert widgets.read_bytes() == saved
        finally:
            if app.poll() is None:
                app.terminate()
                try:
                    app.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    app.kill()
                    app.wait()

    verify(False)
    baseline = settings.read_bytes()
    token = re.search(rb"^DIGEST ([a-f0-9]{64})$", route(), re.MULTILINE).group(1).decode()
    route("--apply", token, "--quit-confirmed")
    verify(True)
    route("--rollback", token, "--quit-confirmed")
    assert settings.read_bytes() == baseline
    home_token = re.search(rb"^DIGEST ([a-f0-9.]+)$", route(home=True), re.MULTILINE).group(1).decode()
    assert widgets.read_bytes() == layout
    route("--apply", home_token, "--quit-confirmed", home=True)
    verify(False, [("apps", True), ("review", True), ("summary", True),
                   ("sessions", True), ("catalog", True), ("todos", True)], widgets.read_bytes())
    route("--rollback", home_token, "--quit-confirmed", home=True)
    assert widgets.read_bytes() == layout and settings.read_bytes() == baseline
    verify(False)
    # The managed launcher also refuses after offline routing and rollback.
    attempt = subprocess.run([sys.executable, "-I", launcher, host, "--start"],
                             env=env, capture_output=True, timeout=8)
    assert attempt.returncode and b"Resident transport held" in attempt.stderr
    assert not (base / ".local/share/workstation/service/key").exists()
    assert widgets.read_bytes() == layout
    print("Real host routing, widget order and exact settings rollback passed")


if __name__ == "__main__":
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit("usage: python3 -I tests/launcher-routing.py ABSOLUTE_HOST_EXECUTABLE")
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as directory:
        main(Path(sys.argv[1]).resolve(strict=True), Path(directory).resolve())
