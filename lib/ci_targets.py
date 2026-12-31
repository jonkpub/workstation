"""Select PR runners. An unknown path or unavailable diff needs every target."""
import json
import os
import subprocess

LINUX, MAC = "ubuntu-24.04", "macos-15"
ALL = [LINUX, "ubuntu-24.04-arm", MAC]
PLATFORM = {
    "native/workspace-display.c": LINUX,
    "native/workspace-reveal.c": LINUX,
    "native/search-extract.m": MAC,
    "native/workspace-assertion.c": MAC,
    "native/workspace-cloud-index.c": MAC,
    "native/workspace-drive.c": MAC,
    "native/workspace-transitions.c": MAC,
    "native/workspace-window.m": MAC,
}


def runners(event, paths):
    if event != "pull_request" or not paths:
        return ALL
    selected = set()
    for path in paths:
        if path in {"README.md", "NOTICE.md", "LICENSE", "AGENTS.md"} or (
                path.startswith("docs/") and path.endswith(".md")):
            continue
        if path not in PLATFORM:
            return ALL
        selected.add(PLATFORM[path])
    return ALL if len(selected) > 1 else sorted(selected)


if __name__ == "__main__":
    # The PR checkout is GitHub's trial merge. Compare to its first parent.
    # Treat a rename as a delete and an add so both sides count.
    event = os.getenv("GITHUB_EVENT_NAME")
    paths = []
    if event == "pull_request":
        diff = subprocess.run(["git", "diff", "--no-renames", "--name-only", "-z", "HEAD^1", "HEAD"],
                              capture_output=True)
        if not diff.returncode:
            paths = [os.fsdecode(p) for p in diff.stdout.split(b"\0") if p]
    print("os=" + json.dumps(runners(event, paths)))
