#!/usr/bin/env python3
"""
Get hardware transcoding (Intel QSV / VAAPI, AMD VAAPI, NVIDIA NVENC) working for
ErsatzTV on Ubuntu, and install the ErsatzTV-ffmpeg build it asks for.

    sudo python3 etv_hardware.py check     # find out what's wrong, change nothing
    sudo python3 etv_hardware.py fix       # fix it

"check" looks at:
  - the GPUs and /dev/dri render devices on this machine and their kernel drivers
  - whether the user ErsatzTV runs as may open those devices (render/video groups)
  - the VA-API driver and Intel QSV runtime packages
  - the ffmpeg ErsatzTV is set to use and its version against the build ErsatzTV wants
  - the FFmpeg profiles that ask for hardware acceleration and their device
  - real test encodes, run as the ErsatzTV user, for QSV, VAAPI and NVENC

"fix" then:
  1. installs the ErsatzTV-ffmpeg build your ErsatzTV is pinned to (checksums
     verified) in /opt/ersatztv-ffmpeg/<tag>, with /opt/ersatztv-ffmpeg/current
     pointing at it
  2. installs the GPU packages that are missing (Intel: iHD VA-API driver, oneVPL
     and Media SDK QSV runtimes; AMD: Mesa VA-API driver; vainfo)
  3. adds the ErsatzTV user to the render and video groups
  4. stops ErsatzTV, points Settings > FFmpeg at the new ffmpeg/ffprobe, and
     starts it again
  5. runs the tests again and says which acceleration to pick in your profiles
     (--use-vaapi switches QSV profiles to VAAPI when only VAAPI works)

Python 3.8+, standard library only.
"""

import argparse
import glob
import hashlib
import json
import os
import pwd
import grp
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

DEFAULT_INSTALL = "/opt/ersatztv"
FFMPEG_ROOT = os.environ.get("ETV_HW_FFMPEG_ROOT", "/opt/ersatztv-ffmpeg")
SYSFS = os.environ.get("ETV_HW_SYSFS", "/sys")
DEVROOT = os.environ.get("ETV_HW_DEV", "/dev")
UNIT_DIRS = (os.environ.get("ETV_CONVERT_UNIT_DIRS") or
             "/etc/systemd/system:/run/systemd/system:/usr/local/lib/systemd/system:/lib/systemd/system:/usr/lib/systemd/system").split(":")
MARKER = ".ersatztv-improved.json"
FORK_REPO = "Sylveondev/ersatztv-improved"
STOCK_REPO = "ErsatzTV/legacy"
VENDORS = {"0x8086": "intel", "0x1002": "amd", "0x10de": "nvidia"}
VA_DRIVER_DIRS = ["/usr/lib/x86_64-linux-gnu/dri", "/usr/lib/aarch64-linux-gnu/dri", "/usr/lib/dri", "/usr/lib64/dri"]
HW_ACCEL = {0: "None", 1: "Qsv", 2: "Nvenc", 3: "Vaapi", 4: "VideoToolbox", 5: "Amf", 6: "V4l2m2m", 7: "Rkmpp", 8: "Vulkan"}
VAAPI_DRIVER = {0: "Default", 1: "iHD", 2: "i965", 3: "RadeonSI", 4: "Nouveau"}


class Abort(Exception):
    pass


def info(msg=""):
    print(msg, flush=True)


def step(msg):
    print("\n==> " + msg, flush=True)


def good(msg):
    print("  [ok]   " + msg, flush=True)


def bad(msg):
    print("  [FIX]  " + msg, flush=True)


def note(msg):
    print("  [info] " + msg, flush=True)


def run(cmd, check=False, env=None, timeout=60, input_text=None):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True,
                           env=env, timeout=timeout, input=input_text)
    except FileNotFoundError:
        p = subprocess.CompletedProcess(cmd, 127, "", "%s: not found" % cmd[0])
    except subprocess.TimeoutExpired:
        p = subprocess.CompletedProcess(cmd, 124, "", "timed out after %ds" % timeout)
    if check and p.returncode != 0:
        raise Abort("%s failed: %s" % (" ".join(shlex.quote(c) for c in cmd), (p.stderr or p.stdout).strip()[-800:]))
    return p


# ----------------------------------------------------------------------------
# where ErsatzTV is and how it runs

def read_json(path):
    try:
        with open(path, encoding="utf-8-sig") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def find_unit(install, wanted=None):
    if wanted:
        return wanted if wanted.endswith(".service") else wanted + ".service"
    real = os.path.realpath(install)
    for d in UNIT_DIRS:
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            if not name.endswith(".service"):
                continue
            try:
                text = open(os.path.join(d, name), encoding="utf-8", errors="replace").read()
            except OSError:
                continue
            for line in text.splitlines():
                line = line.strip()
                if line.startswith("ExecStart="):
                    try:
                        exe = shlex.split(line.split("=", 1)[1].lstrip("@-:+!"))[0]
                    except (ValueError, IndexError):
                        continue
                    if os.path.realpath(exe).startswith(real.rstrip("/") + "/"):
                        return name
    return None


def unit_show(unit, props):
    p = run(["systemctl", "show", unit, "--no-pager"] + ["-p" + x for x in props])
    out = {}
    for line in (p.stdout or "").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


def env_file(path):
    env = {}
    try:
        for line in open(path, encoding="utf-8", errors="replace"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip("'\"")
    except OSError:
        pass
    return env


def service_context(args):
    install = args.install_dir
    if not os.path.isfile(os.path.join(install, "ErsatzTV")) and install == DEFAULT_INSTALL \
            and os.path.isfile("/opt/ErsatzTV/ErsatzTV"):
        install = "/opt/ErsatzTV"
    unit = find_unit(install, args.service)
    ctx = {"install": install, "unit": unit, "user": "root", "env": {}}
    if unit:
        p = unit_show(unit, ["User", "Group", "Environment", "EnvironmentFiles", "ActiveState", "FragmentPath",
                             "SupplementaryGroups", "DeviceAllow", "PrivateDevices"])
        ctx["props"] = p
        ctx["user"] = p.get("User") or "root"
        for line in (p.get("EnvironmentFiles") or "").split("\n"):
            path = line.strip().split(" (")[0]
            if path:
                ctx["env"].update(env_file(path))
        try:
            for item in shlex.split(p.get("Environment") or ""):
                if "=" in item:
                    k, v = item.split("=", 1)
                    ctx["env"][k] = v
        except ValueError:
            pass
    try:
        pw = pwd.getpwnam(ctx["user"])
        ctx["home"] = ctx["env"].get("HOME") or pw.pw_dir
    except KeyError:
        ctx["home"] = ctx["env"].get("HOME") or "/root"
    cfg = args.config_dir or ctx["env"].get("ETV_CONFIG_FOLDER")
    if not cfg or not os.path.isdir(cfg):
        data = ctx["env"].get("XDG_DATA_HOME") or os.path.join(ctx["home"], ".local", "share")
        cfg = os.path.join(data, "ersatztv")
    ctx["config"] = cfg
    ctx["db"] = os.path.join(cfg, "ersatztv.sqlite3")
    settings = {}
    for name in ("appsettings.json", "appsettings.Production.json"):
        d = read_json(os.path.join(install, name))
        if isinstance(d, dict):
            settings.update({k.lower(): v for k, v in d.items()})
    provider = next((v for k, v in ctx["env"].items() if k.lower() == "provider"), None) or settings.get("provider") or "Sqlite"
    ctx["provider"] = provider
    ctx["marker"] = read_json(os.path.join(install, MARKER))
    return ctx


# ----------------------------------------------------------------------------
# GPUs

def gpus():
    out = []
    for node in sorted(glob.glob(os.path.join(SYSFS, "class", "drm", "renderD*"))):
        dev = os.path.join(node, "device")
        name = os.path.basename(node)

        def rd(f):
            try:
                return open(os.path.join(dev, f)).read().strip()
            except OSError:
                return ""
        vendor = rd("vendor")
        driver = os.path.basename(os.path.realpath(os.path.join(dev, "driver"))) if os.path.exists(os.path.join(dev, "driver")) else ""
        out.append({"node": os.path.join(DEVROOT, "dri", name), "vendor": VENDORS.get(vendor, vendor or "unknown"),
                    "pci_id": "%s:%s" % (vendor[2:], rd("device")[2:]), "driver": driver})
    return out


def lspci_gpus():
    p = run(["lspci", "-nn"])
    return [l.strip() for l in (p.stdout or "").splitlines() if re.search(r"VGA|3D|Display", l)]


def user_groups(user):
    try:
        pw = pwd.getpwnam(user)
    except KeyError:
        return set()
    names = {g.gr_name for g in grp.getgrall() if user in g.gr_mem}
    try:
        names.add(grp.getgrgid(pw.pw_gid).gr_name)
    except KeyError:
        pass
    return names


def node_access(node, user):
    """Can `user` open the device by its owner/group/mode?"""
    try:
        st = os.stat(node)
    except OSError:
        return False, "missing"
    try:
        pw = pwd.getpwnam(user)
    except KeyError:
        return False, "no such user"
    if pw.pw_uid == 0 or st.st_uid == pw.pw_uid:
        return True, ""
    try:
        group = grp.getgrgid(st.st_gid).gr_name
    except KeyError:
        group = str(st.st_gid)
    if group in user_groups(user) and st.st_mode & 0o060 == 0o060:
        return True, group
    if st.st_mode & 0o006 == 0o006:
        return True, ""
    return False, group


# ----------------------------------------------------------------------------
# packages

def pkg_installed(name):
    p = run(["dpkg-query", "-W", "-f=${Status}", name])
    return p.returncode == 0 and "install ok installed" in p.stdout


def pkg_available(name):
    p = run(["apt-cache", "policy", name])
    m = re.search(r"Candidate:\s*(\S+)", p.stdout or "")
    return bool(m and m.group(1) != "(none)")


def wanted_packages(vendors):
    """(package or alternatives, why) the GPUs present need."""
    want = []
    if "intel" in vendors:
        want.append((["intel-media-va-driver-non-free", "intel-media-va-driver"], "Intel VA-API driver (iHD)"))
        want.append((["libmfx-gen1.2", "libmfx-gen1"], "Intel QSV runtime for 11th gen / Arc and newer (oneVPL)"))
        want.append((["libmfx1"], "Intel QSV runtime for 6th-10th gen (Media SDK)"))
        want.append((["libvpl2"], "oneVPL dispatcher"))
        want.append((["i965-va-driver-shaders", "i965-va-driver"], "Intel VA-API driver for 4th gen and older (i965)"))
    if "amd" in vendors:
        want.append((["mesa-va-drivers"], "AMD VA-API driver (radeonsi)"))
    if "intel" in vendors or "amd" in vendors:
        want.append((["vainfo"], "vainfo (ErsatzTV uses it to read what the GPU can do)"))
    return want


# ----------------------------------------------------------------------------
# ffmpeg

def db_connect(ctx, write=False):
    if ctx["provider"] != "Sqlite":
        return None
    if not os.path.exists(ctx["db"]):
        return None
    if write:
        return sqlite3.connect(ctx["db"], timeout=30)
    return sqlite3.connect("file:%s?mode=ro" % urllib.request.pathname2url(ctx["db"]), uri=True, timeout=30)


def configured_ffmpeg(ctx):
    con = db_connect(ctx)
    if not con:
        return None, None
    try:
        rows = dict(con.execute('SELECT "Key", "Value" FROM "ConfigElement" WHERE "Key" IN (?, ?)',
                                ("ffmpeg.ffmpeg_path", "ffmpeg.ffprobe_path")).fetchall())
    except sqlite3.Error:
        rows = {}
    finally:
        con.close()
    return rows.get("ffmpeg.ffmpeg_path"), rows.get("ffmpeg.ffprobe_path")


def hw_profiles(ctx):
    con = db_connect(ctx)
    if not con:
        return []
    try:
        cols = [r[1] for r in con.execute('PRAGMA table_info("FFmpegProfile")')]
        if "HardwareAcceleration" not in cols:
            return []
        sel = ['"Id"', '"Name"', '"HardwareAcceleration"',
               '"VaapiDevice"' if "VaapiDevice" in cols else "NULL",
               '"VaapiDriver"' if "VaapiDriver" in cols else "0"]
        rows = con.execute('SELECT %s FROM "FFmpegProfile"' % ", ".join(sel)).fetchall()
    except sqlite3.Error:
        return []
    finally:
        con.close()
    return [{"id": r[0], "name": r[1], "accel": HW_ACCEL.get(r[2], str(r[2])), "accel_id": r[2],
             "device": r[3] or "", "driver": VAAPI_DRIVER.get(r[4], str(r[4]))} for r in rows]


def ffmpeg_version(path, env=None):
    p = run([path, "-hide_banner", "-version"], env=env, timeout=20)
    m = re.match(r"\S+ version (\S+)", (p.stdout or "").strip())
    return m.group(1) if m else None


def as_user(ctx, cmd, extra_env=None):
    env = dict(os.environ)
    env.update(ctx["env"])
    env["HOME"] = ctx["home"]
    if extra_env:
        env.update(extra_env)
    if os.geteuid() == 0 and ctx["user"] != "root":
        keep = ["%s=%s" % (k, v) for k, v in env.items() if k.startswith(("ETV_", "LIBVA_", "HOME"))]
        return ["runuser", "-u", ctx["user"], "--", "env"] + keep + cmd, env
    return cmd, env


def test_encode(ctx, ffmpeg, accel, device, extra_env=None):
    tail = ["-f", "lavfi", "-i", "nullsrc=s=640x360", "-t", "1"]
    if accel == "qsv":
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-qsv_device", device,
               "-init_hw_device", "qsv=hw", "-filter_hw_device", "hw"] + tail + ["-vf", "format=nv12", "-c:v", "h264_qsv", "-f", "null", "-"]
    elif accel == "vaapi":
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-vaapi_device", device] + tail + \
              ["-vf", "format=nv12,hwupload", "-c:v", "h264_vaapi", "-f", "null", "-"]
    else:
        cmd = [ffmpeg, "-hide_banner", "-loglevel", "error"] + tail + ["-c:v", "h264_nvenc", "-f", "null", "-"]
    cmd, env = as_user(ctx, cmd, extra_env)
    p = run(cmd, env=env, timeout=60)
    err = (p.stderr or p.stdout or "").strip().splitlines()
    return p.returncode == 0, (err[-1] if err else "")


# VA-API drivers worth trying per GPU vendor, as libva names them
VA_DRIVERS = {"intel": ["iHD", "i965"], "amd": ["radeonsi"]}
# ErsatzTV's VaapiDriver values for those names
VA_DRIVER_ENUM = {"iHD": 1, "i965": 2, "radeonsi": 3}
PROFILE_DRIVER_KEY = {"Default": "vaapi", "iHD": "vaapi:iHD", "i965": "vaapi:i965", "RadeonSI": "vaapi:radeonsi"}


def run_tests(ctx, ffmpeg, gpu_list):
    """Try each acceleration that fits a GPU.

    Returns {(test, node): (ok, err, env_needed)}, where test is qsv, nvenc,
    vaapi (libva picks the driver, like ErsatzTV's "Default") or vaapi:<driver>.
    """
    results = {}
    va_dir = next((d for d in VA_DRIVER_DIRS if glob.glob(os.path.join(d, "*_drv_video.so"))), None)
    for g in gpu_list:
        tests = {"intel": ["qsv", "vaapi"], "amd": ["vaapi"], "nvidia": ["nvenc"]}.get(g["vendor"], [])
        tests = tests + ["vaapi:" + d for d in VA_DRIVERS.get(g["vendor"], [])]
        for test in tests:
            key = (test, g["node"] if test != "nvenc" else "")
            if key in results:
                continue
            accel, _, driver = test.partition(":")
            base_env = {"LIBVA_DRIVER_NAME": driver} if driver else {}
            ok, err = test_encode(ctx, ffmpeg, accel, g["node"], base_env)
            env_needed = None
            if not ok and accel in ("qsv", "vaapi") and va_dir and "LIBVA_DRIVERS_PATH" not in ctx["env"]:
                ok2, _ = test_encode(ctx, ffmpeg, accel, g["node"], dict(base_env, LIBVA_DRIVERS_PATH=va_dir))
                if ok2:
                    ok, err, env_needed = True, "", {"LIBVA_DRIVERS_PATH": va_dir}
            results[key] = (ok, err, env_needed)
    return results


def driver_fixes(profiles, tests, gl):
    """VAAPI profiles whose driver fails where another driver works: [(profile, driver)]."""
    out = []
    for p in profiles:
        if p["accel"] != "Vaapi" or not tests:
            continue
        node = p["device"] or (gl[0]["node"] if gl else "")
        result = tests.get((PROFILE_DRIVER_KEY.get(p["driver"], "vaapi"), node))
        better = working_vaapi_driver(tests, node)
        if result and not result[0] and better:
            out.append((p, better))
    return out


def working_vaapi_driver(tests, node):
    """The preferred VA-API driver that works on node (iHD before i965), e.g. 'i965'."""
    order = [d for ds in VA_DRIVERS.values() for d in ds]
    for drv in order:
        r = tests.get(("vaapi:" + drv, node))
        if r and r[0]:
            return drv
    return None


# ----------------------------------------------------------------------------
# ErsatzTV-ffmpeg download

def http_get(url, dest=None, token=None):
    req = urllib.request.Request(url, headers={"User-Agent": "etv-hardware"})
    if token and "api.github.com" in url:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            if dest is None:
                return resp.read()
            with open(dest, "wb") as out:
                shutil.copyfileobj(resp, out, 1 << 20)
            return None
    except (urllib.error.URLError, OSError) as e:
        raise Abort("download failed: %s (%s)" % (url, e))


def pin_for(ctx, args):
    """The ErsatzTV-ffmpeg build this ErsatzTV wants, from its own source tree."""
    if args.ffmpeg_tag:
        return {"tag": args.ffmpeg_tag, "sha256sums": None}
    ref = ctx["marker"].get("tag") if ctx["marker"] else None
    repo = FORK_REPO if ctx["marker"] else STOCK_REPO
    for r in ([ref] if ref else []) + ["main"]:
        try:
            data = http_get("https://raw.githubusercontent.com/%s/%s/.github/ffmpeg.json" % (repo, r))
            pin = json.loads(data)
            pin["from"] = "%s@%s" % (repo, r)
            return pin
        except (Abort, ValueError):
            continue
    raise Abort("could not read the ffmpeg pin from GitHub; pass --ffmpeg-tag (e.g. 9.1-acf39f08-develop)")


def asset_name(tag, arch):
    version = tag.split("-", 1)[0]
    m = re.search(r"-([0-9a-f]{8})-develop$", tag)
    extra = "etv.dev." + m.group(1) if m else "etv." + tag.split("-", 1)[1]
    series = ".".join(version.split(".")[:2])
    return "ffmpeg-n%s-%s-%s-gpl-%s.tar.xz" % (version, extra, arch, series)


def release_repo(tag):
    return "ErsatzTV/ffmpeg-develop-builds" if tag.endswith("-develop") else "ErsatzTV/ErsatzTV-ffmpeg"


def install_ffmpeg(pin, arch):
    tag = pin["tag"]
    target = os.path.join(FFMPEG_ROOT, tag)
    if os.path.isfile(os.path.join(target, "bin", "ffmpeg")):
        note("ErsatzTV-ffmpeg %s is already in %s" % (tag, target))
    else:
        repo = release_repo(tag)
        base = "https://github.com/%s/releases/download/%s/" % (repo, tag)
        asset = asset_name(tag, arch)
        os.makedirs(FFMPEG_ROOT, exist_ok=True)
        tmp = tempfile.mkdtemp(prefix=".dl-", dir=FFMPEG_ROOT)
        try:
            info("    downloading %s" % asset)
            sums = http_get(base + "SHA256SUMS")
            if pin.get("sha256sums") and hashlib.sha256(sums).hexdigest() != pin["sha256sums"]:
                raise Abort("SHA256SUMS for %s does not match the hash ErsatzTV pins; not installing" % tag)
            want = None
            for line in sums.decode().splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[1].lstrip("*") == asset:
                    want = parts[0]
            if not want:
                raise Abort("%s is not in the %s release" % (asset, tag))
            path = os.path.join(tmp, asset)
            http_get(base + asset, path)
            h = hashlib.sha256()
            with open(path, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            if h.hexdigest() != want:
                raise Abort("downloaded %s does not match its checksum; try again" % asset)
            good("checksum verified")
            x = os.path.join(tmp, "x")
            os.mkdir(x)
            with tarfile.open(path) as tf:
                if hasattr(tarfile, "data_filter"):
                    tf.extractall(x, filter="data")
                else:
                    for m in tf.getmembers():
                        if m.name.startswith("/") or ".." in m.name.split("/"):
                            raise Abort("unsafe path in archive: " + m.name)
                    tf.extractall(x)
            top = [d for d in os.listdir(x) if os.path.isdir(os.path.join(x, d))]
            if len(top) != 1 or not os.path.isfile(os.path.join(x, top[0], "bin", "ffmpeg")):
                raise Abort("unexpected archive layout in %s" % asset)
            for b in ("ffmpeg", "ffprobe"):
                os.chmod(os.path.join(x, top[0], "bin", b), 0o755)
            os.rename(os.path.join(x, top[0]), target)
            os.chmod(target, 0o755)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        good("installed ErsatzTV-ffmpeg %s in %s" % (tag, target))
    current = os.path.join(FFMPEG_ROOT, "current")
    tmp_link = current + ".new"
    if os.path.lexists(tmp_link):
        os.remove(tmp_link)
    os.symlink(tag, tmp_link)
    os.replace(tmp_link, current)
    return os.path.join(current, "bin", "ffmpeg"), os.path.join(current, "bin", "ffprobe")


def machine_arch():
    m = os.uname().machine.lower()
    if m in ("x86_64", "amd64"):
        return "linux64"
    if m in ("aarch64", "arm64"):
        return "linuxarm64"
    raise Abort("no ErsatzTV-ffmpeg build for %s" % m)


# ----------------------------------------------------------------------------
# check

def diagnose(args, ctx):
    findings = {"packages": [], "groups": set(), "ffmpeg_update": False, "env": {}, "problems": 0}

    step("ErsatzTV")
    info("    install   : %s%s" % (ctx["install"], " (ersatztv-improved %s)" % ctx["marker"].get("tag") if ctx["marker"] else ""))
    info("    service   : %s, runs as %s" % (ctx["unit"] or "not found", ctx["user"]))
    info("    database  : %s" % (ctx["db"] if ctx["provider"] == "Sqlite" else ctx["provider"]))
    if ctx.get("props", {}).get("PrivateDevices") == "yes":
        bad("the service has PrivateDevices=yes, which hides /dev/dri; remove it from the unit")
        findings["problems"] += 1

    step("GPUs")
    gl = gpus()
    if not gl:
        bad("no /dev/dri render devices: this machine (or VM/container) has no GPU ErsatzTV can use")
        for line in lspci_gpus():
            note(line)
        note("in a VM, pass the GPU through; in LXC/Docker, pass /dev/dri into the container")
        findings["problems"] += 1
    for g in gl:
        info("    %s  %s GPU [%s], kernel driver %s" % (g["node"], g["vendor"], g["pci_id"], g["driver"] or "none"))
        if not g["driver"]:
            bad("%s has no kernel driver loaded" % g["node"])
            findings["problems"] += 1
        ok, group = node_access(g["node"], ctx["user"])
        if ok:
            good("%s can open %s" % (ctx["user"], g["node"]))
        else:
            bad("%s cannot open %s (needs the %s group)" % (ctx["user"], g["node"], group or "render"))
            findings["groups"].add(group if group and not group.isdigit() else "render")
            findings["problems"] += 1
    vendors = {g["vendor"] for g in gl}
    if "intel" not in vendors and any(p["accel"] == "Qsv" for p in hw_profiles(ctx)):
        bad("a profile uses QSV, but QSV only works on Intel GPUs and none was found%s"
            % (" (found %s)" % ", ".join(sorted(vendors)) if vendors else ""))
        findings["problems"] += 1

    step("Driver packages")
    if not shutil.which("dpkg-query"):
        note("not a Debian/Ubuntu system; skipping package checks")
    else:
        for alts, why in wanted_packages(vendors):
            have = next((a for a in alts if pkg_installed(a)), None)
            if have:
                good("%s (%s)" % (have, why))
                continue
            avail = next((a for a in alts if pkg_available(a)), None)
            if avail:
                bad("%s is not installed: %s" % (avail, why))
                findings["packages"].append(avail)
                findings["problems"] += 1
            else:
                note("%s not available from your apt sources (%s)%s" % (
                    alts[0], why, "; enable 'multiverse' for the non-free driver" if "non-free" in alts[0] else ""))

    step("ffmpeg")
    ffmpeg, ffprobe = configured_ffmpeg(ctx)
    try:
        pin = pin_for(ctx, args)
    except Abort as e:
        pin = None
        note(str(e))
    ffmpeg = args.ffmpeg or ffmpeg or shutil.which("ffmpeg")
    findings["ffmpeg"] = ffmpeg
    findings["pin"] = pin
    if not ffmpeg or not os.path.exists(ffmpeg):
        bad("ErsatzTV's ffmpeg path %s does not exist" % (ffmpeg or "(not set)"))
        findings["ffmpeg_update"] = True
        findings["problems"] += 1
    else:
        v = ffmpeg_version(ffmpeg)
        info("    ffmpeg    : %s (%s)" % (ffmpeg, v or "unknown version"))
        info("    ffprobe   : %s" % (ffprobe or "(not set)"))
        if pin:
            want = pin["tag"]
            m = re.search(r"-([0-9a-f]{8})-develop$", want)
            marker = ("etv.dev." + m.group(1)) if m else ("etv." + want.split("-", 1)[1])
            if v and marker in v and v.startswith(("n" + want.split("-")[0], want.split("-")[0])):
                good("ffmpeg is the ErsatzTV-ffmpeg build ErsatzTV wants (%s)" % want)
            else:
                bad("ffmpeg %s is not ErsatzTV-ffmpeg %s" % (v, want))
                findings["ffmpeg_update"] = True
                findings["problems"] += 1

    step("Hardware test encodes (as %s)" % ctx["user"])
    findings["tests"] = {}
    if ffmpeg and os.path.exists(ffmpeg) and gl:
        findings["tests"] = run_tests(ctx, ffmpeg, gl)
        for (test, node), (ok, err, env_needed) in sorted(findings["tests"].items()):
            accel, _, driver = test.partition(":")
            label = accel.upper() + (" with driver %s" % driver if driver else "") + (" on %s" % node if node else "")
            if ok and env_needed:
                bad("%s works only with %s set; `fix` adds it to the service" %
                    (label, " ".join("%s=%s" % kv for kv in env_needed.items())))
                findings["env"].update(env_needed)
                findings["problems"] += 1
            elif ok:
                good("%s works" % label)
            else:
                bad("%s fails: %s" % (label, err or "unknown error"))
        if findings["ffmpeg_update"] and not all(v[0] for v in findings["tests"].values()):
            note("these tests used your current ffmpeg; `fix` repeats them with ErsatzTV-ffmpeg")

    intel_nodes = [g["node"] for g in gl if g["vendor"] == "intel"]
    if intel_nodes and findings["tests"] and not any(
            r[0] for (t, n), r in findings["tests"].items() if n in intel_nodes and t != "nvenc"):
        findings["intel_all_fail"] = True
        bad("no Intel driver works. If this is a recent Intel GPU (Core Ultra, Lunar Lake, Arc B-series), "
            "Ubuntu's driver may be too old for it: `fix --intel-ppa` installs Intel's newer packages")
        findings["problems"] += 1

    step("FFmpeg profiles using hardware")
    profs = [p for p in hw_profiles(ctx) if p["accel"] != "None"]
    findings["profiles"] = profs
    if not profs:
        note("no profile uses hardware acceleration")
    findings["driver_fixes"] = driver_fixes(profs, findings["tests"], gl)
    for p in profs:
        dev = p["device"] or "(default)"
        info("    %-20s %s, device %s, driver %s" % (p["name"], p["accel"], dev, p["driver"]))
        fix = next((d for q, d in findings["driver_fixes"] if q is p), None)
        result = findings["tests"].get((PROFILE_DRIVER_KEY.get(p["driver"], "vaapi"), p["device"] or (gl[0]["node"] if gl else "")))
        if fix:
            bad("profile %s uses VAAPI driver %s, which fails on this GPU; driver %s works" % (p["name"], p["driver"], fix))
            findings["problems"] += 1
        elif p["accel"] == "Vaapi" and result and not result[0]:
            bad("profile %s: no VA-API driver works on its device" % p["name"])
            findings["problems"] += 1
        if p["device"] and p["accel"] in ("Qsv", "Vaapi") and not os.path.exists(p["device"]):
            bad("profile %s uses %s, which does not exist%s" % (
                p["name"], p["device"], "; use " + gl[0]["node"] if gl else ""))
            findings["problems"] += 1
    return findings


def recommend(findings, _nodes=None):
    tests = findings.get("tests", {})
    qsv = [n for (a, n), r in tests.items() if a == "qsv" and r[0]]
    vaapi = sorted({n for (a, n), r in tests.items() if a.startswith("vaapi") and r[0]})
    nvenc = [1 for (a, n), r in tests.items() if a == "nvenc" and r[0]]
    step("What to use")
    for p, drv in findings.get("driver_fixes", []):
        info("    profile %s: change the VAAPI driver to %s (`fix` does this)" % (p["name"], {"radeonsi": "RadeonSI"}.get(drv, drv)))
    if qsv:
        info("    QSV works on %s: in Settings > FFmpeg Profiles pick Hardware Acceleration 'Qsv' and device %s" % (qsv[0], qsv[0]))
    elif vaapi:
        drv = working_vaapi_driver(tests, vaapi[0])
        info("    VAAPI works on %s but QSV doesn't: pick Hardware Acceleration 'Vaapi', device %s%s" % (
            vaapi[0], vaapi[0], ", driver %s" % {"radeonsi": "RadeonSI"}.get(drv, drv) if drv else ""))
        if any(p["accel"] == "Qsv" for p in findings.get("profiles", [])):
            info("    (or run `fix --use-vaapi` to switch your QSV profiles over)")
    elif nvenc:
        info("    NVENC works: pick Hardware Acceleration 'Nvenc'")
    else:
        info("    no hardware encoder works yet; channels stream in software until the items marked [FIX] are fixed")
    return qsv, vaapi


# ----------------------------------------------------------------------------
# fix

def set_ffmpeg_paths(ctx, ffmpeg, ffprobe):
    con = db_connect(ctx, write=True)
    if not con:
        raise Abort("cannot open the database to set the ffmpeg path; set it in Settings > FFmpeg to %s" % ffmpeg)
    try:
        for key, value in (("ffmpeg.ffmpeg_path", ffmpeg), ("ffmpeg.ffprobe_path", ffprobe)):
            cur = con.execute('UPDATE "ConfigElement" SET "Value" = ? WHERE "Key" = ?', (value, key))
            if cur.rowcount == 0:
                con.execute('INSERT INTO "ConfigElement" ("Key", "Value") VALUES (?, ?)', (key, value))
        con.commit()
    finally:
        con.close()


def switch_profiles_to_vaapi(ctx, profiles, node, driver_name):
    driver = VA_DRIVER_ENUM.get(driver_name or "", 0)
    con = db_connect(ctx, write=True)
    try:
        for p in profiles:
            if p["accel"] == "Qsv":
                con.execute('UPDATE "FFmpegProfile" SET "HardwareAcceleration" = 3, "VaapiDevice" = ?, "VaapiDriver" = ? '
                            'WHERE "Id" = ?', (node, driver, p["id"]))
                good("profile %s now uses VAAPI on %s" % (p["name"], node))
        con.commit()
    finally:
        con.close()


def set_profile_drivers(ctx, fixes):
    con = db_connect(ctx, write=True)
    try:
        for p, drv in fixes:
            con.execute('UPDATE "FFmpegProfile" SET "VaapiDriver" = ? WHERE "Id" = ?', (VA_DRIVER_ENUM[drv], p["id"]))
            good("profile %s now uses VAAPI driver %s" % (p["name"], {"radeonsi": "RadeonSI"}.get(drv, drv)))
        con.commit()
    finally:
        con.close()


def add_intel_ppa():
    """Intel's own PPA for Ubuntu 24.04 and newer, with newer media drivers."""
    rel = {}
    try:
        for line in open("/etc/os-release"):
            if "=" in line:
                k, v = line.strip().split("=", 1)
                rel[k] = v.strip('"')
    except OSError:
        pass
    if rel.get("ID") != "ubuntu" or rel.get("VERSION_ID", "0") < "24.04":
        bad("Intel's PPA is for Ubuntu 24.04 and newer (this is %s %s); see https://dgpu-docs.intel.com"
            % (rel.get("ID", "?"), rel.get("VERSION_ID", "?")))
        return False
    run(["apt-get", "install", "-y", "software-properties-common"], timeout=600,
        env=dict(os.environ, DEBIAN_FRONTEND="noninteractive"))
    run(["add-apt-repository", "-y", "ppa:kobuk-team/intel-graphics"], check=True, timeout=600)
    run(["apt-get", "update"], timeout=600)
    pkgs = [p for p in ("intel-media-va-driver-non-free", "libmfx-gen1", "libvpl2", "libva2", "vainfo") if pkg_available(p)]
    p = run(["apt-get", "install", "-y"] + pkgs, timeout=1800, env=dict(os.environ, DEBIAN_FRONTEND="noninteractive"))
    if p.returncode != 0:
        bad("installing Intel's packages failed: %s" % (p.stderr or p.stdout).strip()[-400:])
        return False
    good("installed Intel's media packages from ppa:kobuk-team/intel-graphics")
    return True


def add_env_dropin(ctx, env):
    path = "/etc/systemd/system/%s.d/ersatztv-hardware.conf" % ctx["unit"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write("# written by etv_hardware.py\n[Service]\n")
        for k, v in env.items():
            fh.write("Environment=%s=%s\n" % (k, v))
    run(["systemctl", "daemon-reload"])
    ctx["env"].update(env)
    good("added %s to %s" % (", ".join(env), path))


def wait_up(ctx, timeout=120):
    port = int(ctx["env"].get("ETV_UI_PORT") or 8409)
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen("http://127.0.0.1:%d/api/version" % port, timeout=5).read()
            return True
        except urllib.error.HTTPError:
            return True
        except (urllib.error.URLError, OSError):
            time.sleep(2)
    return False


def cmd_fix(args, ctx):
    if os.geteuid() != 0:
        raise Abort("run this with sudo")
    findings = diagnose(args, ctx)
    gl = gpus()
    vendor = gl[0]["vendor"] if gl else None

    step("Fixing")
    if findings["packages"]:
        info("    installing %s" % " ".join(findings["packages"]))
        run(["apt-get", "update"], timeout=600)
        p = run(["apt-get", "install", "-y", "--no-install-recommends"] + findings["packages"],
                env=dict(os.environ, DEBIAN_FRONTEND="noninteractive"), timeout=1800)
        if p.returncode != 0:
            bad("apt-get install failed: %s" % (p.stderr or p.stdout).strip()[-500:])
        else:
            good("installed %s" % ", ".join(findings["packages"]))
    for group in sorted(findings["groups"]):
        if ctx["user"] == "root":
            continue
        run(["usermod", "-aG", group, ctx["user"]], check=True)
        good("added %s to the %s group" % (ctx["user"], group))
    if gl and ctx["user"] != "root":
        for group in ("render", "video"):
            try:
                grp.getgrnam(group)
            except KeyError:
                continue
            if group not in user_groups(ctx["user"]):
                run(["usermod", "-aG", group, ctx["user"]], check=True)
                good("added %s to the %s group" % (ctx["user"], group))

    if args.intel_ppa:
        if add_intel_ppa():
            findings["packages"].append("(intel ppa)")
    elif findings.get("intel_all_fail"):
        note("no Intel driver works yet; if this is a recent Intel GPU, run `fix --intel-ppa`")

    new_paths = None
    if findings.get("pin") and (findings["ffmpeg_update"] or args.reinstall_ffmpeg):
        new_paths = install_ffmpeg(findings["pin"], machine_arch())

    env_needed = dict(findings["env"])
    if new_paths and gl:
        # test the new build before switching ErsatzTV to it
        tests = run_tests(ctx, new_paths[0], gl)
        for r in tests.values():
            if r[2]:
                env_needed.update(r[2])
        findings["tests"] = tests
        findings["driver_fixes"] = driver_fixes(findings["profiles"], tests, gl)

    if env_needed and ctx["unit"]:
        add_env_dropin(ctx, env_needed)

    if ctx["unit"] and (new_paths or args.use_vaapi or env_needed or findings["groups"] or findings["packages"]
                        or findings.get("driver_fixes")):
        step("Restarting %s" % ctx["unit"])
        run(["systemctl", "stop", ctx["unit"]], check=True)
        try:
            if new_paths and ctx["provider"] != "Sqlite":
                note("set Settings > FFmpeg to %s and %s yourself (MySQL database)" % new_paths)
            elif new_paths:
                set_ffmpeg_paths(ctx, *new_paths)
                good("Settings > FFmpeg now uses %s" % new_paths[0])
            if findings.get("driver_fixes") and ctx["provider"] == "Sqlite":
                set_profile_drivers(ctx, findings["driver_fixes"])
            if args.use_vaapi and ctx["provider"] != "Sqlite":
                note("--use-vaapi only works with the SQLite database; change the profiles in the UI")
            elif args.use_vaapi:
                vaapi = sorted({n for (a, n), r in findings.get("tests", {}).items() if a.startswith("vaapi") and r[0]})
                qsv = [n for (a, n), r in findings.get("tests", {}).items() if a == "qsv" and r[0]]
                if qsv:
                    note("QSV works, so your QSV profiles were left alone")
                elif vaapi:
                    switch_profiles_to_vaapi(ctx, findings["profiles"], vaapi[0],
                                             working_vaapi_driver(findings["tests"], vaapi[0]))
                else:
                    note("VAAPI doesn't work either, so profiles were left alone")
        finally:
            run(["systemctl", "start", ctx["unit"]], check=True)
        if wait_up(ctx):
            good("ErsatzTV is running again")
        else:
            bad("ErsatzTV did not answer within 2 minutes; check `journalctl -u %s`" % ctx["unit"])
    elif new_paths:
        set_ffmpeg_paths(ctx, *new_paths)
        good("Settings > FFmpeg now uses %s; restart ErsatzTV" % new_paths[0])

    step("Checking again")
    args.ffmpeg = new_paths[0] if new_paths else None
    after = diagnose(args, ctx)
    recommend(after, [g["node"] for g in gl])
    if after["groups"] or after["packages"]:
        return 1
    return 0


def cmd_check(args, ctx):
    findings = diagnose(args, ctx)
    recommend(findings, [g["node"] for g in gpus()])
    if findings["problems"]:
        info("\nRun `sudo python3 %s fix` to fix the items marked [FIX]." % os.path.basename(sys.argv[0]))
        return 1
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check and fix hardware transcoding and ffmpeg for ErsatzTV.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="examples:\n  sudo python3 etv_hardware.py check\n"
                                        "  sudo python3 etv_hardware.py fix\n  sudo python3 etv_hardware.py fix --use-vaapi\n")
    ap.add_argument("command", nargs="?", default="check", choices=["check", "fix"])
    ap.add_argument("--install-dir", default=DEFAULT_INSTALL, help="ErsatzTV install folder (default %(default)s)")
    ap.add_argument("--service", help="systemd unit (found automatically)")
    ap.add_argument("--config-dir", help="ErsatzTV config folder (found automatically)")
    ap.add_argument("--ffmpeg", help="test this ffmpeg instead of the one ErsatzTV is set to")
    ap.add_argument("--ffmpeg-tag", help="ErsatzTV-ffmpeg release to install (default: the one ErsatzTV pins)")
    ap.add_argument("--reinstall-ffmpeg", action="store_true", help="install ErsatzTV-ffmpeg even if ffmpeg looks current")
    ap.add_argument("--use-vaapi", action="store_true", help="fix: switch QSV profiles to VAAPI if only VAAPI works")
    ap.add_argument("--intel-ppa", action="store_true",
                    help="fix: install newer Intel media drivers from Intel's PPA (Ubuntu 24.04+, recent Intel GPUs)")
    args = ap.parse_args(argv)
    try:
        ctx = service_context(args)
        return cmd_fix(args, ctx) if args.command == "fix" else cmd_check(args, ctx)
    except Abort as e:
        print("\nERROR: %s" % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
