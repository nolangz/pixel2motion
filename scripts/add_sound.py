#!/usr/bin/env python3
"""Put rendered sound into a finished motion page.

    python3 scripts/add_sound.py logo_motion.html outputs/sound        # updates the page in place
    python3 scripts/add_sound.py logo_motion.html --remove

Adds a small control: Off / SFX / Motif / Both. The page stays silent until someone presses it, and
`?t=<ms>` and `?static=1` never show or load it, so frame checks keep giving the same pixels.
Running it again replaces the earlier sound. The page stays one self-contained file.
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np

import p2m_sound as snd

START, END = "<!-- p2m-sound:start -->", "<!-- p2m-sound:end -->"
PLAYER = Path(__file__).with_name("p2m_sound_player.js")

CSS = """
.p2m-sound { display: inline-flex; align-items: center; padding: 3px; border: 1px solid var(--border, #ccc); border-radius: 999px;
  background: var(--surface, #f4f4f4); color: var(--text-secondary, #555); font: 12px/1.2 system-ui, sans-serif; }
.p2m-sound-title { padding: 0 6px 0 11px; }
.p2m-sound label { position: relative; cursor: pointer; }
.p2m-sound input { position: absolute; inset: 0; margin: 0; opacity: 0; cursor: pointer; }
.p2m-sound label span { display: block; padding: 6px 12px; border-radius: 999px; }
.p2m-sound label:hover span { color: var(--text-primary, #111); }
.p2m-sound input:checked + span { background: var(--text-primary, #222); color: var(--bg, #fff); }
.p2m-sound input:focus-visible + span { outline: 2px solid var(--text-primary, #222); outline-offset: 2px; }
.p2m-sound-note { margin: 0; max-width: 62ch; padding: 7px 14px; border-radius: 14px; background: var(--surface, #f4f4f4); color: var(--text-primary, #222);
  font: 13px/1.45 system-ui, sans-serif; }
.p2m-sound-dock { position: fixed; left: 16px; bottom: 16px; z-index: 5; display: grid; justify-items: start; gap: 8px; }
@media (max-width: 420px) { .p2m-sound-title { display: none; } }
""".strip()

BOOT = """
(() => {
  const query = new URLSearchParams(location.search);
  if (query.has("t") || query.has("static")) return;
  const data = JSON.parse(document.getElementById("p2m-sound-data").textContent);
  let host = data.dock ? null : document.querySelector(".controls");
  if (!host) {
    host = Object.assign(document.createElement("div"), { className: "p2m-sound-dock" });
    document.body.append(host);
  }
  P2MSound.mount({ host, data, options: data.options, title: data.label });
})();
""".strip()


def centre(x: np.ndarray) -> float:
    """Centre of the energy in seconds; the player compares it to find the delay of its MP3 decoder."""
    p = np.sum(x ** 2, axis=1)
    return float(np.sum(p * np.arange(len(p))) / max(p.sum(), 1e-20) / snd.SR)


def encode(x: np.ndarray, kbps: int = 160) -> tuple[bytes, str]:
    """MP3 when ffmpeg can write it, else 16-bit WAV (about six times larger)."""
    with tempfile.TemporaryDirectory() as tmp:
        wav, mp3 = Path(tmp) / "a.wav", Path(tmp) / "a.mp3"
        snd.write_wav(wav, x)
        if shutil.which("ffmpeg"):
            cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(wav), "-c:a", "libmp3lame", "-b:a", f"{kbps}k", str(mp3)]
            if subprocess.run(cmd, capture_output=True).returncode == 0:
                return mp3.read_bytes(), "audio/mpeg"
        snd.write_wav(wav, x, bits=16)
        return wav.read_bytes(), "audio/wav"


def stem(x: np.ndarray, kbps: int = 160) -> dict:
    data, mime = encode(x, kbps)
    return {"src": f"data:{mime};base64,{base64.b64encode(data).decode()}", "centre": round(centre(x), 6)}


def sound_data(folder: Path) -> dict:
    """What the player needs, from a folder written by render_sound.py."""
    report = json.loads((folder / "sound_report.json").read_text(encoding="utf-8"))
    stems = {}
    for name in ("sfx", "motif"):
        x, _ = snd.read_audio(folder / f"logo_{name}.wav")
        if np.abs(x).max() > 1e-4:
            stems[name] = stem(x)
    options = [{"label": "Off", "tracks": []}]
    options += [{"label": {"sfx": "SFX", "motif": "Motif"}[n], "tracks": [n]} for n in stems] if len(stems) > 1 else []
    options.append({"label": "Both" if len(stems) > 1 else "On", "tracks": list(stems)})
    return {"title": report.get("title"), "speed": report["speed"], "label": "Sound", "stems": stems, "options": options}


def strip(html: str) -> str:
    return re.sub(rf"\s*{re.escape(START)}.*?{re.escape(END)}", "", html, flags=re.S)


def inject(html: str, data: dict) -> str:
    """The page with this sound in it, replacing any earlier one."""
    html = strip(html)
    at = html.lower().rfind("</body>")
    if at < 0:
        raise SystemExit("No </body> in the page: is this a finished motion page?")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    block = (f"{START}\n<style>\n{CSS}\n</style>\n<script type=\"application/json\" id=\"p2m-sound-data\">{payload}</script>\n"
             f"<script>\n{PLAYER.read_text(encoding='utf-8')}\n{BOOT}\n</script>\n{END}\n")
    return html[:at] + block + html[at:]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("html", type=Path, help="finished motion page")
    ap.add_argument("sound", type=Path, nargs="?", help="folder written by render_sound.py")
    ap.add_argument("--out", type=Path, help="write to another file instead of updating the page")
    ap.add_argument("--remove", action="store_true", help="take the sound out again")
    args = ap.parse_args()
    if not args.remove and not args.sound:
        ap.error("give the folder written by render_sound.py, or --remove")
    html = args.html.read_text(encoding="utf-8")
    out = args.out or args.html
    if args.remove:
        out.write_text(strip(html), encoding="utf-8")
        print(f"{out}: sound removed")
        return 0
    data = sound_data(args.sound)
    page = inject(html, data)
    out.write_text(page, encoding="utf-8")
    kinds = {s["src"][5:].split(";")[0] for s in data["stems"].values()}
    print(f"{out}: {' / '.join(o['label'] for o in data['options'])}, {', '.join(sorted(kinds))}, page is {len(page.encode()) / 1e6:.2f} MB")
    if "audio/wav" in kinds:
        print("  ffmpeg was not found, so the sound went in as WAV; with ffmpeg installed the page gets much smaller", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
