"""Check the complete command list before linking; never replace a local file."""
import os
from pathlib import Path
import stat
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
from private_files import directory


def current(fd, source):
    if fd is None:
        return False
    try:
        info = os.stat(source.name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    if not stat.S_ISLNK(info.st_mode) or os.readlink(source.name, dir_fd=fd) != str(source):
        raise ValueError(f"Refusing to replace {Path.home() / '.local/bin' / source.name}")
    return True


def change(action, paths):
    home = Path.home()
    if home == Path("/") or not home.is_absolute() or home.resolve(strict=True) != home:
        raise ValueError("Expected a canonical non-root HOME")
    target = home / ".local/bin"
    sources = [ROOT / p for p in paths]
    if not paths or any(s.parent not in (ROOT / "bin", ROOT / ".build/blood-bin") for s in sources):
        raise ValueError("Invalid command list")
    remove = action.startswith("unlink")
    apply = action in {"link", "unlink"}
    with directory(str(target), missing=True) as fd:
        planned = [source for source in sources if current(fd, source) == remove]
    if not apply:
        for source in planned:
            print(f"{'Unlink' if remove else 'Link'} {target / source.name} -> {source}")
        return
    if not planned:
        return
    if not remove:
        for source in sources:
            if source.resolve() != source or not source.is_file() or not os.access(source, os.X_OK):
                raise ValueError(f"Missing or redirected command: {source}")
    with directory(str(target), create=not remove) as fd:
        changed = []
        try:
            for source in planned:
                if current(fd, source) != remove:
                    raise ValueError("Destination changed during installation")
                if remove:
                    os.unlink(source.name, dir_fd=fd)
                else:
                    os.symlink(str(source), source.name, dir_fd=fd)
                changed.append(source)
        except BaseException:
            for source in reversed(changed):
                try:
                    if current(fd, source) != remove:
                        if remove:
                            os.symlink(str(source), source.name, dir_fd=fd)
                        else:
                            os.unlink(source.name, dir_fd=fd)
                except (OSError, ValueError) as exc:
                    print(f"Rollback preserved {source.name}: {exc}", file=sys.stderr)
            raise


if __name__ == "__main__":
    if len(sys.argv) < 3 or sys.argv[1] not in ("preview", "link", "unlink-preview", "unlink"):
        sys.exit(2)
    try:
        change(sys.argv[1], sys.argv[2:])
    except (OSError, ValueError) as error:
        sys.exit(str(error))
