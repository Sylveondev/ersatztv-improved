# Switching an install to ersatztv-improved

`etv_convert_to_fork.py` moves an existing ErsatzTV install to this fork without
losing any data, and can move it back. It needs only Python 3 (already on
Ubuntu) and runs on the server itself.

```bash
# on the server
curl -fLO https://raw.githubusercontent.com/Sylveondev/ersatztv-improved/main/scripts/migrate/etv_convert_to_fork.py

sudo python3 etv_convert_to_fork.py status            # what it found
sudo python3 etv_convert_to_fork.py convert --dry-run # check everything, change nothing
sudo python3 etv_convert_to_fork.py convert           # do it
```

The default install folder is `/opt/ersatztv`; use `--install-dir` for another one.

## What it does

1. **Finds your setup.** It finds the systemd unit that starts `/opt/ersatztv/ErsatzTV`
   and the user and environment it runs with, and from those your config folder
   (`ETV_CONFIG_FOLDER`, otherwise `~/.local/share/ersatztv` of that user), the
   database (SQLite, or MySQL from `provider` / `MySql__ConnectionString`) and the
   UI port.
2. **Checks compatibility before touching anything.** It gets the fork release
   (the latest, `--tag`, or a downloaded `--tarball`) and compares the fork's
   database migrations with the ones your database already has. If your stock
   ErsatzTV is newer than the fork release, it stops there with nothing changed.
3. **Stops ErsatzTV and backs up** to `/var/backups/ersatztv-improved/<time>/`:
   - a consistent copy of `ersatztv.sqlite3` (integrity-checked), or a `mysqldump`
   - the config folder: secrets, templates, scripts, data-protection keys, and
     uploaded logos and watermarks. Logs, the search index and caches that
     ErsatzTV rebuilds itself are left out; add `--full-backup` to include them.
   - the unit file and your `appsettings*.json`
4. **Installs the fork beside the stock files**, then swaps the folders. The stock
   build stays at `/opt/ersatztv.stock-<time>`. Your `appsettings*.json` and
   anything you added to the install folder are moved across (the fork's default
   settings file is saved as `appsettings.json.fork-default`). The unit file is
   not changed because the path stays the same.
5. **Starts it and checks it.** It waits for `/api/version` to report the fork
   and for the fork's database migration to be recorded.
6. **Undoes everything if that check fails**: it puts the stock build back,
   restores the database from the backup and starts it again, then shows
   the last log lines.

The config folder is never moved or rewritten. The only change to your data is
the fork's database migration, which only **adds** columns (break bumper and up
next filler slots, overlay on filler presets, and the "start each day fresh"
switch). Stock ErsatzTV ignores those columns, so it can still open the database.

## Going back

```bash
sudo python3 etv_convert_to_fork.py rollback               # keep everything you changed since
sudo python3 etv_convert_to_fork.py rollback --restore-db  # database as it was before converting
```

Without `--restore-db`, changes you made in the fork stay. Filler presets that
use the fork-only kinds (mid-roll intro/outro, post-roll intro, up next) don't do
anything in stock ErsatzTV, so remove them from your schedules or use
`--restore-db`.

## Updating the fork later

Run `convert` again. If the install is already the fork, the script updates it
the same way and keeps the build it replaced as `/opt/ersatztv.previous-<time>`.
`--tag v26.15.0-improved.2` picks a specific release.

## Docker

If `/opt/ersatztv` is a config folder mounted into a container (or you pass
`--container NAME`), the script backs it up, pulls
`ghcr.io/sylveondev/ersatztv-improved:<tag>`, and:

- **docker compose**: changes only that service's `image:` line (a copy of the
  file is kept as `docker-compose.yml.before-fork-<time>`) and runs `up -d`.
- **docker run**: renames the old container to `<name>-stock-<time>` and starts a
  new one with the same volumes, ports, devices, GPUs, environment, restart
  policy and network.

If the pull fails, the GitHub package is probably still private. Make it public
(GitHub → your profile → Packages → ersatztv-improved → Package settings) or run
`docker login ghcr.io`.

## Options

| Option | |
| --- | --- |
| `--install-dir DIR` | install folder (default `/opt/ersatztv`) |
| `--service NAME` | systemd unit, if more than one starts ErsatzTV |
| `--config-dir DIR` | config folder, if it can't be worked out |
| `--tag TAG` / `--tarball FILE` | which release to install |
| `--backup-dir DIR` | where backups go (default `/var/backups/ersatztv-improved`) |
| `--full-backup` | also back up caches, the search index and downloaded artwork |
| `--timeout SEC` | how long to wait for the first start (default 300; large databases take longer) |
| `--no-auto-rollback` | leave the fork installed even if the start-up check fails |
| `--offline` | don't contact GitHub (with `--tarball`) |
| `--force` | skip the database compatibility check (not recommended) |
| `-y`, `--yes` | don't ask before stopping ErsatzTV |

If ErsatzTV runs without a systemd unit (for example in `screen`), stop it first.
The script then installs the fork and you start it as usual.
