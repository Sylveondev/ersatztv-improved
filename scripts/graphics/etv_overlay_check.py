#!/usr/bin/env python3
"""
Find out why an Up Next overlay (for example next-bumper.yml) doesn't show.

    sudo python3 etv_overlay_check.py
    sudo python3 etv_overlay_check.py --element next-bumper.yml

It reads ErsatzTV's database, channel guide and logs (it changes nothing) and
follows the overlay from start to finish:

  1. the graphics element file: found by ErsatzTV, readable, valid keys
  2. the Up Next filler preset: has the overlay picked
  3. the schedules, playouts and channels that use the preset
  4. the Up Next items already in each playout: do they carry the overlay?
     (items built before the overlay was picked don't)
  5. the channel guide at the next Up Next: what Epg[0] and Epg[1] will be
  6. ErsatzTV's logs: warnings about loading or drawing the element

and ends with the fix for whatever it found.

Python 3.8+, standard library only. SQLite databases only.
"""

import argparse
import datetime as dt
import glob
import json
import os
import pwd
import re
import shlex
import sqlite3
import subprocess
import sys
import urllib.request
import xml.etree.ElementTree as ET

DEFAULT_INSTALL = "/opt/ersatztv"
UNIT_DIRS = (os.environ.get("ETV_CONVERT_UNIT_DIRS") or
             "/etc/systemd/system:/run/systemd/system:/usr/local/lib/systemd/system:/lib/systemd/system:/usr/lib/systemd/system").split(":")
FILLER_NEXT = 9
STREAMING_MODES = {1: "MPEG-TS", 2: "HLS Direct", 4: "HLS Segmenter", 5: "MPEG-TS (Hybrid)"}
TEXT_KEYS = {"name", "epg_entries", "opacity_percent", "opacity_expression", "location", "horizontal_margin_percent",
             "vertical_margin_percent", "width_percent", "text_fit", "text_align", "z_index", "styles", "base_style",
             "include_fonts_from", "text"}
STYLE_KEYS = {"name", "font_size", "font_weight", "font_italic", "font_family", "text_color", "letter_spacing",
              "line_height", "halo_color", "halo_width", "halo_blur"}
LOG_PATTERNS = [
    ("Failed to load text graphics element", "ErsatzTV could not load the element file"),
    ("Failed to load graphics element YAML definition", "the element file is not valid YAML for a text element"),
    ("Failed to render graphics element YAML definition", "the {{ }} template in the element file has an error"),
    ("Failed to initialize text element", "the text was empty or could not be drawn (often: no guide entry, so Epg[1] is empty)"),
    ("include_fonts_from path", "include_fonts_from points at a folder that doesn't exist"),
    ("Failed to read graphics element", "the element file could not be read"),
]

problems = []


def info(msg=""):
    print(msg, flush=True)


def step(msg):
    print("\n==> " + msg, flush=True)


def good(msg):
    print("  [ok]   " + msg, flush=True)


def bad(msg, fix=None):
    print("  [!!]   " + msg, flush=True)
    problems.append((msg, fix))


def note(msg):
    print("  [info] " + msg, flush=True)


# ----------------------------------------------------------------------------
# where things are

def find_unit(install, wanted):
    if wanted:
        return wanted if wanted.endswith(".service") else wanted + ".service"
    real = os.path.realpath(install).rstrip("/") + "/"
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
                    if os.path.realpath(exe).startswith(real):
                        return name
    return None


def config_folder(args):
    if args.config_dir:
        return args.config_dir
    unit = find_unit(args.install_dir, args.service)
    env, user = {}, "root"
    if unit:
        p = subprocess.run(["systemctl", "show", unit, "--no-pager", "-pUser", "-pEnvironment", "-pEnvironmentFiles"],
                           stdout=subprocess.PIPE, universal_newlines=True)
        props = dict(l.split("=", 1) for l in p.stdout.splitlines() if "=" in l)
        user = props.get("User") or "root"
        for line in (props.get("EnvironmentFiles") or "").split("\n"):
            path = line.strip().split(" (")[0]
            if path and os.path.exists(path):
                for l in open(path, errors="replace"):
                    if "=" in l and not l.strip().startswith("#"):
                        k, v = l.strip().split("=", 1)
                        env[k.strip()] = v.strip().strip("'\"")
        try:
            for item in shlex.split(props.get("Environment") or ""):
                if "=" in item:
                    k, v = item.split("=", 1)
                    env[k] = v
        except ValueError:
            pass
    if env.get("ETV_CONFIG_FOLDER") and os.path.isdir(env["ETV_CONFIG_FOLDER"]):
        return env["ETV_CONFIG_FOLDER"]
    try:
        home = env.get("HOME") or pwd.getpwnam(user).pw_dir
    except KeyError:
        home = "/root"
    return os.path.join(env.get("XDG_DATA_HOME") or os.path.join(home, ".local", "share"), "ersatztv")


def parse_db_time(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return None
    try:
        return dt.datetime.strptime(str(value)[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def local(t):
    return t.astimezone().strftime("%a %Y-%m-%d %I:%M:%S %p %Z")


# ----------------------------------------------------------------------------
# 1. element file

def top_level_keys(text):
    keys, style_keys, in_styles = [], [], False
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = re.match(r"^([A-Za-z_]+)\s*:", line)
        if m:
            keys.append(m.group(1))
            in_styles = m.group(1) == "styles"
            continue
        if in_styles:
            m = re.match(r"^\s*-?\s*([A-Za-z_]+)\s*:", line)
            if m:
                style_keys.append(m.group(1))
    return keys, style_keys


def check_element(con, args, cfg):
    step("Graphics element")
    rows = con.execute('SELECT "Id", "Name", "Path", "Kind" FROM "GraphicsElement"').fetchall()
    want = args.element
    matches = [r for r in rows if (want and (os.path.basename(r[2] or "") == want or r[1] == want))]
    if not want:
        matches = []
    for r in rows:
        info("    #%-3d %-24s %s" % (r[0], r[1] or "(no name)", r[2]))
    if want and not matches:
        bad("ErsatzTV doesn't list an element named or saved as %s" % want,
            "put the file in %s and wait a minute (or restart ErsatzTV) so it gets listed"
            % os.path.join(cfg, "templates", "graphics-elements", "text"))
    elements = {r[0]: r for r in rows}
    for r in matches:
        check_element_file(r[2])
    return elements


def check_element_file(path):
    if not path or not os.path.isfile(path):
        bad("element file %s is missing" % path, "copy the .yml back to that path")
        return
    try:
        text = open(path, encoding="utf-8-sig").read()
    except OSError as e:
        bad("cannot read %s: %s" % (path, e), "make the file readable by the ErsatzTV user")
        return
    good("file %s is readable" % path)
    keys, style_keys = top_level_keys(text)
    unknown = [k for k in keys if k not in TEXT_KEYS]
    unknown_style = [k for k in style_keys if k not in STYLE_KEYS]
    if unknown or unknown_style:
        bad("unknown keys %s in %s; ErsatzTV refuses the whole element" % (", ".join(unknown + unknown_style), path),
            "remove or fix those keys")
    else:
        good("all keys are ones ErsatzTV knows")
    m = re.search(r"^epg_entries:\s*(\d+)", text, re.M)
    if "Epg[" in text and (not m or int(m.group(1)) < 2):
        bad("the text uses Epg[1] but epg_entries is %s" % (m.group(1) if m else "missing"), "set epg_entries: 2")
    m = re.search(r"include_fonts_from:\s*(\S+)", re.sub(r"(?m)^\s*#.*$", "", text))
    if m and not os.path.isdir(m.group(1).strip("'\"")):
        bad("include_fonts_from folder %s does not exist" % m.group(1), "fix the path or comment the line out")
    m = re.search(r"(?m)^\s*font_size:\s*([\d.]+)", text)
    if m:
        note("font_size %s (91 suits 720p, 136 suits 1080p)" % m.group(1))


# ----------------------------------------------------------------------------
# 2-4. presets, schedules, playouts

def check_presets(con, elements, args):
    step("Up Next filler presets")
    presets = con.execute('SELECT "Id", "Name", "GraphicsElementId", "CollectionId", "MediaItemId", "MultiCollectionId", '
                          '"SmartCollectionId", "PlaylistId" FROM "FillerPreset" WHERE "FillerKind" = ?', (FILLER_NEXT,)).fetchall()
    if not presets:
        bad("there is no filler preset of kind Up Next", "Lists > Filler Presets > Add, Kind: Up Next")
    for p in presets:
        el = elements.get(p[2])
        if not p[2]:
            bad("preset '%s' has no Overlay picked" % p[1], "edit the preset and pick the overlay under Overlay")
        elif not el:
            bad("preset '%s' points at graphics element #%s, which no longer exists" % (p[1], p[2]),
                "edit the preset and pick the overlay again")
        else:
            good("preset '%s' uses overlay '%s'" % (p[1], el[1]))
            if args.element and os.path.basename(el[2] or "") != args.element and el[1] != args.element:
                note("that is not %s" % args.element)
        if not any(p[3:]):
            bad("preset '%s' has no collection or media item" % p[1], "pick the bumper's collection in the preset")
    return {p[0]: p for p in presets}


def playouts_for(con, preset_ids):
    if not preset_ids:
        return {}
    q = ",".join("?" * len(preset_ids))
    sched = con.execute('SELECT DISTINCT "ProgramScheduleId" FROM "ProgramScheduleItem" WHERE "NextFillerId" IN (%s)' % q,
                        list(preset_ids)).fetchall()
    sched_ids = [s[0] for s in sched]
    if not sched_ids:
        return {}
    q2 = ",".join("?" * len(sched_ids))
    rows = con.execute(
        'SELECT DISTINCT p."Id", c."Number", c."Name", c."StreamingMode", c."StreamingEngine", f."VideoFormat" '
        'FROM "Playout" p JOIN "Channel" c ON c."Id" = p."ChannelId" '
        'LEFT JOIN "FFmpegProfile" f ON f."Id" = c."FFmpegProfileId" '
        'LEFT JOIN "ProgramScheduleAlternate" a ON a."PlayoutId" = p."Id" '
        'WHERE p."ProgramScheduleId" IN (%s) OR a."ProgramScheduleId" IN (%s)' % (q2, q2), sched_ids + sched_ids).fetchall()
    return {r[0]: r for r in rows}


def check_playouts(con, presets, cfg):
    step("Channels using the Up Next preset")
    playouts = playouts_for(con, presets.keys())
    if presets and not playouts:
        bad("no schedule item picks an Up Next preset (or no playout uses those schedules)",
            "in each schedule item, pick the preset under Up Next Filler")
    now = dt.datetime.now(dt.timezone.utc)
    upcoming = []
    for pid, (_, number, name, mode, engine, vformat) in sorted(playouts.items(), key=lambda kv: str(kv[1][1])):
        info("    channel %s %s (playout #%d, %s, %s engine)" % (
            number, name, pid, STREAMING_MODES.get(mode, mode), "next" if engine == 1 else "legacy"))
        if mode == 2:
            bad("channel %s streams as HLS Direct, which never draws overlays" % number,
                "change the channel's Streaming Mode to MPEG-TS or HLS Segmenter")
        if vformat == 99:
            bad("channel %s's FFmpeg profile copies video, so nothing can be drawn on it" % number,
                "use a profile that encodes video")
        items = con.execute(
            'SELECT i."Id", i."Start", i."Finish", (SELECT COUNT(*) FROM "PlayoutItemGraphicsElement" g WHERE g."PlayoutItemId" = i."Id"), '
            '(SELECT GROUP_CONCAT(g."GraphicsElementId") FROM "PlayoutItemGraphicsElement" g WHERE g."PlayoutItemId" = i."Id") '
            'FROM "PlayoutItem" i WHERE i."PlayoutId" = ? AND i."FillerKind" = ? ORDER BY i."Start"', (pid, FILLER_NEXT)).fetchall()
        future = [(i, parse_db_time(i[1]), parse_db_time(i[2])) for i in items]
        future = [x for x in future if x[2] and x[2] > now]
        if not future:
            bad("channel %s has no Up Next items coming up" % number,
                "Playouts page: click Refresh Playout on channel %s so the filler gets scheduled" % number)
            continue
        with_overlay = [x for x in future if x[0][3] > 0]
        if not with_overlay:
            bad("channel %s: none of the %d upcoming Up Next items carry the overlay (they were built before it was picked)"
                % (number, len(future)), "Playouts page: click Refresh Playout on channel %s (keeps episode progress)" % number)
        elif len(with_overlay) < len(future):
            bad("channel %s: only %d of %d upcoming Up Next items carry the overlay" % (number, len(with_overlay), len(future)),
                "Playouts page: click Refresh Playout on channel %s (keeps episode progress)" % number)
        else:
            good("channel %s: all %d upcoming Up Next items carry the overlay" % (number, len(future)))
        first = future[0]
        info("           next Up Next: %s" % local(first[1]))
        upcoming.append((number, first[1]))
    return upcoming


# ----------------------------------------------------------------------------
# 5. guide

def xmltv_time(s):
    try:
        return dt.datetime.strptime(s.replace(" ", ""), "%Y%m%d%H%M%S%z")
    except (ValueError, AttributeError):
        return None


def check_guide(cfg, upcoming):
    step("Channel guide at the next Up Next (what the overlay text will say)")
    for number, start in upcoming:
        path = os.path.join(cfg, "cache", "channel-guide", "%s.xml" % number)
        if not os.path.exists(path):
            bad("no guide file for channel %s (%s)" % (number, path), "open the channel guide once, or restart ErsatzTV")
            continue
        progs = []
        try:
            for _, el in ET.iterparse(path, events=("end",)):
                if el.tag == "programme":
                    title = el.findtext("title")
                    progs.append((xmltv_time(el.get("start")), xmltv_time(el.get("stop")), title))
                    el.clear()
        except ET.ParseError as e:
            bad("channel %s's guide file can't be read: %s" % (number, e), "restart ErsatzTV to rebuild the guide")
            continue
        at = start + dt.timedelta(seconds=1)
        idx = next((i for i, p in enumerate(progs) if p[0] and p[1] and p[0] <= at < p[1]), None)
        if idx is None:
            bad("channel %s: no guide entry covers %s, so Epg is empty and the overlay has no text" % (number, local(start)),
                "make sure the guide is up to date (open it, or restart ErsatzTV); "
                "if the gap stays, send this output")
            continue
        now_t = progs[idx][2]
        next_t = progs[idx + 1][2] if idx + 1 < len(progs) else None
        info("    channel %s at %s:" % (number, local(start)))
        info("      Epg[0].Title = %s" % now_t)
        info("      Epg[1].Title = %s" % next_t)
        if not next_t:
            bad("channel %s: the guide has nothing after that entry, so Epg[1] is empty" % number,
                "the guide may end there; build more days into the playout")
        else:
            good("the overlay should read: %s" % next_t)


# ----------------------------------------------------------------------------
# 6. logs

def check_logs(cfg, element):
    step("ErsatzTV logs")
    files = sorted(glob.glob(os.path.join(cfg, "logs", "*.log*")), key=os.path.getmtime)[-3:]
    if not files:
        note("no log files in %s" % os.path.join(cfg, "logs"))
        return
    hits = {}
    for f in files:
        try:
            for line in open(f, errors="replace"):
                for pat, meaning in LOG_PATTERNS:
                    if pat in line:
                        hits.setdefault(pat, [meaning, 0, ""])
                        hits[pat][1] += 1
                        hits[pat][2] = line.strip()[:300]
        except OSError:
            pass
    if not hits:
        good("no overlay warnings in %s" % ", ".join(os.path.basename(f) for f in files))
    for pat, (meaning, count, last) in hits.items():
        bad("%s (%d times): %s" % (meaning, count, last), None)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Find out why an Up Next overlay doesn't show (read-only).")
    ap.add_argument("--element", default="next-bumper.yml", help="element file name or name (default %(default)s)")
    ap.add_argument("--install-dir", default=DEFAULT_INSTALL)
    ap.add_argument("--service", help="systemd unit (found automatically)")
    ap.add_argument("--config-dir", help="ErsatzTV config folder (found automatically)")
    args = ap.parse_args(argv)

    cfg = config_folder(args)
    db = os.path.join(cfg, "ersatztv.sqlite3")
    info("Config folder: %s" % cfg)
    if not os.path.exists(db):
        print("ERROR: no database at %s (use --config-dir; MySQL isn't supported)" % db, file=sys.stderr)
        return 1
    con = sqlite3.connect("file:%s?mode=ro" % urllib.request.pathname2url(db), uri=True, timeout=30)
    try:
        elements = check_element(con, args, cfg)
        presets = check_presets(con, elements, args)
        upcoming = check_playouts(con, presets, cfg)
    finally:
        con.close()
    check_guide(cfg, upcoming)
    check_logs(cfg, args.element)

    step("Summary")
    if not problems:
        info("    Everything checks out. Watch the channel at the next Up Next time above; if the name")
        info("    still doesn't appear, send this output.")
        return 0
    seen = set()
    for msg, fix in problems:
        if fix and fix not in seen:
            seen.add(fix)
            info("  - %s" % fix)
    return 1


if __name__ == "__main__":
    sys.exit(main())
