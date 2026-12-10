#!/usr/bin/env python3
"""
etv_chapters.py - reset chapter markers on every episode of every series in a
folder, adding a chapter at each commercial break for shows made for
ad-supported TV. ErsatzTV's mid-roll filler plays at chapter boundaries.

How breaks are found
--------------------
There is no public database of commercial-break timestamps, so breaks are
found in the video itself: an act break in a show made for ad-supported TV is
a fade to black with silence. ffmpeg's blackdetect and silencedetect filters
find those moments; the strongest ones, spaced at least a few minutes apart,
become chapter boundaries. Chapters that already exist in the file (DVD and
Blu-ray rips often have them at act breaks) count as extra evidence before
they are cleared.

Online/known metadata decides whether a show gets breaks at all: shows from
broadcast and cable networks do; shows made for streaming services, premium
cable, BBC and PBS (no ad breaks) just get their chapters cleared. The network
comes from tvshow.nfo (written by etv_metadata.py) or a TMDB/TVmaze lookup.

Writing
-------
MKV/WebM: mkvpropedit edits the chapters in place (no remux). Without
mkvtoolnix, and for MP4/M4V/MOV, ffmpeg copies the streams into a new file
with the new chapters, the result is checked, and only then replaces the
original. Nothing is re-encoded. Other containers (AVI, TS, MPG, WMV...)
can't hold chapters and are reported.

Per-series overrides go in "<series folder>/.etv-chapters.conf":

    ad_breaks = auto            # auto | yes | no
    (No break is ever placed in the first or last 5 minutes, or in an episode
    shorter than 15 minutes - see --edge, --edge-end and --min-length.)
    max_breaks = 3              # cap per file (default depends on length)
    Season 1/Episode 5.mkv = 7:32, 14:10    # exact break times for one file
    Season 2/Episode 1.mkv = none            # no breaks for this file

Requires ffmpeg/ffprobe. mkvtoolnix is recommended for MKV files.
Run with --help for all options.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import etv_metadata as meta  # noqa: E402  (shares ErsatzTV folder rules and providers)

VERSION = "1.0.0"
STATE_FILE = ".etv-chapters.json"
SERIES_CONF = ".etv-chapters.conf"
STATE_VERSION = 1

MKV_EXTS = {".mkv", ".webm"}
MP4_EXTS = {".mp4", ".m4v", ".mov"}

# Networks/services whose shows are made without commercial breaks.
AD_FREE_NETWORKS = {
    "netflix", "hbo", "hbo max", "max", "showtime", "starz", "cinemax", "epix", "mgm+",
    "apple tv+", "apple tv", "disney+", "prime video", "amazon", "amazon prime video",
    "amazon studios", "freevee", "hulu", "peacock", "paramount+", "cbs all access",
    "youtube premium", "youtube red", "quibi", "pbs", "pbs kids", "bbc one", "bbc two",
    "bbc three", "bbc four", "bbc", "bbc iplayer", "cbbc", "cbeebies", "crunchyroll",
}

_print_lock = threading.Lock()


def log(msg: str) -> None:
    with _print_lock:
        print(msg, flush=True)


def warn(msg: str) -> None:
    with _print_lock:
        print("WARNING: " + msg, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------
# Time helpers
# --------------------------------------------------------------------------


def fmt_time(seconds: float) -> str:
    seconds = max(seconds, 0.0)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return "{}:{:02d}:{:06.3f}".format(int(h), int(m), s) if h >= 1 else "{}:{:06.3f}".format(int(m), s)


def parse_time(text: str) -> float:
    """'7:32', '0:07:32.5', '452', '452.5s' -> seconds."""
    text = text.strip().lower().rstrip("s")
    parts = text.split(":")
    if not 1 <= len(parts) <= 3:
        raise ValueError(text)
    total = 0.0
    for part in parts:
        total = total * 60 + float(part)
    return total


# --------------------------------------------------------------------------
# Per-series config and state
# --------------------------------------------------------------------------


class SeriesConfig:
    def __init__(self):
        self.ad_breaks = None           # None = not set, else "auto" / "yes" / "no"
        self.max_breaks: Optional[int] = None
        self.min_spacing: Optional[float] = None
        self.files: Dict[str, Optional[List[float]]] = {}   # rel path (lower) -> times, [] = none


def read_series_config(series_dir: Path) -> SeriesConfig:
    conf = SeriesConfig()
    path = series_dir / SERIES_CONF
    if not path.exists():
        return conf
    for number, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line or "=" not in line:
            continue
        key, value = (p.strip() for p in line.split("=", 1))
        low = key.lower()
        try:
            if low == "ad_breaks":
                if value.lower() not in ("auto", "yes", "no"):
                    raise ValueError(value)
                conf.ad_breaks = value.lower()
            elif low == "max_breaks":
                conf.max_breaks = int(value)
            elif low == "min_spacing":
                conf.min_spacing = parse_time(value)
            else:
                rel = key.replace("\\", "/").strip("/").lower()
                if value.lower() in ("none", "no", "-", ""):
                    conf.files[rel] = []
                else:
                    conf.files[rel] = sorted(parse_time(t) for t in value.split(",") if t.strip())
        except ValueError:
            warn("{} line {}: can't read '{}'".format(path, number, raw.strip()))
    return conf


def load_state(series_dir: Path) -> dict:
    path = series_dir / STATE_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("version") == STATE_VERSION:
            return data
    except (OSError, ValueError):
        pass
    return {"version": STATE_VERSION, "files": {}}


def save_state(series_dir: Path, state: dict, dry_run: bool) -> None:
    if dry_run:
        return
    path = series_dir / STATE_FILE
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(str(tmp), str(path))


# --------------------------------------------------------------------------
# Is the show made for ad breaks?
# --------------------------------------------------------------------------


def nfo_studios(series_dir: Path) -> List[str]:
    nfo = series_dir / "tvshow.nfo"
    if not nfo.exists():
        return []
    text = nfo.read_text(encoding="utf-8", errors="replace")
    return [meta.clean(s) for s in re.findall(r"<studio>(.*?)</studio>", text, re.S) if meta.clean(s)]


def lookup_studios(series_dir: Path, args) -> List[str]:
    """Network names from TMDB/TVmaze when there's no tvshow.nfo."""
    if args.offline:
        return []
    config = meta.load_config(args.config)
    title, year, ids = meta.parse_series_folder(series_dir.name)
    key = meta.setting("TMDB_API_KEY", None, config)
    provider = meta.TMDBProvider(key, "en-US", "US") if key else meta.TVmazeProvider()
    try:
        show = provider.find_show(title, year, ids)
    except meta.HttpError as e:
        warn("network lookup failed for {}: {}".format(series_dir.name, e))
        return []
    return (show or {}).get("studios") or []


def decide_ad_breaks(series_dir: Path, conf: SeriesConfig, args) -> Tuple[bool, str]:
    setting = args.ad_breaks if args.ad_breaks != "auto" else (conf.ad_breaks or "auto")
    if setting == "yes":
        return True, "forced on"
    if setting == "no":
        return False, "forced off"
    studios = nfo_studios(series_dir) or lookup_studios(series_dir, args)
    if not studios:
        return True, "network unknown - assuming ad-supported"
    free = [s for s in studios if s.strip().lower() in AD_FREE_NETWORKS]
    if free and len(free) == len(studios):
        return False, "{} (made without ad breaks)".format(", ".join(studios))
    return True, ", ".join(studios)


# --------------------------------------------------------------------------
# Probing and detection
# --------------------------------------------------------------------------


def run(cmd: List[str], timeout: Optional[int] = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)


def probe(path: Path) -> Optional[dict]:
    r = run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-show_chapters",
             "-of", "json", str(path)], timeout=120)
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout.decode("utf-8", "replace"))
    except ValueError:
        return None


def duration_of(info: dict) -> Optional[float]:
    try:
        return float(info["format"]["duration"])
    except (KeyError, TypeError, ValueError):
        return None


def chapter_points(info: dict) -> List[float]:
    """Inner chapter boundaries of a probed file (start times except the first)."""
    starts = sorted(float(c.get("start_time", 0)) for c in info.get("chapters") or [])
    return [s for s in starts if s > 0.5]


_BLACK_RE = re.compile(r"black_start:\s*([\d.]+)\s+black_end:\s*([\d.]+)")
_SIL_START_RE = re.compile(r"silence_start:\s*(-?[\d.]+)")
_SIL_END_RE = re.compile(r"silence_end:\s*([\d.]+)")


def detect_intervals(path: Path, has_audio: bool, args) -> Tuple[List[Tuple[float, float]], List[Tuple[float, float]]]:
    """Black and silent intervals (start, end) in seconds."""
    vf = "fps={},scale=160:-2,blackdetect=d={}:pic_th={}:pix_th={}".format(
        args.analysis_fps, args.black_min, args.black_ratio, args.black_level)
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-v", "info"]
    if args.hwaccel:
        cmd += ["-hwaccel", "auto"]
    cmd += ["-i", str(path), "-map", "0:v:0", "-vf", vf]
    if has_audio:
        cmd += ["-map", "0:a:0", "-af", "silencedetect=noise={}dB:d={}".format(args.silence_db, args.silence_min)]
    cmd += ["-sn", "-dn", "-f", "null", "-"]
    r = run(cmd)
    text = r.stderr.decode("utf-8", "replace")
    if r.returncode != 0:
        raise RuntimeError("ffmpeg failed: " + text.strip().splitlines()[-1] if text.strip() else "ffmpeg failed")
    blacks = [(float(a), float(b)) for a, b in _BLACK_RE.findall(text)]
    silences, start = [], None
    for line in text.splitlines():
        m = _SIL_START_RE.search(line)
        if m:
            start = max(float(m.group(1)), 0.0)
            continue
        m = _SIL_END_RE.search(line)
        if m and start is not None:
            silences.append((start, float(m.group(1))))
            start = None
    return blacks, silences


class Candidate:
    def __init__(self, point: float, score: float, why: str):
        self.point = point
        self.score = score
        self.why = why


def score_candidates(blacks, silences, old_points: List[float], duration: float, args) -> List[Candidate]:
    candidates = []
    for b0, b1 in blacks:
        black_len = b1 - b0
        overlap, sil_len = 0.0, 0.0
        o0, o1 = None, None
        for s0, s1 in silences:
            lo, hi = max(b0, s0 - 0.5), min(b1, s1 + 0.5)
            if hi > lo:
                overlap = max(overlap, hi - lo)
                sil_len = max(sil_len, s1 - s0)
                o0, o1 = max(b0, s0), min(b1, s1)
        score = min(black_len, 2.0)
        why = ["black {:.1f}s".format(black_len)]
        if overlap > 0:
            score += 1.0 + 0.5 * min(sil_len, 2.0)
            why.append("silence {:.1f}s".format(sil_len))
        point = (o0 + o1) / 2.0 if o0 is not None and o1 > o0 else (b0 + b1) / 2.0
        if any(abs(point - p) <= 3.0 for p in old_points):
            score += 1.0
            why.append("old chapter")
        if point < args.edge or point > duration - args.edge_end:
            continue
        candidates.append(Candidate(point, score, ", ".join(why)))
    return candidates


def allowed_points(points: List[float], duration: float, args) -> Tuple[List[float], List[float]]:
    """Split break times into (kept, dropped) by the house rules: no breaks in an
    episode shorter than --min-length, none in the first --edge or last --edge-end seconds."""
    if duration < args.min_length * 60:
        return [], list(points)
    kept = [p for p in points if args.edge <= p <= duration - args.edge_end]
    return kept, [p for p in points if p not in kept]


def default_max_breaks(duration: float) -> int:
    minutes = duration / 60.0
    if minutes < 35:
        return 3
    if minutes < 65:
        return 5
    return int(round(minutes / 12.0))


def choose_breaks(candidates: List[Candidate], max_breaks: int, min_spacing: float,
                  threshold: float) -> List[Candidate]:
    chosen: List[Candidate] = []
    for c in sorted(candidates, key=lambda c: -c.score):
        if len(chosen) >= max_breaks or c.score < threshold:
            break
        if all(abs(c.point - o.point) >= min_spacing for o in chosen):
            chosen.append(c)
    return sorted(chosen, key=lambda c: c.point)


# --------------------------------------------------------------------------
# Writing chapters
# --------------------------------------------------------------------------


def build_chapters(points: List[float], duration: float, title_format: str) -> List[Tuple[float, float, str]]:
    bounds = [0.0] + [p for p in points if 0 < p < duration] + [duration]
    return [(bounds[i], bounds[i + 1], title_format.format(n=i + 1))
            for i in range(len(bounds) - 1)]


def _ns(seconds: float) -> str:
    total_ms = int(round(seconds * 1000))
    h, rem = divmod(total_ms, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return "{:02d}:{:02d}:{:02d}.{:03d}000000".format(h, m, s, ms)


def matroska_xml(chapters: List[Tuple[float, float, str]]) -> str:
    atoms = []
    for start, end, title in chapters:
        atoms.append(
            "    <ChapterAtom>\n"
            "      <ChapterTimeStart>{}</ChapterTimeStart>\n"
            "      <ChapterTimeEnd>{}</ChapterTimeEnd>\n"
            "      <ChapterDisplay>\n"
            "        <ChapterString>{}</ChapterString>\n"
            "        <ChapterLanguage>eng</ChapterLanguage>\n"
            "      </ChapterDisplay>\n"
            "    </ChapterAtom>".format(_ns(start), _ns(end), meta.xml_text(title)))
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE Chapters SYSTEM "matroskachapters.dtd">\n'
            "<Chapters>\n  <EditionEntry>\n" + "\n".join(atoms) + "\n  </EditionEntry>\n</Chapters>\n")


def ffmetadata(chapters: List[Tuple[float, float, str]]) -> str:
    out = [";FFMETADATA1"]
    for start, end, title in chapters:
        safe = re.sub(r"([=;#\\\n])", r"\\\1", title)
        out += ["[CHAPTER]", "TIMEBASE=1/1000", "START={}".format(int(round(start * 1000))),
                "END={}".format(int(round(end * 1000))), "title=" + safe]
    return "\n".join(out) + "\n"


class WriteError(Exception):
    pass


def write_with_mkvpropedit(path: Path, chapters, workdir: Path) -> None:
    if chapters:
        xml = workdir / "chapters.xml"
        xml.write_text(matroska_xml(chapters), encoding="utf-8")
        arg = str(xml)
    else:
        arg = ""
    r = run(["mkvpropedit", "--quiet", str(path), "--chapters", arg], timeout=600)
    if r.returncode not in (0, 1):  # 1 = finished with warnings
        raise WriteError("mkvpropedit: " + (r.stdout + r.stderr).decode("utf-8", "replace").strip())


def write_with_ffmpeg(path: Path, chapters, workdir: Path, original: dict) -> None:
    size = path.stat().st_size
    if shutil.disk_usage(str(path.parent)).free < size * 1.05 + 50e6:
        raise WriteError("not enough free disk space to rewrite the file")
    # Temp file sits next to the original (same filesystem for an atomic rename)
    # with an extension ErsatzTV doesn't treat as video.
    tmp = path.with_name(path.name + ".etvtmp")
    fmt = "matroska" if path.suffix.lower() in MKV_EXTS else "mp4"
    if path.suffix.lower() == ".mov":
        fmt = "mov"
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-y", "-i", str(path)]
    if chapters:
        meta_file = workdir / "chapters.ffmeta"
        meta_file.write_text(ffmetadata(chapters), encoding="utf-8")
        cmd += ["-f", "ffmetadata", "-i", str(meta_file), "-map_chapters", "1"]
    else:
        cmd += ["-map_chapters", "-1"]
    cmd += ["-map", "0", "-map_metadata", "0", "-c", "copy", "-ignore_unknown"]
    if fmt in ("mp4", "mov"):
        cmd += ["-movflags", "+faststart"]
    cmd += ["-f", fmt, str(tmp)]
    try:
        r = run(cmd)
        if r.returncode != 0:
            raise WriteError("ffmpeg: " + r.stderr.decode("utf-8", "replace").strip()[-500:])
        new = probe(tmp)
        if not new:
            raise WriteError("rewritten file can't be read")
        old_d, new_d = duration_of(original), duration_of(new)
        if old_d and (not new_d or abs(old_d - new_d) > 1.0):
            raise WriteError("rewritten file length differs ({} vs {})".format(new_d, old_d))
        kinds = lambda info: sorted(s.get("codec_type", "") for s in info.get("streams") or []
                                    if s.get("codec_type") in ("video", "audio", "subtitle"))
        if kinds(new) != kinds(original):
            raise WriteError("rewritten file lost streams ({} vs {})".format(kinds(new), kinds(original)))
        if len(new.get("chapters") or []) != len(chapters):
            raise WriteError("rewritten file has {} chapters, expected {}".format(
                len(new.get("chapters") or []), len(chapters)))
        st = path.stat()
        os.chmod(str(tmp), st.st_mode & 0o7777)
        try:
            os.chown(str(tmp), st.st_uid, st.st_gid)
        except (PermissionError, AttributeError):
            pass
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            tmp.unlink()


def verify_chapters(path: Path, chapters) -> None:
    info = probe(path)
    got = len((info or {}).get("chapters") or [])
    if got != len(chapters):
        raise WriteError("file has {} chapters after writing, expected {}".format(got, len(chapters)))


# --------------------------------------------------------------------------
# Main work
# --------------------------------------------------------------------------


class Totals:
    def __init__(self):
        self.lock = threading.Lock()
        self.counts: Dict[str, int] = {}
        self.problems: List[str] = []

    def add(self, key: str) -> None:
        with self.lock:
            self.counts[key] = self.counts.get(key, 0) + 1

    def problem(self, text: str) -> None:
        with self.lock:
            self.problems.append(text)


def process_file(video: Path, series_dir: Path, ad_supported: bool, conf: SeriesConfig,
                 state: dict, state_lock: threading.Lock, args, totals: Totals) -> None:
    rel = str(video.relative_to(series_dir)).replace("\\", "/")
    ext = video.suffix.lower()
    if ext not in MKV_EXTS | MP4_EXTS:
        totals.problem("{}: {} files can't hold chapters".format(rel, ext))
        totals.add("skipped (container has no chapters)")
        return

    manual = conf.files.get(rel.lower())
    mode = "clear" if args.clear_only else ("ads" if ad_supported else "no-ads")
    st = video.stat()
    with state_lock:
        previous = state["files"].get(rel)
    if (previous and not args.redo and previous.get("size") == st.st_size
            and previous.get("mtime_ns") == st.st_mtime_ns
            and previous.get("manual") == manual and previous.get("mode") == mode
            and (not previous.get("breaks") or (previous.get("duration")
                 and not allowed_points(previous["breaks"], previous["duration"], args)[1]))):
        totals.add("unchanged since last run")
        return

    info = probe(video)
    if not info:
        totals.problem("{}: ffprobe can't read the file".format(rel))
        return
    duration = duration_of(info)
    if not duration:
        totals.problem("{}: unknown length".format(rel))
        return
    old_points = chapter_points(info)
    old_count = len(info.get("chapters") or [])

    source = "none"
    points: List[float] = []
    detail = ""
    too_short = duration < args.min_length * 60
    if manual is not None:
        points, dropped = allowed_points([p for p in manual if 0 < p < duration], duration, args)
        source = "manual"
        if dropped:
            totals.problem("{}: ignored manual break(s) at {} ({})".format(
                rel, ", ".join(fmt_time(p) for p in dropped),
                "episode is under {:g} minutes".format(args.min_length) if too_short
                else "inside the first {:g}s or last {:g}s".format(args.edge, args.edge_end)))
    elif too_short and ad_supported and not args.clear_only:
        source = "under {:g} min, no breaks".format(args.min_length)
    elif ad_supported and not args.clear_only:
        max_breaks = args.max_breaks if args.max_breaks is not None else (
            conf.max_breaks if conf.max_breaks is not None else default_max_breaks(duration))
        min_spacing = args.min_spacing if args.min_spacing is not None else (
            conf.min_spacing if conf.min_spacing is not None else 150.0)
        if max_breaks > 0:
            has_audio = any(s.get("codec_type") == "audio" for s in info.get("streams") or [])
            started = time.time()
            try:
                blacks, silences = detect_intervals(video, has_audio, args)
            except (RuntimeError, OSError) as e:
                totals.problem("{}: detection failed: {}".format(rel, e))
                return
            candidates = score_candidates(blacks, silences, old_points, duration, args)
            chosen = choose_breaks(candidates, max_breaks, min_spacing, args.threshold)
            chosen = [x for x in chosen if x.point in allowed_points([x.point], duration, args)[0]]
            points, source = [c.point for c in chosen], "detected"
            detail = " in {:.0f}s".format(time.time() - started)
            if args.verbose:
                for c in sorted(candidates, key=lambda c: c.point):
                    mark = "*" if c in chosen else " "
                    log("    {} {:>10}  score {:.2f}  ({})".format(mark, fmt_time(c.point), c.score, c.why))
            if not points:
                totals.problem("{}: no clear ad breaks found (chapters cleared)".format(rel))

    chapters = build_chapters(points, duration, args.title_format) if points else []
    summary = ", ".join(fmt_time(p) for p in points) if points else "no breaks"
    log("  {}  [{} long, had {} chapters] -> {} ({}{})".format(
        rel, fmt_time(duration), old_count, summary, source, detail))

    if args.dry_run:
        totals.add("would change (dry run)")
        return
    if not chapters and old_count == 0:
        totals.add("no chapters needed")
    else:
        workdir = Path(tempfile.mkdtemp(prefix="etvchap-"))
        try:
            if ext in MKV_EXTS and shutil.which("mkvpropedit"):
                write_with_mkvpropedit(video, chapters, workdir)
                verify_chapters(video, chapters)
            else:
                write_with_ffmpeg(video, chapters, workdir, info)
        except (WriteError, OSError, subprocess.SubprocessError) as e:
            totals.problem("{}: not changed - {}".format(rel, e))
            return
        finally:
            shutil.rmtree(str(workdir), ignore_errors=True)
        totals.add("chapters written" if chapters else "chapters cleared")

    st = video.stat()
    with state_lock:
        state["files"][rel] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "breaks": points,
                               "source": source, "manual": manual, "mode": mode,
                               "duration": duration}


def is_series_folder(folder: Path) -> bool:
    return any(p.is_dir() and meta._included(p) and meta.parse_season_folder(p.name) is not None
               for p in folder.iterdir())


def process_series(series_dir: Path, args, totals: Totals) -> None:
    log("\n== {} ==".format(series_dir.name))
    stats = meta.Stats()
    items, _ = meta.scan_series(series_dir, stats)
    if not items:
        log("  no episodes found")
        return
    conf = read_series_config(series_dir)
    ad_supported, reason = decide_ad_breaks(series_dir, conf, args)
    if args.clear_only:
        log("Clearing chapters only")
    else:
        log("Ad breaks: {} ({})".format("yes" if ad_supported else "no", reason))

    state = load_state(series_dir)
    state_lock = threading.Lock()
    videos = [v for v, _, _, _ in items]
    leftovers = [v for v in videos for f in v.parent.iterdir()
                 if f.name.startswith(v.stem + ".") and f.suffix.lower() in (".xml", ".chapters")]
    for v in leftovers:
        totals.problem("{}: has an external chapter file next to it, which ErsatzTV uses instead "
                       "of the chapters in the video".format(v.relative_to(series_dir)))

    def work(video: Path) -> None:
        try:
            process_file(video, series_dir, ad_supported, conf, state, state_lock, args, totals)
        except Exception as e:  # keep going with the rest of the library
            totals.problem("{}: {}".format(video.relative_to(series_dir), e))

    try:
        if args.jobs > 1:
            with ThreadPoolExecutor(max_workers=args.jobs) as pool:
                list(pool.map(work, videos))
        else:
            for video in videos:
                work(video)
    finally:
        save_state(series_dir, state, args.dry_run)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Clear chapter markers and add one at each commercial break, for ErsatzTV mid-roll filler.")
    p.add_argument("path", type=Path, help="library folder (one subfolder per series) or a single series folder")
    p.add_argument("--dry-run", action="store_true", help="detect and print breaks without changing files")
    p.add_argument("--ad-breaks", choices=["auto", "yes", "no"], default="auto",
                   help="auto (default): decide per show from its network; yes/no: force for every show")
    p.add_argument("--clear-only", action="store_true", help="just remove all chapters")
    p.add_argument("--redo", action="store_true", help="re-detect files that were already done")
    p.add_argument("--max-breaks", type=int, help="most breaks per file (default: by length, e.g. 3 per half hour)")
    p.add_argument("--min-spacing", type=float, help="minimum seconds between breaks (default 150)")
    p.add_argument("--edge", type=float, default=300.0,
                   help="no break in the first N seconds (default 300 = 5 minutes)")
    p.add_argument("--edge-end", type=float, default=300.0,
                   help="no break in the last N seconds (default 300 = 5 minutes)")
    p.add_argument("--min-length", type=float, default=15.0,
                   help="episodes shorter than N minutes get no breaks (default 15)")
    p.add_argument("--threshold", type=float, default=1.2,
                   help="minimum score for a break; black+silence scores ~2-4, black alone 0.1-2 (default 1.2)")
    p.add_argument("--black-min", type=float, default=0.1, help="shortest black stretch in seconds (default 0.1)")
    p.add_argument("--black-ratio", type=float, default=0.98, help="share of a frame that must be black (0.98)")
    p.add_argument("--black-level", type=float, default=0.10, help="pixel brightness counted as black (0.10)")
    p.add_argument("--silence-db", type=float, default=-45.0, help="silence level in dB (default -45)")
    p.add_argument("--silence-min", type=float, default=0.15, help="shortest silence in seconds (default 0.15)")
    p.add_argument("--analysis-fps", type=float, default=10.0, help="frames per second analysed (default 10)")
    p.add_argument("--hwaccel", action="store_true", help="let ffmpeg use hardware decoding")
    p.add_argument("--title-format", default="Part {n}", help="chapter title, {n} = number (default 'Part {n}')")
    p.add_argument("--jobs", type=int, default=1, help="files to analyse at once (default 1)")
    p.add_argument("--offline", action="store_true", help="don't look up networks online")
    p.add_argument("--config", type=Path, default=meta.DEFAULT_CONFIG, help="etv_metadata config file (TMDB key)")
    p.add_argument("-v", "--verbose", action="store_true", help="list every candidate and its score")
    p.add_argument("--version", action="version", version=VERSION)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    root = args.path.expanduser().resolve()
    if not root.is_dir():
        print("error: {} is not a folder".format(root), file=sys.stderr)
        return 2
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            print("error: {} not found - install it with: sudo apt install ffmpeg".format(tool), file=sys.stderr)
            return 2
    if not shutil.which("mkvpropedit"):
        warn("mkvpropedit not found - MKV files will be rewritten with ffmpeg instead of edited in place "
             "(sudo apt install mkvtoolnix)")

    if is_series_folder(root):
        series_dirs = [root]
    else:
        series_dirs = sorted((p for p in root.iterdir() if p.is_dir() and meta._included(p)),
                             key=lambda p: meta.natural_key(p.name))
    totals = Totals()
    try:
        for series_dir in series_dirs:
            process_series(series_dir, args, totals)
    except KeyboardInterrupt:
        log("\nInterrupted - finished files are saved; run again to continue.")

    log("\n== Summary{} ==".format(" (dry run)" if args.dry_run else ""))
    for key in sorted(totals.counts):
        log("  {}: {}".format(key, totals.counts[key]))
    if totals.problems:
        log("  problems ({}):".format(len(totals.problems)))
        for p in totals.problems:
            log("    - " + p)
    if not args.dry_run:
        log("\nIn ErsatzTV, rescan the library so it reads the new chapters.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
