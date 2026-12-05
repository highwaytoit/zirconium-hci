# Zirconium HCI upstream synchronization

Zirconium upstream updates are proposed in a pull request, **never merged automatically**.
Merging to `main` remains manual, and only that merge triggers the existing HCI build.

## Ownership policy

- **HCI-owned (never imported from upstream):** `.github/`, `README.md`,
  `renovate.json`, `cosign.pub` (HCI signing identity),
  `build-scripts/hci-*`, `hci-*.conf` / `99-hci*.conf` snippets, and
  `mkosi.extra/usr/lib/systemd/system-preset/00-hci.preset`.
- **Upstream-managed:** the remaining Zirconium files, including shared
  mkosi profiles, package sources, build scripts, and the Lonicera gitlink.
- **Branch-tip submodules:** the `assets` and
  `mkosi.extra/usr/share/zirconium/zdots` gitlinks are excluded from the general
  upstream patch. The dedicated updater alone advances them to their configured
  branches, defaulting to each repository's HEAD when no branch is configured.
- **Shared changes:** default to three-way patch application. A specialized
  resolver may combine diverging `Packages=` lists **only** if the entire
  surrounding mkosi configuration is identical in the three versions.
  HCI-added packages remain added, HCI-removed packages remain removed.
  The same strict three-way rule applies to the single-line DNF `exclude=` list
  in `mkosi.sandbox/etc/dnf/dnf.conf`. HCI's `PackageKit-glib` removal from
  that list preserves Simple Scan support; unrelated upstream list changes
  are accepted. Other DNF settings, ambiguous syntax and unsupported paths
  are refused. Every other conflict requires manual review.
  A patch application error without actual unmerged index entries stops the
  sync. Git's recorded conflict resolutions are disabled for the upstream patch.

The `00-hci.preset` file enables HCI-specific Gaze, CUPS, and NordVPN
services without modifying the upstream-owned `01-zirconium.preset`.
Its `00-` prefix takes precedence if upstream later introduces a
preset for one of those units. Upstream changes to other services remain
independent. The preset file is excluded from upstream sync.

`mkosi.conf.d/fedora/mkosi.conf.d/hci-packages.conf` holds the 35 HCI package
additions formerly listed in the shared `zirconium.conf`. The Fedora scope is
unchanged, and mkosi adds the two `Packages=` lists. The shared list still
omits `hyfetch`, `nautilus`, and `nautilus-python`. The base-desktop profile's
`99-hci-desktop.conf` supplies `gvfs-afc` separately from upstream's profile
package list.

The Fastfetch configuration lives in `/usr/share/factory/etc/xdg/fastfetch/config.jsonc`
and tmpfiles exposes it at `/etc/xdg/fastfetch/config.jsonc`. A symlink at the
old image path keeps existing zdots user links working.

## Testing and publishing

Pushing changes to the existing `upstream-sync` branch runs a **read-only** dry run
against current upstream and the managed submodules. The Lonicera live-ISO
submodule is checked out at the exact upstream gitlink over HTTPS when the
pin changes and during dry runs. The tests exercise diverging gitlinks,
conflict handling, and the dry-run publication boundary with local repositories.
The workflow also checks package choices, desktop integration, local service
presets, the signing key, and workflow ownership.
It cannot push, create PRs or publish an image.
The upstream Anaconda `interactive-defaults.ks.tmpl` is kept byte-for-byte;
only its trailing blank-line check is relaxed. Other whitespace checks remain.

The production sync runs once daily or on manual dispatch. It proposes a
single `upstream-sync` PR and never auto-merges. If any unexpected conflict
arises, it refuses to push partial updates. The accepted-upstream SHA marker
advances only after a proposed sync PR is manually merged to `main`.
