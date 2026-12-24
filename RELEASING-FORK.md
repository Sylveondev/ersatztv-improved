# Releasing ersatztv-improved

Releases are built by `.github/workflows/fork-release.yml`. It needs no secrets beyond the
built-in `GITHUB_TOKEN`.

## Make a release

1. Make sure `CHANGELOG.md` → `## [Unreleased]` describes what's new (it becomes the release notes).
2. GitHub → **Actions** → **Fork Release** → **Run workflow** on `main`, and enter a version such
   as `26.17.0-improved.1` (upstream version it's based on, then `-improved.N`).
   Pushing a tag like `v26.17.0-improved.1` starts the same workflow.

   The upstream **Release** workflow also works: on this fork it hands off to Fork Release. Enter
   `v26.17.0` and it picks the next free `v26.17.0-improved.N`, or enter the full fork tag.

The workflow then:

| Job | What it does |
|---|---|
| Build & test | Builds the solution and runs the test suite; nothing is published if this fails |
| Create draft release | Tags the commit and creates a draft release with notes from `[Unreleased]` |
| Build Artifacts | Linux x64 / musl-x64 / arm64 `.tar.gz`, Windows `.zip` (macOS `.dmg` only with `FORK_BUILD_MAC`) |
| Build images | Multi-arch Docker image `ghcr.io/sylveondev/ersatztv-improved:<tag>` and `:latest` |
| Publish release | Checks all six files are attached, then publishes the release as latest |

A failed run leaves a draft; running it again with the same version replaces the draft.

macOS packages are skipped: GitHub often never gives this repository a `macos-26` runner, and a
build that waits for one fails the whole release. To build them anyway, add a repository variable
`FORK_BUILD_MAC` = `true` (Settings → Secrets and variables → Actions → Variables).

The macOS and Windows builds are unsigned unless the Apple / Azure signing secrets are added to
the repository. Unsigned Windows builds show a SmartScreen warning, and unsigned macOS apps
must be allowed under System Settings → Privacy & Security.

The first image push creates a **private** package. To pull without logging in, open the package
under your GitHub profile → **Packages** → `ersatztv-improved` → **Package settings** and set its
visibility to public (or run `docker login ghcr.io` on the server).

## Run it on Ubuntu

Docker (same layout as upstream; config in `/config`, web UI on port 8409):

```
docker run -d --name ersatztv --restart unless-stopped \
  -p 8409:8409 \
  -v /srv/ersatztv/config:/config \
  -v /mnt/media:/mnt/media:ro \
  ghcr.io/sylveondev/ersatztv-improved:latest
```

To move an existing stock install (tarball in `/opt/ersatztv`, or a Docker container) to the fork,
use `scripts/migrate/etv_convert_to_fork.py`; see [scripts/migrate/README.md](scripts/migrate/README.md).
It checks the database is compatible, backs up, swaps the build and rolls back if the fork fails to
start.

Without Docker, for a fresh install: download `ErsatzTV-Legacy-<tag>-linux-x64.tar.gz` from the
release, extract it and run `./ErsatzTV`.

## Workflows in this fork

- `ci.yml` builds every package on each push to `main` (nothing is published).
- `fork-release.yml` makes releases.
- Upstream's `release.yml` and `develop.yml` only run in `ErsatzTV/legacy`; they need ErsatzTV's
  signing secrets, GitHub App and develop-builds repository.
