#!/usr/bin/env python3
"""Export a finished motion page as an MP4 with its sound.

    python3 scripts/export_video.py logo_motion.html --sound outputs/sound --out outputs/logo_motion.mp4
    python3 scripts/export_video.py logo_motion.html --sound outputs/sound --track sfx --size 1080x1080

Every frame is seeked, not recorded, so none is dropped and picture and sound share one clock. The last
frame stays until the sound has died away. Needs ffmpeg.
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

import p2m_sound as snd
from p2m_page import open_page

TRACKS = {"both": "logo_sound.wav", "sfx": "logo_sfx.wav", "motif": "logo_motif.wav"}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("html", type=Path, help="finished motion page")
    ap.add_argument("--sound", type=Path, help="folder written by render_sound.py; leave out for a silent video")
    ap.add_argument("--track", choices=TRACKS, default="both")
    ap.add_argument("--out", type=Path, default=Path("outputs/logo_motion.mp4"))
    ap.add_argument("--size", default="1920x1080", help="WIDTHxHEIGHT in pixels, even numbers")
    ap.add_argument("--fps", type=int, default=60)
    ap.add_argument("--duration", type=float, help="length of the animation in ms (default: from the sound report or the page)")
    ap.add_argument("--speed", type=float, help="playback speed (default: the speed the sound was made for)")
    ap.add_argument("--hold", type=float, default=0.6, help="seconds the final frame stays at least")
    args = ap.parse_args()
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg is needed to write video: https://ffmpeg.org/download.html")
    try:
        width, height = (int(v) for v in args.size.lower().split("x"))
    except ValueError:
        ap.error("--size looks like 1920x1080")
    if width % 2 or height % 2:
        ap.error("--size needs even numbers")

    report, audio, seconds = {}, [], 0.0
    if args.sound:
        report = json.loads((args.sound / "sound_report.json").read_text(encoding="utf-8"))
        wav = args.sound / TRACKS[args.track]
        x, rate = snd.read_audio(wav)
        seconds, audio = len(x) / rate, ["-i", str(wav)]
    speed = args.speed or report.get("speed", 1.0)
    if report and abs(speed - report["speed"]) > 1e-6:
        sys.exit(f"The sound was made for speed {report['speed']}. Change \"speed\" in the sheet and render it again instead.")

    with open_page(args.html, (width, height)) as page:
        page.seek(0)
        duration = args.duration or report.get("duration_ms") or page.duration()
        if not duration:
            sys.exit("The page does not say how long it is (data-p2m-duration): pass --duration in ms")
        play = duration / 1000 / speed
        total = max(play + args.hold, seconds)
        count = math.ceil(play * args.fps) + 1
        args.out.parent.mkdir(parents=True, exist_ok=True)
        cmd = ["ffmpeg", "-v", "error", "-y", "-f", "image2pipe", "-framerate", str(args.fps), "-c:v", "png", "-i", "-", *audio,
               "-vf", f"tpad=stop_mode=clone:stop_duration={total:.3f},scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
               "-c:v", "libx264", "-preset", "medium", "-crf", "15", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
               *(["-c:a", "aac", "-b:a", "256k"] if audio else []), "-movflags", "+faststart", "-t", f"{total:.3f}", str(args.out)]
        ff = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        try:
            for k in range(count):
                page.seek(min(1000 * speed * k / args.fps, duration))
                ff.stdin.write(page.page.screenshot(type="png"))
            ff.stdin.close()
        except BrokenPipeError:
            pass
        if ff.wait():
            return 1
    print(f"{args.out}: {width}x{height}, {args.fps} fps, {total:.2f} s ({play:.2f} s of motion), " + (f"track: {args.track}" if audio else "silent"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
