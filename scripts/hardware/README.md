# Hardware transcoding and ffmpeg

`etv_hardware.py` finds out why ErsatzTV can't use your GPU and fixes it. It
also installs the ErsatzTV-ffmpeg build that ErsatzTV asks for. Run it on the
server:

```bash
curl -fLO https://raw.githubusercontent.com/Sylveondev/ersatztv-improved/main/scripts/hardware/etv_hardware.py

sudo python3 etv_hardware.py check   # diagnose, change nothing
sudo python3 etv_hardware.py fix     # fix what check marks [FIX]
```

It fixes these two messages:

- *Qsv isn't available (failed to probe QSV capabilities: … no hardware implementation found)*
- *ffmpeg version … is not a current ErsatzTV-ffmpeg build; please install ErsatzTV-ffmpeg …*
- *Vaapi isn't available (… vaInitialize failed on /dev/dri/renderD128 with driver iHD: operation failed (1))*

## What `check` looks at

| | |
| --- | --- |
| GPUs | each `/dev/dri/renderD*`, its vendor and kernel driver (`i915`/`xe`, `amdgpu`, `nvidia`) |
| Permissions | whether the user the service runs as can open the render device (`render`/`video` group) |
| Packages | Intel: `intel-media-va-driver-non-free`, `libmfx-gen1.2` (QSV, 11th gen / Arc and newer), `libmfx1` (QSV, 6th–10th gen), `libvpl2`; AMD: `mesa-va-drivers`; `vainfo` |
| ffmpeg | the ffmpeg set in Settings → FFmpeg, against the ErsatzTV-ffmpeg build your ErsatzTV pins |
| Test encodes | a one-second QSV, VAAPI or NVENC encode, as the ErsatzTV user, with the same options ErsatzTV uses; VAAPI is tried with each driver (`iHD`, `i965`, `radeonsi`) |
| Profiles | FFmpeg profiles that ask for hardware, and whether their device exists |

## What `fix` does

1. Installs the missing driver packages with `apt-get`.
2. Adds the ErsatzTV user to the `render` and `video` groups.
3. Downloads the pinned ErsatzTV-ffmpeg build, checks it against the checksums
   ErsatzTV pins, and installs it in `/opt/ersatztv-ffmpeg/<tag>`.
   `/opt/ersatztv-ffmpeg/current` points at the newest one, so later updates
   only move that link.
4. If a test only works with `LIBVA_DRIVERS_PATH` set, it adds that to the
   service in `/etc/systemd/system/<unit>.d/ersatztv-hardware.conf`.
5. Stops ErsatzTV, points Settings → FFmpeg at the new `ffmpeg` and `ffprobe`,
   switches any VAAPI profile whose driver fails to the driver that works, starts
   ErsatzTV again, and runs `check` once more.

`fix --intel-ppa` installs newer Intel media drivers from Intel's own PPA
(`ppa:kobuk-team/intel-graphics`, Ubuntu 24.04 and newer). Use it when no Intel
driver works on a recent GPU (Core Ultra, Lunar Lake, Arc B-series), which
Ubuntu's own driver may be too old for.

`fix --use-vaapi` also switches profiles from QSV to VAAPI (with the right
driver) when VAAPI works and QSV doesn't. Your profiles are not changed otherwise.

## "vaInitialize failed … with driver iHD: operation failed (1)"

The iHD driver loaded but doesn't support the GPU:

- **4th gen Intel or older** (Haswell and before): iHD doesn't support it. The
  `i965` driver does, and `fix` switches the profile's driver to it. QSV doesn't
  work on these, so use VAAPI.
- **A very new Intel GPU**: Ubuntu's iHD may be too old. Run `fix --intel-ppa`.
  On Ubuntu 24.04, Lunar Lake and Battlemage also need the HWE kernel.
- **Not an Intel GPU**: AMD needs driver `RadeonSI`. `fix` sets it when that's
  the one that works.

## If QSV still fails

QSV works only on Intel GPUs. If `check` finds an AMD GPU, use VAAPI. If it
finds an NVIDIA GPU, use NVENC. If it finds no `/dev/dri` at all, ErsatzTV is
running in a VM or container that has no GPU passed through.

On Intel, VAAPI working while QSV fails usually means the QSV runtime for your
CPU generation is missing. Both runtime packages are installed, so check
`[info]` lines saying one is not in your apt sources. VAAPI on Intel is about as
fast as QSV for ErsatzTV.
