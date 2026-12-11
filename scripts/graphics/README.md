# Graphics for ersatztv-improved

## up-next.yml

Overlay for **Up Next** filler. It shows "UP NEXT · 8:30 PM" and the next program's title,
taken from the channel guide.

1. Copy `up-next.yml` to `~/.local/share/ersatztv/templates/graphics-elements/text/`
   (or the `templates/graphics-elements/text` folder inside your `ETV_CONFIG_FOLDER`).
2. In ErsatzTV, refresh graphics elements so the new file is listed.
3. **Filler Presets → Add:** set Kind to **Up Next**, pick the video to play (a short promo loop,
   a "coming up" bumper, anything), and set **Overlay** to *Up Next*.
4. **Schedules → schedule item:** choose the preset under **Up Next Filler**.

Up Next plays once at the end of each program, after any mid-roll and before the post-roll intro
bumper and post-roll filler. The overlay always shows, even if a deco turns graphics off during
filler. Edit the time zone, colors, sizes and position in the YAML. Other fields available from the
guide include `Epg[1].SubTitle`, `Epg[1].Description`, `Epg[1].Rating` and `Epg[1].Stop`.

## next-bumper.yml

Overlay for a "NEXT |" bumper video that has an empty space for the show name. It writes the next
program's title into that space, centered, in the bumper's orange, and fades it in when the bar
slides in (1.0–1.35 s into the clip). Set it up the same way as `up-next.yml`, with the bumper
video as the Up Next filler and *Next Bumper* as the Overlay.

The position and size are for 1920x1080 FFmpeg profiles (use `font_size: 91` for 1280x720). For
the closest match to the bumper's lettering, point `include_fonts_from` and `font_family` at the
font the bumper was made with.
