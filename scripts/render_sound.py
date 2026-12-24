#!/usr/bin/env python3
"""Render a sound sheet and check the result.

    python3 scripts/render_sound.py --list                      # what the library offers
    python3 scripts/render_sound.py sound.json --sound-requests # Codex: print Sound tool arguments before generation
    python3 scripts/render_sound.py sound.json --out outputs/sound
    python3 scripts/render_sound.py sound.json --out outputs/sound --html logo_motion.html   # + sound_strip.png

Writes logo_sound.wav (the mix), logo_sfx.wav and logo_motif.wav (stems that add up to the mix),
motif.wav (if requested), motif.mid (local notes only) and sound_report.json. The checks
measure the files that were written; they cannot judge taste, so a person still has to listen.
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

import numpy as np

import p2m_sound as snd
from p2m_sound import SR, samps, to_db


# ------------------------------------------------------------------------------------------------ checks
def measured_attack(x: np.ndarray, t: float) -> tuple[float, float]:
    """(ms between the planned moment and the measured attack, height of that attack in dB)."""
    i = samps(t)
    a, b = max(0, i - samps(0.045)), min(len(x), i + samps(0.07))
    e = np.abs(x[a:b]).max(axis=1)
    w = samps(0.002)
    e = np.lib.stride_tricks.sliding_window_view(np.concatenate([np.zeros(w - 1), e]), w).max(axis=1)
    k = max(0, i - samps(0.012) - a)
    base = float(np.percentile(e[:k], 90)) if k > 8 else 0.0
    top = float(e[k:].max()) if len(e) > k else 0.0
    if top < 1e-6:
        return 0.0, 0.0
    s = max(0, i - samps(0.03) - a)
    j = s + int(np.argmax(e[s:] >= base + 0.45 * (top - base)))
    return (a + j - i) / SR * 1000, to_db(top) - to_db(max(base, 1e-9))


def note_error(x: np.ndarray, t: float, note: float, until: float) -> tuple[float, float]:
    """(cents away from the written note, how far its fundamental or octave stands out in dB)."""
    seg = x[samps(t + 0.02):samps(min(until, t + 0.6))].mean(axis=1)
    if len(seg) < samps(0.05):
        return 0.0, 0.0
    n = 1 << 18
    spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)), n))
    best = (0.0, -99.0)
    for h in (1, 2):
        f = snd.hz(note) * h
        lo, hi = int(f * 2 ** (-0.8 / 12) * n / SR), int(f * 2 ** (0.8 / 12) * n / SR)
        k = lo + int(np.argmax(spec[lo:hi]))
        around = np.concatenate([spec[int(lo * 0.8):lo], spec[hi:int(hi * 1.25)]])
        rise = to_db(spec[k]) - to_db(np.median(around))
        if rise > best[1] + 6:
            best = (1200 * float(np.log2(k * SR / n / f)), rise)
    return best


def heard(x: np.ndarray, t: float, dur: float = 0.15) -> float:
    seg = x[samps(t):samps(t + dur)]
    return snd.loudest(seg) if len(seg) > 100 else -120.0


def check(mix: snd.Mix) -> list[dict]:
    """Every row: {"ok": True / False / None, "what", "detail"}. None is information only."""
    rows, sheet = [], mix.sheet
    recordings = getattr(mix, "recordings", None)
    add = lambda ok, what, detail: rows.append({"ok": None if ok is None else bool(ok), "what": what, "detail": detail})
    s = mix.stats
    want = float(sheet.data.get("loudness", -18))
    add(abs(s["lufs"] - want) < 1.5, "loudness", f"{s['lufs']} LUFS (asked for {want:g}), true peak {s['true_peak_db']} dBTP, limiter {s['limiter_db']} dB")

    late, masked, total = [], [], 0
    for c in mix.cues:
        if c["action"] not in ("hit", "run", "note"):
            continue
        for t in c["at"] if isinstance(c["at"], list) else [c["at"]]:
            off, height = measured_attack(mix.motif if c["bus"] == "motif" else mix.sfx, t)
            name = sheet.name(c["note"]) if c["bus"] == "motif" else (c["for"] or str(c["sound"]))
            total += 1
            if height < 3:
                masked.append(f"{name} @{t * 1000 * sheet.speed:.0f}")
            elif not -12 <= off <= 18:
                late.append(f"{name} @{t * 1000 * sheet.speed:.0f} ({off:+.0f} ms)")
    if total:
        add(not late, "sync", f"{total - len(late) - len(masked)}/{total} attacks measured within -12/+18 ms of their time" + (f"; off: {', '.join(late[:6])}" if late else ""))
    if masked:
        add(None, "soft entries", f"no clear attack (under something already sounding): {', '.join(masked[:8])}")

    notes = [c for c in mix.cues if c["action"] == "note"]
    if notes:
        errors, covered = [], []
        for i, c in enumerate(notes):
            later = [d["at"] for d in notes[i + 1:] if d["at"] > c["at"] + 0.05]
            cents, rise = note_error(mix.motif, c["at"], c["note"], later[0] if later else 9e9)
            errors.append((abs(cents), rise, f"{sheet.name(c['note'])} {cents:+.0f}c"))
            lead = heard(mix.motif, c["at"]) - heard(mix.sfx, c["at"])
            if lead < 2:
                covered.append(f"{sheet.name(c['note'])} ({lead:+.0f} dB)")
        add(all(e < 30 and r > 6 for e, r, _ in errors), "motif in tune", ", ".join(t for _, _, t in errors))
        add(not covered, "motif on top", "every note is louder than the SFX around it" if not covered else "SFX cover: " + ", ".join(covered) + ". Lower or move those SFX")
        if any(c["bus"] == "sfx" for c in mix.cues):
            under = snd.loudest(mix.motif) - snd.loudest(mix.sfx)
            add(0 <= under <= 11, "balance", f"loudest SFX {under:.0f} dB under the loudest motif note" + ("" if under <= 11 else ". Nobody will hear them: raise the SFX levels") + ("" if under >= 0 else ". Lower the SFX: the motif is the part to remember"))
        span = notes[-1]["at"] - notes[0]["at"]
        names = "-".join(sheet.name(c["note"]) for c in notes)
        add(2 <= len(notes) <= 6, "motif can be hummed", f"{len(notes)} notes over {span:.2f} s: {names}")
        quick = [b["at"] - a["at"] for a, b in zip(notes, notes[1:]) if b["at"] - a["at"] > 0.03]
        if quick and min(quick) < 0.09:
            add(False, "motif speed", f"two notes are only {min(quick) * 1000:.0f} ms apart: that is heard as a strum, not a tune")
    elif recordings:
        from p2m_codex_sound import attack_sample
        add(None, "Sound recordings", f"{', '.join(recordings)}. Review cue timing and pitch by ear.")
        for name, info in recordings.items():
            # Check the actual file boundary before zero padding. A rapid drop
            # earlier in a recording can simply be a short impact.
            stem = getattr(mix, name)[:samps(info["end_ms"] / 1000)]
            tail_db = to_db(np.abs(stem[-samps(0.005):]).max() / np.abs(stem).max())
            add(tail_db < -30, f"{name} ending", f"last 5 ms peak {tail_db:.1f} dB relative to stem peak")
            if "target_ms" in info:
                attack = attack_sample(stem) * 1000 / SR
                error = attack - info["target_ms"]
                add(-12 <= error <= 18, f"{name} attack", f"{attack:.1f} ms on the playback clock ({error:+.1f} ms from target)")
        if len(recordings) == 2:
            under = snd.loudest(mix.motif) - snd.loudest(mix.sfx)
            add(0 <= under <= 11, "balance", f"loudest SFX {under:.1f} dB under the loudest motif")
    else:
        add(None, "motif", "none in this sheet")

    if sheet.data.get("landing") or (recordings and "landing" in sheet.data):
        t = sheet.sec(sheet.data["landing"], "landing")
        p = snd._moving_power(snd._k_weight(mix.full), 0.05)
        top = int(np.argmax(p)) / SR
        add(-0.08 <= top - t <= 0.3, "loudest at the landing", f"loudest 50 ms at {top * 1000 * sheet.speed:.0f} ms, landing at {t * 1000 * sheet.speed:.0f} ms")

    p = snd._moving_power(mix.full, 0.3)
    i = int(np.argmax(p))
    seg = mix.full[i:i + samps(0.3)]
    phone = snd.loudest(snd.eq(seg, hp=300, lp=7000, steep=True), 0.1) - snd.loudest(seg, 0.1)
    add(phone > -7, "phone speaker", f"the loudest moment loses {max(0, -phone):.1f} dB without its lows")
    mono = to_db(np.sqrt(np.mean(mix.full.mean(axis=1) ** 2))) - to_db(np.sqrt(np.mean(mix.full ** 2)))
    add(mono > -4, "mono", f"{mono:+.1f} dB when both channels are summed")

    if recordings:
        return rows  # Recorded endings were checked above. There is no local event list.
    p = 10 * np.log10(snd._moving_power(mix.full, 0.05)[:: samps(0.01)] + 1e-12)
    last = max([mix.end * 0.5] + [max(c["at"]) if isinstance(c["at"], list) and c["at"] else c["at"] for c in mix.cues if c["at"] not in ([], None)])
    tail = p[min(len(p) - 8, int(last * 100) + 20):]
    drop = max((tail[k] - tail[k + 6] for k in range(len(tail) - 6) if tail[k] > p.max() - 40), default=0.0)
    add(drop < 16, "ending", f"rings {max(0.0, mix.seconds - mix.end):.1f} s past the animation, steepest fall {drop:.0f} dB in 60 ms, ends at {tail[-1] - p.max():.0f} dB")

    events = sheet.data.get("sfx", [])
    beats = sum(len(c["at"]) for c in mix.cues if c["bus"] == "sfx")
    busy = len(events) > 4 + 3 * mix.end or beats > 14 * mix.end
    add(not busy, "economy", f"{len(events)} SFX entries, {beats} single attacks in {mix.end:.1f} s" + (". Take some out: silence makes the rest read" if busy else ""))
    nameless = [i for i, e in enumerate(events) if not e.get("for")]
    add(not nameless, "every SFX answers the picture", 'all entries say what they are "for"' if not nameless else f'entries {nameless} have no "for": tie them to something on screen or drop them')
    return rows


# ------------------------------------------------------------------------------------------------- strip
def _font(size: int):
    from PIL import ImageFont
    for path in ("/System/Library/Fonts/PingFang.ttc", "/System/Library/Fonts/Hiragino Sans GB.ttc", "/System/Library/Fonts/STHeiti Medium.ttc",
                 "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "C:/Windows/Fonts/msyh.ttc", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if Path(path).is_file():
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


def strip(mix: snd.Mix, html: Path, out: Path) -> None:
    """The picture and both stems on one time axis."""
    from io import BytesIO

    from PIL import Image, ImageDraw

    from p2m_page import open_page
    sheet = mix.sheet
    width, left, per = 1680, 78, 9
    total = min(mix.seconds, mix.end + 1.2)
    x_of = lambda sec: left + sec / total * (width - left - 16)
    cell = (width - left - 16) / total * mix.end / per
    frames = []
    with open_page(html, (900, 600)) as page:
        for k in range(per + 1):
            ms = sheet.duration * k / per
            page.seek(ms)
            shot = Image.open(BytesIO(page.page.locator("#logo-root").screenshot())).convert("RGB")
            shot.thumbnail((int(cell * 0.94), 120))
            frames.append((ms, shot))
    fh = max(s.height for _, s in frames)
    top = 40 + fh
    rows = {"motif": (top + 24, 132, (188, 74, 38)), "sfx": (top + 186, 132, (38, 92, 150))}
    labels = [c for c in mix.cues if c["bus"] == "sfx"]
    height = top + 340 + 19 * len(labels) + 20
    im = Image.new("RGB", (width, height), "white")
    d = ImageDraw.Draw(im)
    small, body = _font(13), _font(15)
    for ms, shot in frames:
        x = x_of(ms / 1000 / sheet.speed)
        im.paste(shot, (int(np.clip(x - shot.width / 2, left - 20, width - shot.width)), 26))
        d.text((x - 16, 6), f"{ms:.0f}", fill="#555", font=small)
    for name, t in sheet.marks.items():
        x = x_of(t / 1000 / sheet.speed)
        d.line([(x, top), (x, height - 16)], fill="#d9c9a0", width=2)
        d.text((x + 4, top + 1), name, fill="#8a6d1f", font=small)
    for name, (y0, h, colour) in rows.items():
        sig = np.abs(getattr(mix, name)[: samps(total)]).max(axis=1)
        d.text((8, y0 + h / 2 - 9), name, fill=colour, font=body)
        chunks = np.array_split(sig, width - left - 16)
        scale = h / 2 / max(np.abs(mix.full).max(), 1e-9)
        for i, c in enumerate(chunks):
            v = c.max() * scale
            d.line([(left + i, y0 + h / 2 - v), (left + i, y0 + h / 2 + v)], fill=colour)
    notes = [c for c in mix.cues if c["action"] == "note"]
    if notes:
        lo, hi = min(c["note"] for c in notes), max(c["note"] for c in notes)
        for c in notes:
            y = rows["motif"][0] + 104 - (c["note"] - lo) / max(hi - lo, 1) * 92
            x = x_of(c["at"])
            d.rounded_rectangle([x, y - 9, x + 40, y + 9], 4, fill="#fbe9df", outline=rows["motif"][2])
            d.text((x + 6, y - 9), sheet.name(c["note"]), fill="#7a2c10", font=small)
    y = top + 330
    for c in labels:
        a, b = x_of(c["start"]), x_of(min(c["end"], total))
        d.rectangle([a, y + 5, max(b, a + 2), y + 13], fill="#d4e2f0")
        for t in c["at"]:
            d.line([(x_of(t), y + 1), (x_of(t), y + 17)], fill="#1b4f86", width=2)
        text = f"{c['action']} {c['sound'] if isinstance(c['sound'], str) else '+'.join(i if isinstance(i, str) else i[0] for i in c['sound'])}  {c['for']}"
        w = d.textlength(text, font=small)
        d.text((b + 8 if b + 8 + w < width else max(left, a - w - 8), y), text, fill="#333", font=small)
        y += 19
    out.parent.mkdir(parents=True, exist_ok=True)
    im.save(out)
    print(f"strip -> {out}")


# ------------------------------------------------------------------------------------------------ command
def list_library() -> None:
    lib = snd.Library()
    for kind, title in (("whoosh", "whooshes, recorded  (whoosh)"), ("texture", "textures to perform with  (whoosh, bed, rise)"),
                        ("rise", "swells  (rise)"), ("hit", "one-shots  (hit, run, reversed in rise)")):
        print(f"\n{title}")
        for name, m in lib.sounds.items():
            if m["kind"] == kind:
                print(f"  {name:13s} {m['seconds']:5.2f} s  {'tunable  ' if 'hz' in m else '         '}{m['feel']}")
    print("\nvoices  (motif, tone, and with a note in hit / run / rise)")
    for name, v in snd.VOICES.items():
        print(f"  {name:13s} {v['feel']}")
    print('\nYour own files work too: use a path relative to the sheet, e.g. "hit": "mine/stamp.wav".')


def motif_alone(sheet: dict, base: Path, lib: snd.Library) -> snd.Mix:
    """The motif without the picture: starts at once, for an app, a podcast, a notification."""
    solo = {k: v for k, v in copy.deepcopy(sheet).items() if k not in ("sfx", "landing", "form", "notes")}
    s = snd.Sheet(solo, base)
    t0 = min(n["ms"] for n in snd.motif_notes(s))
    chords = solo["motif"].get("chord") or []
    chords = [chords] if isinstance(chords, dict) else chords
    t0 = min([t0] + [s.ms(c["at"]) for c in chords]) - 15 * s.speed
    solo["motif"]["notes"] = [{**(n if isinstance(n, dict) else dict(zip(("note", "at", "level"), n)))} for n in solo["motif"]["notes"]]
    for item in solo["motif"]["notes"] + chords:
        item["at"] = s.ms(item["at"]) - t0
    solo["motif"]["chord"] = chords
    last = max(item["at"] for item in solo["motif"]["notes"])
    return snd.render({**solo, "marks": {}, "duration": last + 600}, base, lib)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("sheet", type=Path, nargs="?", help="sound sheet (JSON)")
    ap.add_argument("--out", type=Path, default=Path("outputs/sound"), help="folder for the files (default outputs/sound)")
    ap.add_argument("--html", type=Path, help="finished page: also draw sound_strip.png, picture and sound on one time axis")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="print the sound library and voices")
    mode.add_argument("--sound-requests", action="store_true", help="print generate_audio arguments for Codex, without generating or mixing")
    args = ap.parse_args()
    if args.list:
        list_library()
        return 0
    if not args.sheet:
        ap.error("give a sound sheet, or --list")
    try:
        data = json.loads(args.sheet.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise snd.SheetError("expected a sound sheet object")
        if args.sound_requests or "codex" in data:
            from p2m_codex_sound import SoundPlan
            plan = SoundPlan(data, args.sheet.parent)
            if args.sound_requests:
                print(json.dumps(plan.requests(), ensure_ascii=False, indent=2))
                return 0
            mix = plan.render(args.out)
            solo = None
        else:
            lib = snd.Library(extra=args.sheet.parent)
            mix = snd.render(data, args.sheet.parent, lib)
            solo = motif_alone(data, args.sheet.parent, lib) if data.get("motif") else None
    except (TypeError, ValueError, OSError) as err:
        print(f"{args.sheet}: {err}", file=sys.stderr)
        return 2
    files = {"logo_sound.wav": mix.full, "logo_sfx.wav": mix.sfx, "logo_motif.wav": mix.motif}
    if solo:
        files["motif.wav"] = solo.motif
    elif "codex" in data and "motif" in mix.recordings:
        files["motif.wav"] = mix.motif
    for name, x in files.items():
        snd.write_wav(args.out / name, x)
    if solo:
        snd.write_midi(args.out / "motif.mid", snd.motif_notes(mix.sheet), f"{data.get('title', 'logo')} motif")
    for key, name in (("full", "logo_sound.wav"), ("sfx", "logo_sfx.wav"), ("motif", "logo_motif.wav")):
        setattr(mix, key, snd.read_audio(args.out / name)[0])      # check what was written, not what was meant

    rows = check(mix)
    print(f"{data.get('title', args.sheet.stem)}: {mix.end:.2f} s of picture, {mix.seconds:.2f} s of sound -> {args.out}/")
    for r in rows:
        print(f"  {'ok  ' if r['ok'] else 'info' if r['ok'] is None else 'WARN'}  {r['what']}: {r['detail']}")
    report = {"title": data.get("title"), "speed": mix.sheet.speed, "duration_ms": mix.sheet.duration, "seconds": round(mix.seconds, 3),
              "marks_ms": mix.sheet.marks, "stats": mix.stats, "checks": rows,
              "cues": [{**c, "at": [round(t, 4) for t in c["at"]] if isinstance(c["at"], list) else round(c["at"], 4),
                        **({"note": mix.sheet.name(c["note"])} if "note" in c else {"start": round(c["start"], 3), "end": round(c["end"], 3)})} for c in mix.cues]}
    if "codex" in data:
        report.update(provider="codex-sound", recordings=mix.recordings)
    (args.out / "sound_report.json").write_text(json.dumps(report, indent=1, ensure_ascii=False), encoding="utf-8")
    if args.html:
        strip(mix, args.html, args.out / "sound_strip.png")
    return 1 if any(r["ok"] is False for r in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
