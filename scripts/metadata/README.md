# etv_metadata.py

Writes Kodi-style NFO files, artwork and subtitles for a TV series stored like this:

```
Show Name (2005)/
  Season 1/
    Episode 1.mkv
    Episode 2.mkv        <- may hold two episodes (detected automatically)
  Season 2/
    Episode 1.mkv
  Specials/              <- treated as season 0
```

It only needs Python 3.8+, which ships with Ubuntu 20.04 and later. Nothing has to be installed with pip.
`ffprobe` is optional (`sudo apt install ffmpeg`). When it's installed, the script skips subtitle
languages the file already has embedded, and it can stitch subtitles for multi-episode files.

## What it writes

| File | Where | Used by ErsatzTV for |
|---|---|---|
| `tvshow.nfo` | series folder | show title, plot, year, genres, studio, content rating, cast |
| `poster.jpg`, `fanart.jpg` | series folder | show artwork (guide icon) |
| `season01-poster.jpg` | series folder | season poster |
| `Episode 1.nfo` | next to the video | episode title, plot, air date, numbering |
| `Episode 1-thumb.jpg` | next to the video | episode still (guide image) |
| `Episode 1.en.srt` | next to the video | sidecar subtitles |

These names are the ones ErsatzTV's local scanner looks for (`TelevisionFolderScanner`, `LocalSubtitlesProvider`).

### Which folders and files are used

The script follows ErsatzTV's own scanner rules, so it covers exactly the files ErsatzTV will add:

- **Season folders:** `Season 1`, `Season 01`, `S01`, `Series 1`, `Season 1 (2005)`, `Book 1`, a
  bare `1`, or anything ending in a number. A folder ending in `Specials` is season 0. Other
  folders, such as `Extras`, are ignored by ErsatzTV and by this script.
- **Videos:** files directly in the season folder or one subfolder down (for example `Disc 1/`).
  Folders starting with `.` and folders that contain an `.etvignore` file are skipped.

### Episode numbering and multi-episode files

Each season is handled on its own, depending on how its files are named:

| File names in the season | What happens |
|---|---|
| All have real numbers: `S01E05`, `S01E05E06`, `1x05` | Those numbers are used as they are |
| A range like `Episode 2-3` | Names are read as real episode numbers |
| `Episode 3`, `03 - Pilot`, `Ep 3`, `Part 3`, `E03` | Read as **file order**; bundles are detected from lengths |
| Titles only (`The Beach.mkv`) | Matched to online episode titles to get airing order; bundles detected from lengths |
| Anything else | Natural sort order (2 before 10); bundles detected from lengths |

Detection compares each file's length (from `ffprobe`) with the episode runtimes listed online.
The whole season is solved together, so after a two-episode file every later file shifts by one:

```
Season 1: 12 files -> 14 of 14 episodes online (lengths from ffprobe)
  Episode 1.mkv    22:31  -> E01
  Episode 2.mkv    44:50  -> E02-E03  (bundle)
  Episode 3.mkv    22:10  -> E04
  Episode 7.mkv    33:05  -> E08  (UNCERTAIN)
```

Video files are never renamed. ErsatzTV takes the episode numbers from the NFO. The detection handles:

- runtimes listed as the time slot (30 min for a 22 min show)
- hour-long single episodes, which are not treated as bundles
- 11-minute segments listed as separate episodes
- seasons where every file holds two episodes

Without `ffprobe` it falls back to comparing file sizes. That fallback assumes most files hold a
single episode, so install ffmpeg (`sudo apt install ffmpeg`) for real lengths.

Check each season's table, especially rows marked `UNCERTAIN`, before you answer the prompt.
`--dry-run` shows every table without writing anything. To correct a file, add an
`episode-map.txt` to that season's folder:

```
# file = real episode number(s)
Episode 7 = 8-9
Episode 9 = 11
```

Pinned files are used as given, and the rest of the season is re-solved around them. Once an NFO
exists, its numbers are kept on later runs. `--refresh` re-detects NFOs the script wrote earlier.
If a season has a gap in the file indexes (no `Episode 5`), you'll get a warning, because
numbering after the gap may be off.

`--numbering episode` always trusts numbers in names. `--numbering index` always uses file order
and lengths.

### Multi-episode NFOs and the guide

A bundled file's NFO gets one `<episodedetails>` block per episode, which is the Kodi standard.

ErsatzTV builds each XMLTV guide entry from the **first** block only. So by default
(`--multi-style combined`) the first block carries the combined title and plot, for example
`The Siege (Parts 1 & 2)` or `Title A / Title B`, and the plot lists each episode. IPTV guides then
show both episodes. The other blocks keep their own details. Use `--multi-style kodi` for plain
per-episode blocks.

Subtitles for a bundled file are only downloaded when OpenSubtitles has a file that matches this
exact video (by hash). `--stitch-multi` instead joins the per-episode subtitles. The timing of
later parts is approximate, so check it before you rely on it.

## Setup

1. Metadata: TMDB is used if `TMDB_API_KEY` is set (free key at themoviedb.org → Settings → API).
   It is the better source, and the only one with content ratings and crew. Without a key, TVmaze is used.
2. Subtitles: create a free API consumer at opensubtitles.com/consumers and set `OPENSUBTITLES_API_KEY`.
   Adding your OpenSubtitles username and password raises the daily download quota.
3. Put the keys in `~/.config/ersatztv-improved/metadata.conf` (see `metadata.conf.example`) and
   `chmod 600` it. Environment variables work too.

```
mkdir -p ~/.config/ersatztv-improved
cp metadata.conf.example ~/.config/ersatztv-improved/metadata.conf
chmod 600 ~/.config/ersatztv-improved/metadata.conf
nano ~/.config/ersatztv-improved/metadata.conf
```

## Usage

```
# preview first
python3 etv_metadata.py "/mnt/media/TV/Show Name (2005)" --dry-run

# write everything for one series
python3 etv_metadata.py "/mnt/media/TV/Show Name (2005)"

# every series in a library folder, no prompts (good for cron)
python3 etv_metadata.py /mnt/media/TV --library -y

# wrong match? pin the show
python3 etv_metadata.py "/mnt/media/TV/Show Name" --tmdb-id 246
```

Useful options: `--subtitle-languages en,es`, `--hearing-impaired`, `--no-subtitles`, `--no-artwork`,
`--refresh` (rewrite NFOs this script made earlier, but never hand-written ones), `--overwrite`
(rewrite everything), `-v`. Run `--help` for the full list.

Existing files are left alone unless `--refresh` or `--overwrite` is given, so reruns are cheap.
Subtitles that were skipped because the OpenSubtitles quota ran out are fetched on the next run.
Once a show has been matched, its ids are saved in `tvshow.nfo`, and later runs reuse them.
A folder name like `Show Name (2005) [tmdbid-246]` pins the match too.

Run the script as the user that owns the media files. If ErsatzTV runs in Docker, point the script
at the host path of the media, not the path inside the container. When it finishes, rescan the
library in ErsatzTV.

---

# etv_chapters.py

Resets the chapter markers on every episode in a library, then adds a chapter at each commercial
break for shows made for ad-supported TV. ErsatzTV's **mid-roll filler** plays at chapter boundaries,
so this is what lets a channel insert ads, bumpers or promos at the original break points.

```
sudo apt install ffmpeg mkvtoolnix
python3 etv_chapters.py /mnt/media/TV --dry-run -v     # preview every episode, nothing is changed
python3 etv_chapters.py /mnt/media/TV                  # write chapters
python3 etv_chapters.py "/mnt/media/TV/Some Show"      # one series
```

## How breaks are found

There is no public database of commercial-break timestamps. The ones that exist (TheIntroDB,
IntroDB and others) only store intros, recaps, credits and previews. So breaks are found in the
video: an act break made for ad-supported TV is a **fade to black with silence**. ffmpeg's
`blackdetect` and `silencedetect` score every such moment. The strongest ones, at least 2.5 minutes
apart, become breaks. A black flash with sound still
playing scores low and is ignored. Chapters already in the file (DVD and Blu-ray rips often have
them at act breaks) count as extra evidence before they are cleared.

- **Which shows get breaks:** the network in `tvshow.nfo` (from `etv_metadata.py`, or looked up
  online). Broadcast and cable networks get breaks. Netflix, HBO, Disney+, Prime Video, Hulu,
  Peacock, Paramount+, Apple TV+, Showtime, Starz, BBC and PBS shows have their chapters cleared
  and nothing added.
- **Where breaks are never placed:** in the first or last 5 minutes of an episode, or anywhere in an
  episode shorter than 15 minutes. These rules apply to hand-entered times too. Any that break them
  are dropped and listed in the summary. `--edge`, `--edge-end` (seconds) and `--min-length`
  (minutes) change the limits.
- **How many breaks:** up to 3 per half hour, 5 per hour (`--max-breaks` changes this). Only clear
  breaks are used, so an episode can end up with fewer.
- **Chapters** are named `Part 1`, `Part 2`... (`--title-format`). Filler expressions in ErsatzTV
  can use the chapter title.

Analysing an episode means decoding all of it: about a minute per HD episode on a typical CPU.
`--jobs 2` analyses two files at once and `--hwaccel` uses hardware decoding. Finished files are
recorded in `.etv-chapters.json` in each series folder, so a rerun only handles new or changed files.
`--redo` forces it. Files done under older rules are redone
automatically if their breaks no longer fit.

## Writing the chapters

- **MKV / WebM:** edited in place with `mkvpropedit` (seconds per file, no remux).
- **MP4 / M4V / MOV** (and MKV without mkvtoolnix): ffmpeg copies the streams into a new file next to
  the original (`*.etvtmp`). Nothing is re-encoded. The copy is checked (length, streams, chapter
  count) before it replaces the original, keeping the same permissions. If any check fails, the
  original is left alone and the problem is listed in the summary. This needs free space equal to the
  file's size.
- **AVI / TS / MPG / WMV** can't hold chapters. They're listed and skipped.

ErsatzTV notices the changed files on the next library scan and reads the new chapters.

## Fixing a show or an episode

Create `.etv-chapters.conf` in the series folder:

```
ad_breaks = yes          # auto | yes | no - override the network decision
max_breaks = 2           # cap per file for this show
min_spacing = 4:00       # minimum time between breaks
Season 1/Episode 5.mkv = 7:32, 14:10    # exact break times for one file
Season 2/Episode 1.mkv = none           # no breaks for this file
```

Files with exact times aren't analysed at all, and changing a line reprocesses just that file.
Run with `-v` to see every candidate and its score when tuning. Black+silence breaks usually score
2-4, and anything under `--threshold` (1.2) is ignored.

Note: ErsatzTV also reads external chapter files (`Episode 1.xml` / `.chapters`) and prefers them to
the chapters inside the video. The script warns if it finds any.
