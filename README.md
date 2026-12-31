# Workstation

A terminal and local desktop service for project updates, scoped search, file operations and power controls. The `workspace` CLI runs on its own. [Switchblade](https://github.com/jonkpub/workstation-switchblade) adds the Apps, Review and System panels. [Blood toolchain](https://github.com/jonkpub/blood-toolchain) adds compiler reports and optional command-line utilities.

Have a trusted [native package](docs/dev-stack.md#use-a-native-package)? Run `bin/workspace setup --prebuilt` in the extracted directory to preview installation without a compiler.

## Install the CLI

Use an ordinary user account on Apple Silicon macOS or glibc Linux (x86-64 or ARM64). Install Git, Bash, Zsh, Python 3.11+, Perl, curl, tar, Clang 16+ with a C toolchain, and the `sqlite3` CLI with FTS5. Use Xcode Command Line Tools on macOS. For Linux desktop integration install `pkg-config`, GLib/GIO development files and D-Bus. See [build options](docs/dev-stack.md#build) for additional dependencies.

```sh
git clone https://github.com/jonkpub/workstation.git
cd workstation
bin/workspace setup --host
bin/workspace setup --host --apply
export PATH="$HOME/.local/bin:$PATH"
workspace health --text
workspace configs
dev-stack doctor --json
```

Preview is the default. `--host` uses Blood 0.0.28 on PATH or extracts a checksum-verified release for the build. `bash bootstrap.sh --apply` is a shortcut. To build without linking, run `bin/build-core` with the pinned compiler, or `bin/build-core --fetch`.

Setup links six commands in `~/.local/bin` to this checkout. Keep it in place. It leaves shell profiles, Git settings, user services, app installations, indexing and schedules alone. A conflicting link or file stops setup before building. Repeating setup checks for changed inputs. `workspace setup --unlink` previews removal of its command links; `--apply` removes only links to this checkout.

## After an edit

- Shell scripts and configuration run directly. Test the changed command in an isolated home.
- For a Blood change, run `bin/build-core` with the pinned compiler. It uses Blood's incremental checks, tests and build.
- For C or Objective-C, run `bin/build-desktop-adapters --plan`, then `bin/build-desktop-adapters`. To limit both commands to one helper, append its name, for example `workspace-notes`. Use `bin/build-workspace-window` separately for the macOS window.
- Extension changes go in [workstation-switchblade](https://github.com/jonkpub/workstation-switchblade). Import the unpaired export with `workspace switchblade --import /absolute/path/to/export`.

See [build reuse and native packages](docs/dev-stack.md#build-reuse) for invalidation, recovery and installing on another machine.

## Choose integrations

| Goal | Start here |
| --- | --- |
| Check local health, file operations or sleep assertions | `workspace health --text`, `workspace files --text`, `workspace power --text` |
| Review project activity | `workspace updates` and `dev-stack projects`. Read [project enrollment](docs/dev-stack.md#monitor-projects) before opting into `workspace sync` or a daily job. |
| Add search | `workspace search status` shows grants. Start with a synthetic directory. Content, document, OCR, tag and watcher permissions are separate. |
| Inspect optional settings | `workspace configs --json`. A linked [dotfiles](https://github.com/jonkpub/dotfiles) profile at `~/dotfiles` adds its settings. `refresh-system-map --check` previews a private local report. |
| Add launcher panels | Build [workstation-switchblade](https://github.com/jonkpub/workstation-switchblade), then follow [pairing](docs/dev-stack.md#managed-launcher). |
| Configure optional apps | `workspace apps` previews available actions. Review licenses and permissions before applying a selection. |

**Existing installations:** back up the old checkout and private state first. The service label, storage formats, loopback endpoint and extension ID remain compatible. Keep the original service, key, installed plugin and settings together. Check `workspace service --check` before any change. A service or timer still pointing at another checkout must be reviewed and retired with that checkout's matching command before switching. For recovery, restore the old checkout, matching service unit, launcher and plugin as one set. Never publish credentials, paired modules or private reports.

The desktop features are optional. Keep Finder, Spotlight and existing power tools enabled during evaluation. The [acceptance checklist](docs/desktop-parity.md) includes real hardware, accessibility, seven days of representative use and rollback. macOS holds project Git child scans and some file operations until they can avoid cloud hydration. [Storage diagnostics](docs/storage-layout.md) are read-only.

## Verify changes

Use a disposable local account or an isolated test HOME with a short, canonical temporary directory. No live projects or service keys are needed.

```sh
bin/with-blood bash -euc '
  bin/build-core
  (cd core && blood lint)
  python3 -I tests/reveal-service.py --isolated
'
python3 -m unittest discover -s environments
for suite in tests/*.zsh; do zsh "$suite" || exit 1; done
```

See the [operator guide](docs/dev-stack.md), [Bleed setup](docs/bleed.md) and [license notes](NOTICE.md). Original source is [MIT licensed](LICENSE).
