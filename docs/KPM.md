# The KPM package

The Kindle side of InkDock is also published as a package for [KPM](https://kindlemodding.org/kindle-dev/kpm/), the Kindle Package
Manager from the Kindle Modding community. Installing it puts the Kindle client (`inkdock.sh`) in the Kindle's `inkdock/` folder and an
**InkDock** entry in the library, and keeps the client up to date through KPM.

The package does **not** pair the Kindle with a computer. Pairing still comes from the computer: run `python -m inkdock setup` there and
copy `dist/inkdock/` to the Kindle as in [INSTALL.md](INSTALL.md#2-copy-the-bundle-to-the-kindle). Until then, tapping InkDock shows a
short note on the screen instead of a dashboard.

## What it contains

| Path in the `.kpkg` | Source in this repository | Does |
|---|---|---|
| `manifest.json` | `kindle/kpm/manifest.json` | id `inkdock`, platforms `kindle5`, `kindlepw2`, `kindlehf` (firmware 5.x); the version is filled in from `inkdock/__init__.py` |
| `install.sh` | `kindle/kpm/install.sh` | copies the client to `/mnt/us/inkdock/inkdock.sh` (never over a newer one) and the scriptlet to `/mnt/us/documents/InkDock.sh` |
| `launch.sh` | `kindle/kpm/launch.sh` | `kpm launch inkdock`: starts the auto watcher, as the computer's `InkDock.sh` does |
| `uninstall.sh` | `kindle/kpm/uninstall.sh` | stops every dashboard, removes the client and scriptlet if they are still the packaged ones; keeps pairing files and logs. Does nothing on an upgrade |
| `scriptlets/InkDock.sh` | `kindle/kpm/scriptlets/InkDock.sh` | the library entry; runs `/var/local/kmc/bin/kpm launch inkdock` |
| `payload/inkdock.sh` | `kindle/inkdock/inkdock.sh` | the Kindle client |

Nothing is written outside `/mnt/us/inkdock` and `/mnt/us/documents`, and the root filesystem is never touched, as KPM's rules ask.

## Building it

```sh
bash scripts/make-kpkg.sh            # -> dist/kpm/inkdock_<version>_kindle5-kindlepw2-kindlehf.kpkg
```

It packs with KindleModding's `kpm-helper.py`, pinned to one commit (downloaded once into `.cache/kpm`;
needs Python 3.12+). The archive's owner is `root` and its time stamps are the last commit's, so one commit always builds the same bytes.

Every release does this by itself: pushing a `v*.*.*` tag runs `.github/workflows/release.yml`, which attaches the `.kpkg` and a
`SHA256SUMS` file to the GitHub release.

## Submitting it to the KindleModding repository

KPM ships with the [official KMC repository](https://github.com/KindleModding/repo) preloaded; the Kindle Modding guide says submitting
packages there is the normal route rather than running a repository of your own. For each release:

1. Download the `.kpkg` from the GitHub release and check it against `SHA256SUMS`.
2. Fork `KindleModding/repo` (it stores packages with Git LFS: `git lfs install` before cloning) and add the package with the helper:
   ```sh
   python kpm-helper.py repo add ./repo inkdock_<version>_kindle5-kindlepw2-kindlehf.kpkg
   ```
   This copies it to `packages/inkdock/artifacts/` and adds it to the repository's `manifest.json`.
3. Open a pull request with the release notes and a link to the GitHub release. The repository's own submission guide is still marked
   "TBA", so follow anything its maintainers ask for in the pull request or on the Kindle Modding Discord.
