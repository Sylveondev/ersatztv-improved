#!/usr/bin/env python3
"""
Convert a stock ErsatzTV install to ersatztv-improved without losing data,
and roll it back again if needed.

    sudo python3 etv_convert_to_fork.py status
    sudo python3 etv_convert_to_fork.py convert --dry-run
    sudo python3 etv_convert_to_fork.py convert
    sudo python3 etv_convert_to_fork.py rollback

Supports the tarball install (default /opt/ersatztv, run by a systemd unit or by
hand) and Docker containers (docker compose or plain docker run).

What "convert" does:
  1. Finds the install, its systemd unit or container, the user it runs as,
     its environment, the config folder, the database provider and the UI port.
  2. Gets the fork release (latest or --tag, or a local --tarball) and checks
     that every database migration your stock install has applied exists in the
     fork. If your stock install is newer than the fork, it stops and changes
     nothing.
  3. Stops ErsatzTV and backs up the database (consistent SQLite backup or
     mysqldump), the secrets, templates, scripts, uploaded logos and watermarks,
     the unit file and appsettings, into /var/backups/ersatztv-improved/<time>/.
  4. Native: installs the fork next to the stock files, moves anything you
     added to the install folder (appsettings, extra files, a config folder kept
     inside it) across, then swaps the folders, so the stock build stays at
     /opt/ersatztv.stock-<time>. The unit file is not changed.
     Docker: pulls the fork image and recreates the container with the same
     volumes, ports, devices, environment and restart policy (compose: only the
     image line of that service changes).
  5. Starts ErsatzTV, waits for /api/version to answer with the fork version and
     for the fork's database migration to be recorded.
  6. If anything fails after the service was stopped, puts the stock build and
     the backed-up database back and starts it again.

The config folder (channels, schedules, playouts, filler, Plex/Jellyfin/Emby
logins, artwork, logs) is never moved or rewritten. The only change to your
data is the fork's database migration, which only adds columns, so the stock
build can still open the database after a rollback.

Python 3.8+, standard library only.
"""

import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import pwd
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request

DEFAULT_REPO = "Sylveondev/ersatztv-improved"
DEFAULT_INSTALL = "/opt/ersatztv"
DEFAULT_BACKUP_ROOT = "/var/backups/ersatztv-improved"
MARKER = ".ersatztv-improved.json"
MIGRATIONS_FILE = "ersatztv-migrations.txt"
UNIT_DIRS = [
    "/etc/systemd/system",
    "/run/systemd/system",
    "/usr/local/lib/systemd/system",
    "/lib/systemd/system",
    "/usr/lib/systemd/system",
]
# folders in the config folder that ErsatzTV rebuilds by itself; left out of the
# default backup (use --full-backup to include them)
REBUILDABLE = {
    "logs", "search-index", "temp-pool", "ffmpeg-reports",
    os.path.join("cache", "images"), os.path.join("cache", "resources"),
    os.path.join("cache", "channel-guide"), os.path.join("cache", "streams"),
    os.path.join("cache", "next"), os.path.join("cache", "cuda"),
    os.path.join("cache", "xdg"),
    os.path.join("cache", "artwork", "posters"),
    os.path.join("cache", "artwork", "thumbnails"),
    os.path.join("cache", "artwork", "fanart"),
}
STOCK_IMAGES = ("jasongdove/ersatztv", "ghcr.io/ersatztv/ersatztv", "ersatztv/ersatztv")
MIGRATION_RE = re.compile(r"^(\d{14}_[A-Za-z0-9_]+)\.cs$")


class Abort(Exception):
    pass


# ----------------------------------------------------------------------------
# output and small helpers

def info(msg=""):
    print(msg, flush=True)


def step(msg):
    print("\n==> " + msg, flush=True)


def warn(msg):
    print("WARNING: " + msg, file=sys.stderr, flush=True)


def run(cmd, check=True, capture=True, env=None, timeout=None):
    try:
        p = subprocess.run(cmd, check=False, env=env, timeout=timeout,
                           stdout=subprocess.PIPE if capture else None,
                           stderr=subprocess.PIPE if capture else None,
                           universal_newlines=True)
    except FileNotFoundError:
        if check:
            raise Abort("command not found: " + cmd[0])
        return subprocess.CompletedProcess(cmd, 127, "", "not found")
    if check and p.returncode != 0:
        err = (p.stderr or p.stdout or "").strip()
        raise Abort("command failed (%d): %s\n%s" % (p.returncode, " ".join(shlex.quote(c) for c in cmd), err))
    return p


def human(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return "%.1f %s" % (n, unit) if unit != "B" else "%d B" % n
        n /= 1024.0


def confirm(args, question):
    if args.yes:
        return
    if not sys.stdin.isatty():
        raise Abort("not running in a terminal; pass --yes to go ahead without asking")
    answer = input(question + " [y/N] ").strip().lower()
    if answer not in ("y", "yes"):
        raise Abort("cancelled, nothing was changed")


def now_stamp():
    return dt.datetime.now().strftime("%Y%m%d-%H%M%S")


def ci_get(mapping, key):
    """Case-insensitive lookup, like .NET configuration keys."""
    for k, v in mapping.items():
        if k.lower() == key.lower():
            return v
    return None


def is_within(path, parent):
    path = os.path.realpath(path)
    parent = os.path.realpath(parent)
    return path == parent or path.startswith(parent.rstrip("/") + "/")


def dir_size(path, skip=None):
    total = 0
    for root, dirs, files in os.walk(path):
        if skip:
            rel = os.path.relpath(root, path)
            dirs[:] = [d for d in dirs if os.path.normpath(os.path.join(rel, d)) not in skip]
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


# ----------------------------------------------------------------------------
# environment, config folder, provider

def parse_env_file(path):
    env = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith(("#", ";")):
                    continue
                if line.startswith("export "):
                    line = line[7:]
                if "=" not in line:
                    continue
                k, v = line.split("=", 1)
                v = v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                    v = v[1:-1]
                env[k.strip()] = v
    except OSError:
        pass
    return env


def read_json(path):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def resolve_settings(env, install_dir, config_override=None, home=None):
    """Work out what ErsatzTV itself would use for this environment."""
    s = {}
    json_cfg = {}
    if install_dir:
        aspnet_env = env.get("ASPNETCORE_ENVIRONMENT") or "Production"
        for name in ("appsettings.json", "appsettings.%s.json" % aspnet_env):
            data = read_json(os.path.join(install_dir, name))
            if isinstance(data, dict):
                json_cfg.update(data)

    provider = ci_get(env, "provider") or ci_get(json_cfg, "provider") or "Sqlite"
    s["provider"] = provider
    conn = ci_get(env, "MySql__ConnectionString") or ci_get(env, "MySql:ConnectionString")
    if not conn:
        mysql = ci_get(json_cfg, "MySql")
        if isinstance(mysql, dict):
            conn = ci_get(mysql, "ConnectionString")
    s["mysql"] = conn

    home = home or env.get("HOME") or os.path.expanduser("~")
    data_home = env.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share")
    custom = env.get("ETV_CONFIG_FOLDER")
    if config_override:
        s["config_dir"] = config_override
    elif custom and os.path.isdir(custom):
        s["config_dir"] = custom
    else:
        s["config_dir"] = os.path.join(data_home, "ersatztv")
    custom_t = env.get("ETV_TRANSCODE_FOLDER")
    s["transcode_dir"] = custom_t if custom_t and os.path.isdir(custom_t) else os.path.join(data_home, "etv-transcode")
    try:
        s["port"] = int(env.get("ETV_UI_PORT") or 8409)
    except ValueError:
        s["port"] = 8409
    base = (env.get("ETV_BASE_URL") or "").strip()
    s["base_url"] = ("/" + base.strip("/")) if base.strip("/") else ""
    s["db_path"] = os.path.join(s["config_dir"], "ersatztv.sqlite3")
    return s


# ----------------------------------------------------------------------------
# migrations

def sqlite_migrations(db_path):
    uri = "file:%s?mode=ro" % urllib.request.pathname2url(db_path)
    con = sqlite3.connect(uri, uri=True, timeout=30)
    try:
        rows = con.execute('SELECT "MigrationId" FROM "__EFMigrationsHistory"').fetchall()
    except sqlite3.OperationalError as e:
        raise Abort("could not read the migration history from %s: %s" % (db_path, e))
    finally:
        con.close()
    return {r[0] for r in rows}


def parse_mysql_conn(conn):
    parts = {}
    for piece in (conn or "").split(";"):
        if "=" in piece:
            k, v = piece.split("=", 1)
            parts[k.strip().lower().replace(" ", "")] = v.strip()

    def pick(*names):
        for n in names:
            if n in parts:
                return parts[n]
        return None

    return {
        "host": pick("server", "host", "datasource", "address", "addr", "networkaddress") or "localhost",
        "port": pick("port") or "3306",
        "database": pick("database", "initialcatalog"),
        "user": pick("user", "userid", "uid", "username", "user id"),
        "password": pick("password", "pwd"),
    }


def mysql_cmd(tool, conn, extra):
    c = parse_mysql_conn(conn)
    if not c["database"]:
        raise Abort("the MySQL connection string has no Database")
    cmd = [tool, "-h", c["host"], "-P", c["port"]]
    if c["user"]:
        cmd += ["-u", c["user"]]
    env = dict(os.environ)
    if c["password"]:
        env["MYSQL_PWD"] = c["password"]
    return cmd + extra + [c["database"]], env


def mysql_migrations(conn):
    if not shutil.which("mysql"):
        return None
    cmd, env = mysql_cmd("mysql", conn, ["-N", "-B", "-e", "SELECT MigrationId FROM __EFMigrationsHistory"])
    p = run(cmd, env=env, check=False)
    if p.returncode != 0:
        warn("could not read the MySQL migration history: " + (p.stderr or "").strip())
        return None
    return {line.strip() for line in p.stdout.splitlines() if line.strip()}


def applied_migrations(settings):
    if settings["provider"] == "MySql":
        return mysql_migrations(settings["mysql"])
    if not os.path.exists(settings["db_path"]):
        raise Abort("no database at %s (wrong config folder? use --config-dir)" % settings["db_path"])
    return sqlite_migrations(settings["db_path"])


def parse_migration_list(text):
    out = {"sqlite": set(), "mysql": set()}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] in out:
            out[parts[0]].add(parts[1])
    return out


def fork_migrations_from_github(repo, ref, token):
    url = "https://api.github.com/repos/%s/git/trees/%s?recursive=1" % (repo, urllib.request.quote(ref, safe=""))
    data = http_json(url, token)
    if data.get("truncated"):
        raise Abort("GitHub returned a truncated file list for %s; use --tarball with a release that "
                    "includes %s" % (ref, MIGRATIONS_FILE))
    out = {"sqlite": set(), "mysql": set()}
    folders = {"ErsatzTV.Infrastructure.Sqlite/Migrations": "sqlite",
               "ErsatzTV.Infrastructure.MySql/Migrations": "mysql"}
    for entry in data.get("tree", []):
        folder, _, name = entry.get("path", "").rpartition("/")
        m = MIGRATION_RE.match(name)
        if folder in folders and m:
            out[folders[folder]].add(m.group(1))
    if not out["sqlite"] or not out["mysql"]:
        raise Abort("no migrations found in %s at %s" % (repo, ref))
    return out


# ----------------------------------------------------------------------------
# GitHub release download

def http_json(url, token=None):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                                "User-Agent": "etv-convert-to-fork"})
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise Abort("not found on GitHub: %s" % url)
        raise Abort("GitHub request failed (%d): %s" % (e.code, url))
    except urllib.error.URLError as e:
        raise Abort("could not reach GitHub (%s): %s" % (e.reason, url))


def detect_target():
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        arch = "x64"
    elif machine in ("aarch64", "arm64"):
        arch = "arm64"
    else:
        raise Abort("no fork build for this CPU (%s)" % machine)
    import glob
    musl = bool(glob.glob("/lib/ld-musl-*")) and not glob.glob("/lib*/ld-linux*")
    if musl and arch == "x64":
        return "linux-musl-x64"
    return "linux-" + arch


def get_release(repo, tag, token):
    if tag:
        return http_json("https://api.github.com/repos/%s/releases/tags/%s" % (repo, tag), token)
    return http_json("https://api.github.com/repos/%s/releases/latest" % repo, token)


def download(url, dest, token=None, digest=None):
    req = urllib.request.Request(url, headers={"User-Agent": "etv-convert-to-fork",
                                                "Accept": "application/octet-stream"})
    if token:
        req.add_header("Authorization", "Bearer " + token)
    h = hashlib.sha256()
    try:
        with urllib.request.urlopen(req, timeout=120) as resp, open(dest, "wb") as out:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            last = 0
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if total and sys.stdout.isatty() and time.time() - last > 0.5:
                    last = time.time()
                    print("\r    %s / %s" % (human(done), human(total)), end="", flush=True)
        if sys.stdout.isatty():
            print()
    except (urllib.error.URLError, OSError) as e:
        raise Abort("download failed: %s" % e)
    if digest and digest.startswith("sha256:"):
        if h.hexdigest() != digest.split(":", 1)[1]:
            raise Abort("downloaded file does not match GitHub's checksum; try again")
        info("    checksum OK")


def safe_extract(tar_path, dest):
    with tarfile.open(tar_path) as tf:
        if hasattr(tarfile, "data_filter"):
            tf.extractall(dest, filter="data")
            return
        for m in tf.getmembers():
            name = os.path.normpath(m.name)
            if name.startswith(("/", "..")) or m.isdev() or ((m.issym() or m.islnk()) and
                                                            os.path.normpath(os.path.join(os.path.dirname(name), m.linkname)).startswith("..")):
                raise Abort("unsafe path in release archive: " + m.name)
        tf.extractall(dest)


def find_release_root(folder):
    for root, dirs, files in os.walk(folder):
        if "ErsatzTV" in files and os.path.isfile(os.path.join(root, "ErsatzTV")):
            return root
        if root.count(os.sep) - folder.count(os.sep) > 2:
            dirs[:] = []
    raise Abort("the release archive has no ErsatzTV executable")


ELF_MACHINES = {62: "x64", 183: "arm64"}


def elf_arch(path):
    try:
        with open(path, "rb") as fh:
            head = fh.read(20)
    except OSError:
        return None
    if head[:4] != b"\x7fELF":
        return None
    order = "little" if head[5] == 1 else "big"
    return ELF_MACHINES.get(int.from_bytes(head[18:20], order), "other")


class Release:
    """A fork release folder ready to install, plus its migration list."""

    def __init__(self, root, tag, migrations, tmp):
        self.root = root
        self.tag = tag
        self.migrations = migrations
        self.tmp = tmp


def prepare_release(args, work_parent):
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    tmp = tempfile.mkdtemp(prefix=".etv-fork-", dir=work_parent)
    try:
        tag = args.tag
        if args.tarball:
            tar_path = os.path.abspath(args.tarball)
            if not tag:
                m = re.search(r"ErsatzTV-Legacy-(v[^/]+?)-linux", os.path.basename(tar_path))
                tag = m.group(1) if m else None
        else:
            target = args.target or detect_target()
            info("Looking up %s release on GitHub (%s)..." % (tag or "the latest", args.repo))
            rel = get_release(args.repo, tag, token)
            tag = rel["tag_name"]
            wanted = "ErsatzTV-Legacy-%s-%s.tar.gz" % (tag, target)
            asset = next((a for a in rel.get("assets", []) if a.get("name") == wanted), None)
            if not asset:
                names = ", ".join(a.get("name", "?") for a in rel.get("assets", [])) or "none"
                raise Abort("release %s has no %s (assets: %s)" % (tag, wanted, names))
            tar_path = os.path.join(tmp, wanted)
            info("Downloading %s (%s)..." % (wanted, human(asset.get("size") or 0)))
            download(asset["browser_download_url"], tar_path, token, asset.get("digest"))

        extract_to = os.path.join(tmp, "x")
        os.mkdir(extract_to)
        safe_extract(tar_path, extract_to)
        root = find_release_root(extract_to)
        arch = elf_arch(os.path.join(root, "ErsatzTV"))
        target = args.target or (detect_target() if not args.tarball else None)
        if arch and target and not target.endswith(arch):
            raise Abort("the release is built for %s but this machine needs %s" % (arch, target))

        mig_file = os.path.join(root, MIGRATIONS_FILE)
        migrations = None
        if os.path.exists(mig_file):
            with open(mig_file, encoding="utf-8") as fh:
                migrations = parse_migration_list(fh.read())
        elif tag and not args.offline:
            info("Release has no %s; reading the migration list from GitHub at %s..." % (MIGRATIONS_FILE, tag))
            migrations = fork_migrations_from_github(args.repo, tag, token)
        return Release(root, tag or "unknown", migrations, tmp)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def check_compat(applied, release_migrations, provider, args):
    """Refuse to put an older fork on a database a newer stock build has migrated."""
    if applied is None:
        warn("could not read which migrations the database has; skipping the compatibility check")
        return []
    if release_migrations is None:
        if args.force:
            warn("no migration list for this release; --force given, skipping the compatibility check")
            return []
        raise Abort("could not get the fork's migration list (no %s in the release and GitHub not "
                    "reachable). Re-run with network access, or --force to skip this check." % MIGRATIONS_FILE)
    fork = release_migrations["mysql" if provider == "MySql" else "sqlite"]
    unknown = sorted(applied - fork)
    if unknown:
        msg = ("your database has %d migration(s) this fork release does not know, so your stock "
               "ErsatzTV is newer than the fork:\n    %s\nWait for a fork release based on a newer "
               "ErsatzTV, or pass --tag with a newer fork release."
               % (len(unknown), "\n    ".join(unknown[-10:])))
        if not args.force:
            raise Abort(msg)
        warn(msg + "\n--force given, continuing anyway.")
    return sorted(fork - applied)


# ----------------------------------------------------------------------------
# systemd and processes

def systemctl_show(unit, props):
    p = run(["systemctl", "show", unit, "--no-pager"] + ["-p" + x for x in props], check=False)
    out = {}
    for line in (p.stdout or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


def find_units(install_dir):
    dirs = os.environ.get("ETV_CONVERT_UNIT_DIRS", "").split(":") if os.environ.get("ETV_CONVERT_UNIT_DIRS") else UNIT_DIRS
    real = os.path.realpath(install_dir)
    found = []
    seen = set()
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            if not name.endswith(".service") or name in seen:
                continue
            path = os.path.join(d, name)
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            except OSError:
                continue
            for line in text.splitlines():
                line = line.strip()
                if line.startswith("ExecStart="):
                    cmd = line.split("=", 1)[1].lstrip("@-:+!")
                    try:
                        exe = shlex.split(cmd)[0]
                    except (ValueError, IndexError):
                        continue
                    if is_within(exe, real) or is_within(exe, install_dir):
                        found.append(name)
                        seen.add(name)
                        break
    return found


def parse_unit_environment(value):
    env = {}
    try:
        for item in shlex.split(value or ""):
            if "=" in item:
                k, v = item.split("=", 1)
                env[k] = v
    except ValueError:
        pass
    return env


def unit_info(unit):
    props = systemctl_show(unit, ["Id", "User", "Group", "Environment", "EnvironmentFiles",
                                  "WorkingDirectory", "FragmentPath", "ActiveState", "MainPID",
                                  "NRestarts", "UnitFileState", "DropInPaths"])
    env = {}
    for line in (props.get("EnvironmentFiles") or "").split("\n"):
        path = line.strip().split(" (")[0]
        if path:
            env.update(parse_env_file(path))
    env.update(parse_unit_environment(props.get("Environment")))
    user = props.get("User") or "root"
    try:
        pw = pwd.getpwnam(user)
        home, uid, gid = pw.pw_dir, pw.pw_uid, pw.pw_gid
    except KeyError:
        home, uid, gid = "/root", 0, 0
    env.setdefault("HOME", home)
    return {"unit": unit, "props": props, "env": env, "user": user, "uid": uid, "gid": gid}


def processes_in(install_dir):
    real = os.path.realpath(install_dir)
    procs = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        try:
            exe = os.path.realpath("/proc/%s/exe" % pid)
        except OSError:
            exe = ""
        try:
            with open("/proc/%s/cmdline" % pid, "rb") as fh:
                argv = [a.decode("utf-8", "replace") for a in fh.read().split(b"\0") if a]
        except OSError:
            continue
        hit = is_within(exe, real) if exe else False
        if not hit:
            hit = any(a.startswith("/") and is_within(a, real) and os.path.basename(a) in
                      ("ErsatzTV", "ErsatzTV.Scanner", "ersatztv-channel") for a in argv[:2])
        if hit:
            env = {}
            try:
                with open("/proc/%s/environ" % pid, "rb") as fh:
                    for item in fh.read().split(b"\0"):
                        if b"=" in item:
                            k, v = item.decode("utf-8", "replace").split("=", 1)
                            env[k] = v
            except OSError:
                pass
            procs.append({"pid": int(pid), "argv": argv, "env": env})
    return procs


def wait_stopped(install_dir, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        if not processes_in(install_dir):
            return True
        time.sleep(1)
    return False


def journal_tail(unit, since):
    p = run(["journalctl", "-u", unit, "--since", since, "-n", "40", "--no-pager"], check=False)
    return (p.stdout or "").strip()


# ----------------------------------------------------------------------------
# health check

def get_version(port, base_url, timeout=5):
    url = "http://127.0.0.1:%d%s/api/version" % (port, base_url)
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.load(resp)
            return data.get("appVersion") or data.get("AppVersion") or "unknown"
    except urllib.error.HTTPError as e:
        return "http-%d" % e.code if e.code < 500 else None
    except (urllib.error.URLError, OSError, ValueError):
        return None


def wait_healthy(settings, expect_migration, timeout, failed_check=None):
    """Wait for the UI to answer and the fork migration to be recorded."""
    end = time.time() + timeout
    version = None
    migrated = expect_migration is None
    last_note = 0
    while time.time() < end:
        if failed_check:
            reason = failed_check()
            if reason:
                return False, reason
        if version is None:
            version = get_version(settings["port"], settings["base_url"])
        if not migrated:
            try:
                applied = applied_migrations(settings)
                migrated = applied is None or expect_migration in applied
            except (Abort, sqlite3.Error):
                pass
        if version and migrated:
            return True, version
        if time.time() - last_note > 15:
            last_note = time.time()
            info("    waiting for ErsatzTV to start%s..." % ("" if migrated else " and update the database"))
        time.sleep(2)
    if not version:
        return False, "ErsatzTV did not answer on port %d within %ds" % (settings["port"], timeout)
    return False, "the database migration %s was not applied within %ds" % (expect_migration, timeout)


# ----------------------------------------------------------------------------
# backups

def backup_sqlite(src, dest):
    con = sqlite3.connect("file:%s?mode=ro" % urllib.request.pathname2url(src), uri=True, timeout=60)
    out = sqlite3.connect(dest)
    try:
        con.backup(out)
    finally:
        out.close()
        con.close()
    chk = sqlite3.connect(dest)
    try:
        result = chk.execute("PRAGMA quick_check").fetchone()[0]
    finally:
        chk.close()
    if result != "ok":
        raise Abort("the database backup failed its integrity check (%s); your database may be "
                    "damaged, nothing was changed" % result)


def backup_mysql(conn, dest):
    if not shutil.which("mysqldump"):
        return False
    cmd, env = mysql_cmd("mysqldump", conn, ["--single-transaction", "--routines", "--triggers"])
    with open(dest, "w") as fh:
        p = subprocess.run(cmd, env=env, stdout=fh, stderr=subprocess.PIPE, universal_newlines=True)
    if p.returncode != 0:
        raise Abort("mysqldump failed: " + p.stderr.strip())
    return True


def backup_config_files(config_dir, dest_tar, full):
    skip = set() if full else REBUILDABLE
    skip = skip | {"logs", "temp-pool"}

    def flt(ti):
        rel = os.path.normpath(ti.name.split("/", 1)[1]) if "/" in ti.name else ""
        if rel and any(rel == s or rel.startswith(s + "/") for s in skip):
            return None
        base = os.path.basename(ti.name)
        if base.startswith("ersatztv.sqlite3"):
            return None  # backed up separately, consistently
        return ti

    with tarfile.open(dest_tar, "w:gz") as tf:
        tf.add(config_dir, arcname="config", filter=flt)


def make_backup(args, ctx, stamp):
    root = os.path.join(args.backup_dir, stamp)
    os.makedirs(root, mode=0o700, exist_ok=False)
    s = ctx["settings"]
    if s["provider"] == "MySql":
        dump = os.path.join(root, "ersatztv-mysql.sql")
        if backup_mysql(s["mysql"], dump):
            info("    database dump: %s (%s)" % (dump, human(os.path.getsize(dump))))
        elif args.skip_db_backup:
            warn("mysqldump not installed; no database backup (--skip-db-backup)")
        else:
            raise Abort("mysqldump is not installed (sudo apt install mysql-client or mariadb-client), "
                        "or back the database up yourself and pass --skip-db-backup")
    else:
        dest = os.path.join(root, "ersatztv.sqlite3")
        backup_sqlite(s["db_path"], dest)
        info("    database: %s (%s)" % (dest, human(os.path.getsize(dest))))
    if os.path.isdir(s["config_dir"]):
        cfg = os.path.join(root, "config-files.tar.gz")
        backup_config_files(s["config_dir"], cfg, args.full_backup)
        info("    config files: %s (%s)" % (cfg, human(os.path.getsize(cfg))))
    files = os.path.join(root, "files")
    os.makedirs(files)
    for extra in ctx.get("backup_files", []):
        if extra and os.path.isfile(extra):
            shutil.copy2(extra, os.path.join(files, extra.strip("/").replace("/", "__")))
    return root


def restore_sqlite(backup_db, db_path):
    for suffix in ("-wal", "-shm"):
        try:
            os.remove(db_path + suffix)
        except FileNotFoundError:
            pass
    st = os.stat(db_path) if os.path.exists(db_path) else None
    tmp = db_path + ".etv-restore"
    shutil.copy2(backup_db, tmp)
    if st:
        os.chown(tmp, st.st_uid, st.st_gid)
        os.chmod(tmp, st.st_mode & 0o7777)
    os.replace(tmp, db_path)


def restore_mysql(conn, dump):
    cmd, env = mysql_cmd("mysql", conn, [])
    with open(dump) as fh:
        p = subprocess.run(cmd, env=env, stdin=fh, stderr=subprocess.PIPE, universal_newlines=True)
    if p.returncode != 0:
        raise Abort("restoring the MySQL dump failed: " + p.stderr.strip())


def restore_database(state):
    s = state["settings"]
    b = state["backup_dir"]
    if s["provider"] == "MySql":
        dump = os.path.join(b, "ersatztv-mysql.sql")
        if os.path.exists(dump):
            restore_mysql(s["mysql"], dump)
            return True
        return False
    db = os.path.join(b, "ersatztv.sqlite3")
    if os.path.exists(db):
        restore_sqlite(db, s["db_path"])
        return True
    return False


# ----------------------------------------------------------------------------
# state

def write_private_json(path, data):
    fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
    os.replace(path + ".tmp", path)


def save_state(args, state):
    path = os.path.join(state["backup_dir"], "state.json")
    write_private_json(path, state)
    latest = os.path.join(args.backup_dir, "latest.json")
    with open(latest + ".tmp", "w") as fh:
        json.dump({"state": path}, fh)
    os.replace(latest + ".tmp", latest)
    return path


def load_state(args):
    path = args.state
    if not path:
        latest = os.path.join(args.backup_dir, "latest.json")
        if not os.path.exists(latest):
            raise Abort("no conversion found in %s (use --state or --backup-dir)" % args.backup_dir)
        path = read_json(latest).get("state")
    state = read_json(path)
    if not state:
        raise Abort("could not read " + str(path))
    return state


def read_marker(install_dir):
    data = read_json(os.path.join(install_dir, MARKER))
    return data if data else None


# ----------------------------------------------------------------------------
# native install

def chown_tree(path, uid, gid):
    for root, dirs, files in os.walk(path):
        for n in dirs + files:
            try:
                os.lchown(os.path.join(root, n), uid, gid)
            except OSError:
                pass
    os.lchown(path, uid, gid)


def plan_extras(old_dir, new_root):
    """Things in the current install that the new release does not ship."""
    shipped = set(os.listdir(new_root))
    keep_old = []  # files both have, but yours wins (settings)
    extras = []
    for name in sorted(os.listdir(old_dir)):
        if name == MARKER:
            continue
        if name not in shipped:
            extras.append(name)
        elif re.match(r"^appsettings(\..+)?\.json$", name):
            with open(os.path.join(old_dir, name), "rb") as a, open(os.path.join(new_root, name), "rb") as b:
                if a.read() != b.read():
                    keep_old.append(name)
    return extras, keep_old


def detect_native(args):
    install = args.install_dir
    if not os.path.isfile(os.path.join(install, "ErsatzTV")):
        alt = os.path.join(os.path.dirname(install.rstrip("/")), "ErsatzTV")
        if install == DEFAULT_INSTALL and os.path.isfile(os.path.join(alt, "ErsatzTV")):
            install = alt
        else:
            return None
    install = os.path.abspath(install)
    units = [args.service] if args.service else find_units(install)
    if args.service and not args.service.endswith(".service"):
        units = [args.service + ".service"]
    procs = processes_in(install)
    uinfo = unit_info(units[0]) if units else None
    if len(units) > 1:
        warn("more than one unit starts %s: %s; using %s (pass --service to choose)"
             % (install, ", ".join(units), units[0]))
    main_proc = next((p for p in procs if os.path.basename(p["argv"][0] if p["argv"] else "") == "ErsatzTV"), None) or (procs[0] if procs else None)
    if main_proc and main_proc["env"]:
        env = main_proc["env"]
    elif uinfo:
        env = uinfo["env"]
    else:
        env = guess_env(install, args.config_dir)
    st = os.stat(os.path.join(install, "ErsatzTV"))
    settings = resolve_settings(env, install, args.config_dir)
    backup_files = [os.path.join(install, n) for n in os.listdir(install) if n.startswith("appsettings")]
    if uinfo:
        backup_files.append(uinfo["props"].get("FragmentPath"))
        backup_files += (uinfo["props"].get("DropInPaths") or "").split()
    return {
        "kind": "native",
        "install_dir": install,
        "unit": uinfo["unit"] if uinfo else None,
        "unit_info": uinfo,
        "procs": procs,
        "owner": (st.st_uid, st.st_gid),
        "settings": settings,
        "marker": read_marker(install),
        "backup_files": backup_files,
        "running": bool(procs),
    }


def guess_env(install, config_override):
    """No unit and not running: find the home folder whose config has a database."""
    env = dict(os.environ)
    if config_override or env.get("ETV_CONFIG_FOLDER"):
        return env
    homes = []
    for user in (os.environ.get("SUDO_USER"), None):
        try:
            homes.append(pwd.getpwnam(user).pw_dir if user else pwd.getpwuid(os.stat(install).st_uid).pw_dir)
        except (KeyError, TypeError):
            pass
    homes += ["/root", env.get("HOME", "")]
    try:
        homes += [p.pw_dir for p in pwd.getpwall() if p.pw_uid >= 1000 and p.pw_dir.startswith("/home/")]
    except OSError:
        pass
    found = []
    for h in homes:
        if h and h not in found and os.path.exists(os.path.join(h, ".local", "share", "ersatztv", "ersatztv.sqlite3")):
            found.append(h)
    if len(found) > 1:
        raise Abort("found ErsatzTV config folders in %s; pass --config-dir"
                    % ", ".join(os.path.join(h, ".local/share/ersatztv") for h in found))
    if found:
        env["HOME"] = found[0]
        env.pop("XDG_DATA_HOME", None)
    return env


def stop_native(ctx):
    if ctx["unit"]:
        run(["systemctl", "stop", ctx["unit"]])
    if not wait_stopped(ctx["install_dir"], 90):
        raise Abort("ErsatzTV is still running from %s (pids %s). Stop it and run this again."
                    % (ctx["install_dir"], ", ".join(str(p["pid"]) for p in processes_in(ctx["install_dir"]))))


def start_native(ctx):
    if ctx["unit"]:
        run(["systemctl", "start", ctx["unit"]])


def native_failed_check(ctx, baseline_restarts):
    def check():
        if not ctx["unit"]:
            return None
        p = systemctl_show(ctx["unit"], ["ActiveState", "NRestarts"])
        if p.get("ActiveState") == "failed":
            return "the service failed to start"
        try:
            if int(p.get("NRestarts") or 0) > baseline_restarts:
                return "the service crashed and was restarted by systemd"
        except ValueError:
            pass
        return None
    return check


def swap_in_native(ctx, release, stamp):
    """Install the release at install_dir, keeping the previous build next to it."""
    install = ctx["install_dir"]
    parent = os.path.dirname(install)
    is_fork = bool(ctx["marker"])
    keep = os.path.join(parent, "%s.%s-%s" % (os.path.basename(install), "previous" if is_fork else "stock", stamp))
    new_dir = os.path.join(parent, ".%s.new-%s" % (os.path.basename(install), stamp))
    shutil.copytree(release.root, new_dir, symlinks=True)
    extras, keep_old = plan_extras(install, new_dir)
    for name in keep_old:
        os.replace(os.path.join(new_dir, name), os.path.join(new_dir, name + ".fork-default"))
        shutil.copy2(os.path.join(install, name), os.path.join(new_dir, name))
    with open(os.path.join(new_dir, MARKER), "w") as fh:
        json.dump({"repo": ctx.get("repo"), "tag": release.tag, "installed": stamp,
                   "previous": keep}, fh, indent=2)
    uid, gid = ctx["owner"]
    if os.geteuid() == 0:
        chown_tree(new_dir, uid, gid)
    os.chmod(new_dir, os.stat(install).st_mode & 0o7777)
    moved = []
    try:
        for name in extras:
            os.rename(os.path.join(install, name), os.path.join(new_dir, name))
            moved.append(name)
        os.rename(install, keep)
        os.rename(new_dir, install)
    except OSError:
        # put everything back the way it was
        if not os.path.exists(install) and os.path.exists(keep):
            os.rename(keep, install)
        for name in moved:
            src = os.path.join(new_dir if os.path.exists(new_dir) else install, name)
            if os.path.exists(src):
                os.rename(src, os.path.join(install, name))
        shutil.rmtree(new_dir, ignore_errors=True)
        raise
    return {"previous_dir": keep, "moved": moved, "kept_settings": keep_old}


def swap_back_native(install, previous_dir, moved, stamp):
    """Put previous_dir back at install; the current build goes to install.fork-<stamp>."""
    if not os.path.isdir(previous_dir):
        raise Abort("the previous build is gone: %s" % previous_dir)
    parent = os.path.dirname(install)
    aside = os.path.join(parent, "%s.fork-%s" % (os.path.basename(install), stamp))
    for name in moved:
        src = os.path.join(install, name)
        if os.path.exists(src) and not os.path.exists(os.path.join(previous_dir, name)):
            os.rename(src, os.path.join(previous_dir, name))
    os.rename(install, aside)
    os.rename(previous_dir, install)
    return aside


# ----------------------------------------------------------------------------
# docker

def docker(*args, check=True):
    return run(["docker"] + list(args), check=check)


def docker_inspect(ref):
    p = docker("inspect", ref, check=False)
    if p.returncode != 0:
        return None
    data = json.loads(p.stdout)
    return data[0] if data else None


def find_containers(args):
    p = docker("ps", "-a", "--format", "{{.ID}}", check=False)
    if p.returncode != 0:
        return []
    hits = []
    for cid in p.stdout.split():
        c = docker_inspect(cid)
        if not c:
            continue
        name = c.get("Name", "").lstrip("/")
        image = c.get("Config", {}).get("Image", "")
        if args.container and args.container not in (name, cid, c.get("Id")):
            continue
        uses_dir = any(is_within(m.get("Source", ""), args.install_dir) or is_within(args.install_dir, m.get("Source", "/nonexistent"))
                       for m in c.get("Mounts", []) if m.get("Source"))
        looks_etv = any(image.startswith(s) for s in STOCK_IMAGES) or "ersatztv" in image.lower()
        if args.container or (looks_etv and (uses_dir or not os.path.isdir(args.install_dir))):
            hits.append(c)
    return hits


def container_settings(c, config_override):
    env = dict(e.split("=", 1) for e in c.get("Config", {}).get("Env", []) if "=" in e)
    cfg_in = env.get("ETV_CONFIG_FOLDER", "/config")
    host_cfg = config_override
    for m in c.get("Mounts", []):
        if m.get("Destination") == cfg_in:
            host_cfg = host_cfg or m.get("Source")
    if not host_cfg:
        raise Abort("could not find the host folder mounted at %s in container %s" % (cfg_in, c["Name"]))
    s = resolve_settings(env, None, host_cfg)
    port = 8409
    try:
        port = int(env.get("ETV_UI_PORT") or 8409)
    except ValueError:
        pass
    net = c.get("HostConfig", {}).get("NetworkMode", "")
    host_port = port if net == "host" else None
    for b in (c.get("HostConfig", {}).get("PortBindings") or {}).get("%d/tcp" % port) or []:
        if b.get("HostPort"):
            host_port = int(b["HostPort"])
            break
    s["port"] = host_port or port
    s["port_published"] = host_port is not None
    return s


def compose_info(c):
    labels = c.get("Config", {}).get("Labels") or {}
    files = labels.get("com.docker.compose.project.config_files")
    if not files:
        return None
    return {"files": files.split(","), "service": labels.get("com.docker.compose.service"),
            "project": labels.get("com.docker.compose.project"),
            "workdir": labels.get("com.docker.compose.project.working_dir")}


def compose_set_image(path, service, new_image):
    """Change only the image: line of one service; returns the old line."""
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().split("\n")
    in_services = False
    services_indent = None   # indent of service names under services:
    in_service = False
    child_indent = None      # indent of keys inside our service
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if indent == 0:
            in_services = stripped == "services:"
            in_service = False
            continue
        if not in_services:
            continue
        if services_indent is None:
            services_indent = indent
        if indent <= services_indent:
            m = re.match(r"^\s*[\"']?([A-Za-z0-9._-]+)[\"']?\s*:\s*(#.*)?$", line)
            in_service = bool(m) and indent == services_indent and m.group(1) == service
            child_indent = None
            continue
        if not in_service:
            continue
        if child_indent is None:
            child_indent = indent
        if indent != child_indent:
            continue
        im = re.match(r"^(\s*)image\s*:\s*(.*?)\s*(#.*)?$", line)
        if im:
            old = lines[i]
            lines[i] = "%simage: %s%s" % (im.group(1), new_image, ("  " + im.group(3)) if im.group(3) else "")
            tmp = path + ".etv-tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write("\n".join(lines))
            shutil.copymode(path, tmp)
            os.replace(tmp, path)
            return old
    raise Abort("could not find the image: line of service %s in %s; change it to %s yourself"
                % (service, path, new_image))


def run_args_from_inspect(c, image_cfg, new_image):
    """Rebuild `docker run` options for a container, minus what the old image set by itself."""
    cfg = c.get("Config", {})
    hc = c.get("HostConfig", {})
    a = ["run", "-d", "--name", c["Name"].lstrip("/")]
    img_env = set(image_cfg.get("Env") or [])
    for e in cfg.get("Env") or []:
        if e not in img_env:
            a += ["-e", e]
    binds = hc.get("Binds") or []
    covered = set()
    for b in binds:
        a += ["-v", b]
        parts = b.split(":")
        if len(parts) >= 2:
            covered.add(parts[1])
    for m in hc.get("Mounts") or []:
        opt = "type=%s,target=%s" % (m.get("Type", "bind"), m["Target"])
        if m.get("Source"):
            opt += ",source=" + m["Source"]
        if m.get("ReadOnly"):
            opt += ",readonly"
        a += ["--mount", opt]
        covered.add(m["Target"])
    for m in c.get("Mounts") or []:
        if m.get("Type") == "volume" and m.get("Destination") not in covered and m.get("Name"):
            a += ["-v", "%s:%s" % (m["Name"], m["Destination"])]  # keeps anonymous volumes too
    for port, binds_ in (hc.get("PortBindings") or {}).items():
        for b in binds_ or []:
            host = (b.get("HostIp") + ":") if b.get("HostIp") else ""
            cport = port[:-4] if port.endswith("/tcp") else port
            a += ["-p", "%s%s:%s" % (host, b.get("HostPort", ""), cport)]
    net = hc.get("NetworkMode")
    if net and net not in ("default", "bridge"):
        a += ["--network", net]
    rp = hc.get("RestartPolicy") or {}
    if rp.get("Name") and rp["Name"] != "no":
        a += ["--restart", rp["Name"] + (":%d" % rp["MaximumRetryCount"] if rp["Name"] == "on-failure" and rp.get("MaximumRetryCount") else "")]
    for d in hc.get("Devices") or []:
        a += ["--device", "%s:%s:%s" % (d["PathOnHost"], d["PathInContainer"], d.get("CgroupPermissions") or "rwm")]
    for g in hc.get("GroupAdd") or []:
        a += ["--group-add", g]
    if hc.get("Runtime") and hc["Runtime"] != "runc":
        a += ["--runtime", hc["Runtime"]]
    for dr in hc.get("DeviceRequests") or []:
        if dr.get("DeviceIDs"):
            a += ["--gpus", "device=" + ",".join(dr["DeviceIDs"])]
        elif dr.get("Count") == -1:
            a += ["--gpus", "all"]
        elif dr.get("Count"):
            a += ["--gpus", str(dr["Count"])]
    for h in hc.get("ExtraHosts") or []:
        a += ["--add-host", h]
    if hc.get("ShmSize") and hc["ShmSize"] != 67108864:
        a += ["--shm-size", str(hc["ShmSize"])]
    for k, v in (hc.get("Tmpfs") or {}).items():
        a += ["--tmpfs", "%s:%s" % (k, v) if v else k]
    if hc.get("Privileged"):
        a.append("--privileged")
    for cap in hc.get("CapAdd") or []:
        a += ["--cap-add", cap]
    for so in hc.get("SecurityOpt") or []:
        a += ["--security-opt", so]
    if hc.get("Init"):
        a.append("--init")
    lc = hc.get("LogConfig") or {}
    if lc.get("Type") and lc["Type"] != "json-file":
        a += ["--log-driver", lc["Type"]]
    for k, v in (lc.get("Config") or {}).items():
        a += ["--log-opt", "%s=%s" % (k, v)]
    if cfg.get("User") and cfg.get("User") != (image_cfg.get("User") or ""):
        a += ["--user", cfg["User"]]
    if cfg.get("Hostname") and not c.get("Id", "").startswith(cfg["Hostname"]):
        a += ["--hostname", cfg["Hostname"]]
    img_labels = image_cfg.get("Labels") or {}
    for k, v in (cfg.get("Labels") or {}).items():
        if img_labels.get(k) != v and not k.startswith("com.docker.compose."):
            a += ["--label", "%s=%s" % (k, v)]
    if (cfg.get("Entrypoint") or None) != (image_cfg.get("Entrypoint") or None) and cfg.get("Entrypoint"):
        a += ["--entrypoint", cfg["Entrypoint"][0]]
    a.append(new_image)
    if (cfg.get("Cmd") or None) != (image_cfg.get("Cmd") or None) and cfg.get("Cmd"):
        a += cfg["Cmd"]
    return a


def fork_image(repo, tag):
    return "ghcr.io/%s:%s" % (repo.lower(), tag or "latest")


# ----------------------------------------------------------------------------
# commands

def print_settings(ctx):
    s = ctx["settings"]
    info("    config folder : %s" % s["config_dir"])
    info("    database      : %s" % ("MySQL" if s["provider"] == "MySql" else s["db_path"]))
    info("    UI port       : %d%s" % (s["port"], s["base_url"]))


def cmd_status(args):
    ctx = detect_native(args)
    if ctx:
        info("Install folder : %s" % ctx["install_dir"])
        m = ctx["marker"]
        info("Build          : %s" % ("ersatztv-improved %s" % m.get("tag") if m else "stock ErsatzTV"))
        info("Service        : %s" % (ctx["unit"] or "none found (started by hand?)"))
        info("Running        : %s" % ("yes" if ctx["running"] else "no"))
        print_settings(ctx)
        v = get_version(ctx["settings"]["port"], ctx["settings"]["base_url"]) if ctx["running"] else None
        if v:
            info("    version       : %s" % v)
    else:
        cs = find_containers(args)
        if not cs:
            raise Abort("no ErsatzTV install found in %s and no ErsatzTV container" % args.install_dir)
        for c in cs:
            s = container_settings(c, args.config_dir)
            info("Container %s (%s)" % (c["Name"].lstrip("/"), c["Config"]["Image"]))
            info("    config folder : %s" % s["config_dir"])
            info("    compose       : %s" % ("yes" if compose_info(c) else "no"))
    latest = os.path.join(args.backup_dir, "latest.json")
    if os.path.exists(latest):
        st = read_json(read_json(latest).get("state", ""))
        if st:
            info("Last conversion: %s, backup in %s" % (st.get("stamp"), st.get("backup_dir")))
    return 0


def disk_check(args, ctx):
    s = ctx["settings"]
    need = 0
    if s["provider"] != "MySql" and os.path.exists(s["db_path"]):
        need += os.path.getsize(s["db_path"]) * 2
    if os.path.isdir(s["config_dir"]):
        need += dir_size(s["config_dir"], None if args.full_backup else REBUILDABLE | {"logs", "temp-pool"}) // 2
    probe = args.backup_dir
    if args.dry_run:
        while not os.path.isdir(probe):
            probe = os.path.dirname(probe) or "/"
    else:
        os.makedirs(args.backup_dir, mode=0o700, exist_ok=True)
    free = shutil.disk_usage(probe).free
    if free < need + (200 << 20):
        raise Abort("not enough free space in %s for the backup (need about %s, have %s); "
                    "use --backup-dir" % (args.backup_dir, human(need), human(free)))
    return need


def cmd_convert(args):
    if os.geteuid() != 0 and not args.dry_run:
        raise Abort("run this with sudo")
    ctx = detect_native(args)
    if ctx:
        return convert_native(args, ctx)
    containers = find_containers(args)
    if len(containers) > 1:
        raise Abort("found several ErsatzTV containers (%s); pass --container NAME"
                    % ", ".join(c["Name"].lstrip("/") for c in containers))
    if containers:
        return convert_docker(args, containers[0])
    raise Abort("no ErsatzTV install found at %s (no ErsatzTV executable there and no ErsatzTV "
                "container). Use --install-dir or --container." % args.install_dir)


def convert_native(args, ctx):
    ctx["repo"] = args.repo
    install = ctx["install_dir"]
    s = ctx["settings"]
    step("Found ErsatzTV in %s" % install)
    if ctx["marker"]:
        info("    this is already ersatztv-improved %s; it will be updated" % ctx["marker"].get("tag"))
    info("    service       : %s" % (ctx["unit"] or "none (started by hand)"))
    if ctx["unit_info"]:
        info("    runs as       : %s" % ctx["unit_info"]["user"])
    print_settings(ctx)
    if s["provider"] == "MySql" and not s["mysql"]:
        raise Abort("provider is MySql but no MySql:ConnectionString was found")
    if s["provider"] not in ("Sqlite", "MySql"):
        raise Abort("unknown database provider %r" % s["provider"])
    if is_within(s["config_dir"], install):
        info("    note: the config folder is inside the install folder; it will be moved across as-is")
    old_version = get_version(s["port"], s["base_url"]) if ctx["running"] else None
    if old_version:
        info("    running       : %s" % old_version)
    if not ctx["unit"] and ctx["running"] and not args.dry_run:
        raise Abort("ErsatzTV is running but not from a systemd unit this script can find; stop it "
                    "(or pass --service NAME) and run this again")

    step("Getting the fork release")
    release = prepare_release(args, None if args.dry_run else os.path.dirname(install))
    try:
        info("    release       : %s" % release.tag)
        applied = applied_migrations(s)
        pending = check_compat(applied, release.migrations, s["provider"], args)
        fork_mig = pending[-1] if pending else None  # the newest; it is applied last
        info("    database      : compatible, %d migration(s) to apply" % len(pending))
        for m in pending:
            info("        " + m)
        need = disk_check(args, ctx)
        info("    backup needs  : about %s in %s" % (human(need), args.backup_dir))

        if args.dry_run:
            step("Dry run: nothing was changed")
            info("A real run would stop %s, back up, install %s and start it again."
                 % (ctx["unit"] or "ErsatzTV", release.tag))
            return 0
        confirm(args, "\nStop ErsatzTV and convert it to ersatztv-improved %s?" % release.tag)

        stamp = now_stamp()
        since = time.strftime("%Y-%m-%d %H:%M:%S")
        step("Stopping ErsatzTV")
        was_running = ctx["running"]
        stop_native(ctx)

        step("Backing up")
        backup = make_backup(args, ctx, stamp)
        state = {"kind": "native", "stamp": stamp, "backup_dir": backup, "install_dir": install,
                 "unit": ctx["unit"], "settings": s, "tag": release.tag, "repo": args.repo,
                 "status": "started", "from_fork": bool(ctx["marker"]), "old_version": old_version}
        save_state(args, state)

        step("Installing %s" % release.tag)
        try:
            swap = swap_in_native(ctx, release, stamp)
        except Exception as e:
            info("    install failed (%s); starting the old build again" % e)
            if was_running:
                start_native(ctx)
            raise Abort("nothing was changed: %s" % e)
        state.update(swap)
        state["status"] = "installed"
        save_state(args, state)
        info("    previous build kept in %s" % swap["previous_dir"])
        if swap["moved"]:
            info("    moved across  : %s" % ", ".join(swap["moved"]))
        if swap["kept_settings"]:
            info("    kept your     : %s" % ", ".join(swap["kept_settings"]))

        if not ctx["unit"]:
            state["status"] = "done-unverified"
            save_state(args, state)
            step("Done")
            info("Start ErsatzTV the way you normally do (%s/ErsatzTV). The fork updates the "
                 "database on first start." % install)
            return 0

        step("Starting ErsatzTV")
        baseline = int(systemctl_show(ctx["unit"], ["NRestarts"]).get("NRestarts") or 0)
        start_native(ctx)
        ok, detail = wait_healthy(s, fork_mig, args.timeout, native_failed_check(ctx, baseline))
        if ok and old_version and detail == old_version and not ctx["marker"]:
            ok, detail = False, "port %d still answers with the old version %s" % (s["port"], detail)
        elif ok and release.tag.lstrip("v") not in detail and "improved" not in detail and not detail.startswith("http-"):
            warn("ErsatzTV reports version %s, expected %s" % (detail, release.tag))
        if not ok:
            log = journal_tail(ctx["unit"], since)
            info("    start-up check failed: %s" % detail)
            if log:
                info("    last log lines:\n" + "\n".join("      " + l for l in log.splitlines()[-25:]))
            if args.no_auto_rollback:
                state["status"] = "failed"
                save_state(args, state)
                raise Abort("left the fork installed (--no-auto-rollback); run `rollback` to undo")
            step("Rolling back")
            run(["systemctl", "stop", ctx["unit"]], check=False)
            wait_stopped(install, 90)
            aside = swap_back_native(install, swap["previous_dir"], swap["moved"], stamp)
            restored = restore_database(state)
            start_native(ctx)
            state["status"] = "rolled-back"
            state["failed_build"] = aside
            save_state(args, state)
            raise Abort("conversion failed and was undone: the previous build is running again%s. "
                        "The failed build is in %s; please report the log above."
                        % (" with the database from before" if restored else "", aside))

        state["status"] = "done"
        state["new_version"] = detail
        save_state(args, state)
        step("Done: %s is running ersatztv-improved (%s)" % (ctx["unit"], detail))
        info("Backup         : %s" % backup)
        info("Previous build : %s (delete it once you're happy)" % swap["previous_dir"])
        info("Undo           : sudo python3 %s rollback" % os.path.abspath(sys.argv[0]))
        return 0
    finally:
        shutil.rmtree(release.tmp, ignore_errors=True)


def convert_docker(args, c):
    name = c["Name"].lstrip("/")
    s = container_settings(c, args.config_dir)
    old_image = c["Config"]["Image"]
    comp = compose_info(c)
    step("Found container %s (%s)%s" % (name, old_image, " from docker compose" if comp else ""))
    info("    config folder : %s" % s["config_dir"])
    info("    database      : %s" % ("MySQL" if s["provider"] == "MySql" else s["db_path"]))
    running = c.get("State", {}).get("Running")
    old_version = get_version(s["port"], s["base_url"]) if running and s.get("port_published") else None
    if old_version:
        info("    running       : %s" % old_version)

    step("Getting the fork release")
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    tag = args.tag
    if not tag and not args.offline:
        tag = get_release(args.repo, None, token)["tag_name"]
    image = args.image or fork_image(args.repo, tag)
    info("    image         : %s" % image)
    migrations = None
    if tag and not args.offline:
        migrations = fork_migrations_from_github(args.repo, tag, token)
    applied = applied_migrations(s)
    pending = check_compat(applied, migrations, s["provider"], args)
    fork_mig = pending[-1] if pending else None
    info("    database      : compatible, %d migration(s) to apply" % len(pending))
    ctx = {"settings": s, "backup_files": [f for f in (comp or {}).get("files", [])]}
    need = disk_check(args, ctx)
    info("    backup needs  : about %s in %s" % (human(need), args.backup_dir))
    if args.dry_run:
        step("Dry run: nothing was changed")
        return 0
    confirm(args, "\nPull %s, stop %s and recreate it with the fork?" % (image, name))

    step("Pulling %s" % image)
    p = run(["docker", "pull", image], check=False, capture=False)
    if p.returncode != 0:
        raise Abort("could not pull %s. If the package is private on GitHub, make it public "
                    "(GitHub > Packages > ersatztv-improved > Package settings) or `docker login ghcr.io`." % image)
    stamp = now_stamp()
    image_cfg = (docker_inspect(c["Image"]) or {}).get("Config", {})

    step("Stopping %s" % name)
    docker("stop", "-t", "60", name)
    step("Backing up")
    backup = make_backup(args, ctx, stamp)
    state = {"kind": "docker", "stamp": stamp, "backup_dir": backup, "container": name,
             "old_image": old_image, "image": image, "settings": s, "tag": tag,
             "compose": comp, "status": "started"}
    with open(os.path.join(backup, "container-inspect.json"), "w") as fh:
        json.dump(c, fh, indent=2)
    save_state(args, state)

    step("Recreating %s" % name)
    old_name = "%s-stock-%s" % (name, stamp)
    if comp:
        cfile = next((f for f in comp["files"] if os.path.exists(f)), None)
        if not cfile:
            raise Abort("compose file %s not found" % comp["files"])
        shutil.copy2(cfile, cfile + ".before-fork-" + stamp)
        state["compose_file"] = cfile
        compose_set_image(cfile, comp["service"], image)
        save_state(args, state)
        cmd = ["docker", "compose", "-p", comp["project"]]
        for f in comp["files"]:
            cmd += ["-f", f]
        p = run(cmd + ["up", "-d", comp["service"]], check=False, capture=False)
        if p.returncode != 0:
            os.replace(cfile + ".before-fork-" + stamp, cfile)
            run(cmd + ["up", "-d", comp["service"]], check=False, capture=False)
            raise Abort("docker compose failed; restored the compose file and started the old container")
    else:
        args_ = run_args_from_inspect(c, image_cfg, image)
        state["run_args"] = args_
        docker("rename", name, old_name)
        state["old_container"] = old_name
        save_state(args, state)
        p = run(["docker"] + args_, check=False)
        if p.returncode != 0:
            docker("rm", "-f", name, check=False)
            docker("rename", old_name, name)
            docker("start", name, check=False)
            raise Abort("docker run failed (%s); the old container is running again" % p.stderr.strip())

    step("Starting")

    def failed():
        st = docker_inspect(name) or {}
        if st.get("State", {}).get("Status") in ("exited", "dead") or st.get("RestartCount", 0) > 0:
            return "the container stopped (docker logs %s)" % name
        return None

    if s.get("port_published"):
        ok, detail = wait_healthy(s, fork_mig, args.timeout, failed)
    else:
        warn("the UI port is not published on the host; only checking the database")
        ok, detail = wait_healthy(dict(s, port=0), fork_mig, args.timeout, failed) if fork_mig else (True, "unknown")
        if not ok and "did not answer" in detail:
            ok = True
    if not ok:
        info("    start-up check failed: %s" % detail)
        info(run(["docker", "logs", "--tail", "25", name], check=False).stdout or "")
        if args.no_auto_rollback:
            raise Abort("left the fork container in place (--no-auto-rollback); run `rollback` to undo")
        step("Rolling back")
        rollback_docker(state, restore_db=True)
        state["status"] = "rolled-back"
        save_state(args, state)
        raise Abort("conversion failed and was undone; the stock container is running again")
    state["status"] = "done"
    save_state(args, state)
    step("Done: %s runs %s (%s)" % (name, image, detail))
    info("Backup : %s" % backup)
    if not comp:
        info("Old container kept as %s (docker rm it once you're happy)" % old_name)
    return 0


def rollback_docker(state, restore_db):
    name = state["container"]
    docker("stop", "-t", "60", name, check=False)
    if restore_db:
        restore_database(state)
    comp = state.get("compose")
    if comp and state.get("compose_file"):
        backup = state["compose_file"] + ".before-fork-" + state["stamp"]
        if os.path.exists(backup):
            shutil.copy2(backup, state["compose_file"])
        else:
            compose_set_image(state["compose_file"], comp["service"], state["old_image"])
        cmd = ["docker", "compose", "-p", comp["project"]]
        for f in comp["files"]:
            cmd += ["-f", f]
        run(cmd + ["up", "-d", comp["service"]], check=False, capture=False)
    elif state.get("old_container"):
        docker("rm", "-f", name, check=False)
        docker("rename", state["old_container"], name)
        docker("start", name)


def cmd_rollback(args):
    if os.geteuid() != 0:
        raise Abort("run this with sudo")
    state = load_state(args)
    if state.get("status") == "rolled-back":
        raise Abort("the conversion from %s was already rolled back" % state.get("stamp"))
    step("Rolling back the conversion from %s (%s)" % (state["stamp"], state.get("tag")))
    restore_db = args.restore_db
    if restore_db:
        info("    the database will be restored from %s; changes made since then are lost" % state["backup_dir"])
    else:
        info("    keeping the current database (the stock build ignores the fork's extra columns)")
        info("    filler presets using the fork-only kinds (break bumpers, up next) will not work in stock")
    confirm(args, "Go ahead?")
    stamp = now_stamp()
    if state["kind"] == "docker":
        rollback_docker(state, restore_db)
    else:
        install = state["install_dir"]
        unit = state.get("unit")
        if unit:
            run(["systemctl", "stop", unit])
        if not wait_stopped(install, 90):
            raise Abort("ErsatzTV is still running from %s; stop it first" % install)
        aside = swap_back_native(install, state["previous_dir"], state.get("moved", []), stamp)
        info("    fork build moved to %s" % aside)
        state["rolled_back_build"] = aside
        if restore_db:
            restore_database(state)
        if unit:
            run(["systemctl", "start", unit])
            ok, detail = wait_healthy(state["settings"], None, args.timeout)
            info("    %s" % ("running: " + detail if ok else "WARNING: " + detail))
    state["status"] = "rolled-back"
    write_private_json(os.path.join(state["backup_dir"], "state.json"), state)
    step("Rolled back")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Convert a stock ErsatzTV install to ersatztv-improved (and back) without losing data.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="examples:\n"
               "  sudo python3 etv_convert_to_fork.py status\n"
               "  sudo python3 etv_convert_to_fork.py convert --dry-run\n"
               "  sudo python3 etv_convert_to_fork.py convert\n"
               "  sudo python3 etv_convert_to_fork.py convert --tag v26.15.0-improved.2   # update the fork\n"
               "  sudo python3 etv_convert_to_fork.py rollback [--restore-db]\n")
    ap.add_argument("command", nargs="?", default="convert", choices=["convert", "rollback", "status"])
    ap.add_argument("--install-dir", default=DEFAULT_INSTALL, help="ErsatzTV install folder (default %(default)s)")
    ap.add_argument("--service", help="systemd unit that runs ErsatzTV (found automatically)")
    ap.add_argument("--config-dir", help="ErsatzTV config folder (found automatically)")
    ap.add_argument("--container", help="Docker container name, for Docker installs")
    ap.add_argument("--repo", default=DEFAULT_REPO, help="fork repository (default %(default)s)")
    ap.add_argument("--tag", help="fork release tag (default: the latest release)")
    ap.add_argument("--tarball", help="use a downloaded release .tar.gz instead of GitHub")
    ap.add_argument("--target", choices=["linux-x64", "linux-musl-x64", "linux-arm64"], help="release build to use")
    ap.add_argument("--image", help="Docker image to use (default ghcr.io/<repo>:<tag>)")
    ap.add_argument("--backup-dir", default=DEFAULT_BACKUP_ROOT, help="where backups go (default %(default)s)")
    ap.add_argument("--full-backup", action="store_true", help="also back up caches, search index and artwork")
    ap.add_argument("--skip-db-backup", action="store_true", help="MySQL without mysqldump: you backed it up yourself")
    ap.add_argument("--timeout", type=int, default=300, help="seconds to wait for the fork to start (default %(default)s)")
    ap.add_argument("--no-auto-rollback", action="store_true", help="leave the fork in place if the start-up check fails")
    ap.add_argument("--restore-db", action="store_true", help="rollback: also restore the database from the backup")
    ap.add_argument("--state", help="rollback: state.json of the conversion to undo (default: the last one)")
    ap.add_argument("--offline", action="store_true", help="do not contact GitHub (needs --tarball)")
    ap.add_argument("--force", action="store_true", help="skip the database compatibility check")
    ap.add_argument("--dry-run", action="store_true", help="check everything, change nothing")
    ap.add_argument("-y", "--yes", action="store_true", help="do not ask for confirmation")
    args = ap.parse_args(argv)
    if args.offline and args.command == "convert" and not args.tarball and not args.container:
        ap.error("--offline needs --tarball")
    try:
        if args.command == "status":
            return cmd_status(args)
        if args.command == "rollback":
            return cmd_rollback(args)
        return cmd_convert(args)
    except Abort as e:
        print("\nERROR: %s" % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
