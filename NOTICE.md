# Source and dependencies

The original CLI, service, adapters and tests were separated from
[jonkpub/dotfiles](https://github.com/jonkpub/dotfiles/tree/8e972ed7a0df365ea6b6d3de6f0eae21ab5a288e).
Their terms are in [LICENSE](LICENSE).

Builds use [Blood](https://github.com/anomalyco/blood), the platform C toolchain
and optionally [Thorn](https://github.com/anomalyco/thorn). Linux desktop helpers
may link to GLib/GIO. The optional `dotfiles-route` adapter uses Netwatch and Tokio;
[its lockfile](integrations/netwatch/Cargo.lock) lists the resolved dependencies.
Check their respective licenses when redistributing binaries.

The app catalog contains references and install checks. Installed applications,
SDKs and external services have their own terms. Transfuse requires separate
eligibility review and acceptance. No third-party application or compiler binary
is included in this source distribution.
