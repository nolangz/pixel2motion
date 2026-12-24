#!/usr/bin/env python3
"""Propose motifs for a logo: two to five notes on the beats of its animation, for a person to choose from.

    python3 scripts/compose_motif.py sound.json --mood calm --html logo_motion.html    # six ideas
    python3 scripts/compose_motif.py sound.json --mood calm --html logo_motion.html --page 2    # six others
    python3 scripts/compose_motif.py sound.json --notes "D4 A4 F#5" --html logo_motion.html     # your tune
    python3 scripts/compose_motif.py sound.json --hum hum.m4a --html logo_motion.html           # hummed
    python3 scripts/compose_motif.py sound.json --use C        # write idea C into the sheet

The sheet needs at least "duration" and "landing"; its marks are the beats notes can fall on. SFX that are
already in the sheet play along. With --html every idea can be heard on the real animation, in
outputs/motif/motif_audition.html. The ideas differ in shape, number of notes, place on the timeline and
voice on purpose. Which one belongs to the brand is a decision for ears.
"""
from __future__ import annotations

import argparse
import json
import sys
import zlib
from pathlib import Path

import numpy as np

import p2m_sound as snd

# length of one beat (ms as heard), (melody voice, voice under the landing), scales
MOODS = {
    "playful": (150, [("marimba", "marimba"), ("pizz", "pizz"), ("marimba+glock", "marimba"), ("piano", "piano")], ["major", "mixolydian", "lydian"]),
    "friendly": (180, [("marimba", "marimba"), ("piano", "piano"), ("marimba+glock", "marimba"), ("harp", "strings")], ["major", "major", "lydian"]),
    "energetic": (135, [("piano+glock", "timpani"), ("marimba", "timpani"), ("vibes", "timpani"), ("pizz", "timpani")], ["major", "mixolydian", "dorian"]),
    "trustworthy": (200, [("vibes", "strings"), ("piano", "piano"), ("piano+vibes", "strings"), ("harp", "strings")], ["major"]),
    "elegant": (260, [("harp", "strings"), ("piano", "strings"), ("harp+glass", "strings"), ("felt", "strings")], ["lydian", "major", "dorian"]),
    "calm": (300, [("felt", "strings"), ("harp", "strings"), ("felt+glass", "strings"), ("glass", "strings")], ["major", "lydian"]),
}
CENTRE = {"piano": 70, "felt": 67, "harp": 69, "marimba": 71, "glock": 86, "pizz": 71, "vibes": 72, "glass": 80, "strings": 67, "timpani": 48}

# name, scale steps (0 = tonic, 7 = octave, -3 = fifth below), which note lands, gaps in beats, chord steps
# under the landing, moods it suits, what it says. Left out on purpose because everybody knows them already:
# 0 4 7 (2001), 4 4 5 4 7 (Happy Birthday), 0 0 4 4 (Twinkle), 2 1 0 (Three Blind Mice), and the four-note
# turns over 0 1 2 -3 (Westminster chimes).
SHAPES = [
    ("arrival", (4, 7), 1, (2,), (-7, -3, 2), "trustworthy energetic friendly", "a fourth up into the home note: here we are"),
    ("open door", (0, 4), 1, (2,), (-7, -3, 1), "calm elegant trustworthy", "an open fifth, neither happy nor sad: room for whatever comes next"),
    ("long look", (2, 7), 1, (3,), (-7, -3, 2), "elegant calm", "one wide interval, sung rather than struck"),
    ("sunrise", (0, 4, 9), 0, (2, 2), (-7, -3, 1), "calm elegant trustworthy", "every note climbs further than the one before"),
    ("one step more", (4, 7, 8), 1, (2, 2), (-7, -3, 2), "friendly trustworthy playful", "lands at home, then lifts one step further: it keeps going"),
    ("breathe out", (7, 6, 4), 0, (2, 2), (-7, -3, 2), "calm elegant", "falls gently and stays open"),
    ("small step, big step", (0, 1, 4), 2, (1, 2), (-7, -3, 1), "trustworthy friendly calm", "a careful step, then a confident one"),
    ("crouch and jump", (4, 2, 7), 2, (1, 2), (-7, -3, 2), "playful energetic friendly", "dips before it leaps: anticipation, in notes"),
    ("knock knock", (0, 0, 4), 2, (1, 1), (-7, -3, 1), "playful friendly", "two knocks and the door opens"),
    ("handrail", (4, 5, 7), 2, (1, 1), (-7, -3, 2), "friendly trustworthy", "walks up to the home note without a leap"),
    ("fanfare", (2, 4, 7), 2, (1, 1), (-7, -3, 2), "energetic friendly", "the chord from the inside out: bright and quick"),
    ("no third", (7, 4, 8), 2, (1, 1), (-7, -3, 1), "energetic trustworthy playful", "fifth and second only: modern, takes the colour of the picture"),
    ("glance back", (9, 8, 4), 0, (1, 2), (-7, -3, 1), "elegant playful calm", "starts at the top and lets go"),
    ("curious", (0, 2, 1, 4), 3, (1, 1, 1), (-7, -3, 2), "playful friendly", "two up, one back, then further than before"),
    ("bounce", (4, 7, 4, 8), 1, (1, 1, 1), (-7, -3, 1), "playful energetic", "hits, drops, and comes up higher"),
    ("signature", (7, 8, 6, 7), 3, (1, 1, 1), (-7, -3, 2), "elegant trustworthy", "circles the home note and closes, like a signed name"),
    ("held breath", (0, 4, 8, 7), 2, (1, 1, 3), (-7, -3, 1), "elegant calm trustworthy", "leans on the neighbour note, then resolves"),
    ("up the stairs", (0, 1, 2, 4, 7), 4, (1, 1, 1, 1), (-7, -3, 2), "energetic playful", "a run-up with one long jump at the end"),
    ("tumble", (7, 4, 5, 2, 4), 0, (1, 1, 1, 1), (-7, -3, 1), "playful", "lands first, then rolls to rest"),
    ("far and near", (0, 9, 8, 7), 0, (1, 1, 2), (-7, -3, 2), "elegant friendly", "a wide reach, then three steps home"),
]

# Registered sound marks whose notes are published, as steps in semitones. Not a legal search.
KNOWN = {"the NBC chimes": (9, -4), "the Intel chime": (0, 5, -5, 7), "the Telekom / T-Mobile jingle": (0, 0, 4, -4)}


def resembles(notes: list[float]) -> str | None:
    """Name of a well-known sound mark with the same melody, or almost the same."""
    steps = tuple(int(round(b - a)) for a, b in zip(notes, notes[1:]))
    for name, mark in KNOWN.items():
        core = tuple(s for s in mark if s)
        mine = tuple(s for s in steps if s)
        if len(mine) >= 2 and (steps == mark or mine == core or " ".join(map(str, core)) in " ".join(map(str, steps)) and len(core) > 2):
            return name
    return None


def step_note(tonic: float, scale: str, step: int) -> float:
    s = snd.SCALES[scale]
    return tonic + s[step % 7] + 12 * (step // 7)


def key_name(tonic: float, scale: str) -> str:
    return f"{snd.note_name(60 + round(tonic) % 12, snd.flat_key(round(tonic) % 12, scale))[:-1]} {scale}"


def best_key(notes: list[float], weights: list[float]) -> str:
    """The key a given tune most likely sits in: its notes fit the scale, first and last are at home."""
    best, name = -9.0, "C major"
    for tonic in range(12):
        for scale, bonus in (("major", 0.2), ("minor", 0.0)):
            s = [(tonic + d) % 12 for d in snd.SCALES[scale]]
            fit = sum(w * (1 if round(n) % 12 in s else -2) for n, w in zip(notes, weights)) / sum(weights)
            for n, w in ((notes[-1], 1.0), (notes[0], 0.5)):
                fit += w * {0: 0.6, 2: 0.25, 4: 0.4}.get(s.index(round(n) % 12) if round(n) % 12 in s else -1, 0)
            if fit + bonus > best:
                best, name = fit + bonus, key_name(tonic, scale)
    return name


# ------------------------------------------------------------------------------------------ on the timeline
def place(gaps: list[float], lands: int, landing: float, beats: list[float], speed: float) -> list[float] | None:
    """Note times in ms. One note is on the landing; the others go to a picture beat when one is near enough."""
    at = {lands: landing}
    for side, order in ((1, range(lands, len(gaps))), (-1, range(lands - 1, -1, -1))):
        t = landing
        for i in order:
            gap = gaps[i] * speed
            near = [b for b in beats if side * (b - t) >= 110 * speed and abs(side * (b - t) - gap) <= 0.6 * gap]
            t = min(near, key=lambda b: abs(side * (b - t) - gap)) if near else t + side * gap
            at[i + 1 if side > 0 else i] = t
    first = min(at.values())
    if first < 0:                                   # the landing comes early: squeeze the notes before it
        k = (landing - 40 * speed) / (landing - first)
        at = {i: landing + (t - landing) * k if t < landing else t for i, t in at.items()}
    times = [round(at[i]) for i in sorted(at)]
    return times if min(np.diff(times)) >= 95 * speed else None


def motif(key, notes, times, voice, under, chord, landing, idea) -> dict:
    name = lambda n: snd.note_name(n, snd.flat_key(*snd.parse_key(key)))
    out = {"idea": idea, "voice": voice, "notes": []}
    top = int(np.argmax(np.abs(np.array(times) - landing) < 1)) if landing in times else len(times) - 1
    for i, (n, t) in enumerate(zip(notes, times)):
        out["notes"].append({"note": name(n), "at": t, "level": 0 if i == top else -2 if i < top else -1})
    if under == "timpani":
        out["chord"] = {"at": landing, "voice": under, "notes": [name(chord[0])], "level": -7}
    elif under == "strings":
        out["chord"] = {"at": landing, "voice": under, "notes": [name(c) for c in chord], "hold": 1500, "level": -11, "attack": 160}
    elif under:
        out["chord"] = {"at": landing, "voice": under, "notes": [name(chord[0])], "level": -8}
    return out


def traits(steps, lands: int, voice: str) -> dict:
    """What tells two motifs apart when you hear them."""
    d = np.diff(steps)
    turn = "up" if (d >= 0).all() else "down" if (d <= 0).all() else "up last" if d[-1] > 0 else "down last"
    where = "start" if lands == 0 else "end" if lands == len(steps) - 1 else "middle"
    return {"turn": turn, "count": len(steps), "where": where, "end": steps[-1] % 7, "voice": voice.split("+")[0], "wide": max(steps) - min(steps) > 7}


def spread(items: list[dict], start: float = 0.0) -> list[dict]:
    """Order ideas so that each is as unlike the ones before it as possible, best fit first."""
    weight = {"turn": 1.0, "count": 0.7, "where": 0.8, "end": 0.5, "voice": 0.9, "wide": 0.4}
    left, out = sorted(items, key=lambda c: -c["fit"]), []
    while left:
        def score(c):
            far = min((sum(w for k, w in weight.items() if c["traits"][k] != o["traits"][k]) for o in out[-7:]), default=0)
            return c["fit"] + 0.8 * far
        pick = max(left, key=score)
        out.append(pick)
        left = [c for c in left if c is not pick and c["shape"] != pick["shape"]] + [c for c in left if c is not pick and c["shape"] == pick["shape"] and c["again"]]
    return out


# -------------------------------------------------------------------------------------------------- ideas
def invent(sheet: snd.Sheet, mood: str, landing: float, beats: list[float]) -> list[dict]:
    beat, voices, scales = MOODS[mood]
    rng = np.random.default_rng(zlib.crc32(f"{sheet.data.get('title', '')}/{mood}".encode()))  # another logo, other ideas
    out, turn = [], int(rng.integers(12))
    for i, (name, steps, lands, gaps, chord, moods, idea) in enumerate(SHAPES):
        voice, under = voices[(i + turn) % len(voices)]
        scale = scales[(i + turn) % len(scales)]
        middle = np.mean([step_note(0, scale, s) for s in steps])
        tonic = round(CENTRE[voice.split("+")[0]] - middle + rng.integers(-2, 3))
        notes = [step_note(tonic, scale, s) for s in steps]
        times = place([g * beat for g in gaps], lands, landing, beats, sheet.speed)
        if not times or resembles(notes):
            continue
        low = [step_note(tonic, scale, c) for c in chord]
        low = [n - 12 * max(0, int(np.ceil((low[0] - 57) / 12))) for n in low]          # roots between C#3 and A3
        out.append({"shape": name, "again": False, "key": key_name(tonic, scale),
                    "motif": motif(key_name(tonic, scale), notes, times, voice, under, low, landing, f"{name}: {idea}"),
                    "fit": (1.0 if mood in moods else 0.0) + 0.5 * rng.random(), "traits": traits(steps, lands, voice)})
    return spread(out)


def arrange(sheet: snd.Sheet, mood: str, landing: float, beats: list[float], tunes: list[dict]) -> list[dict]:
    """Settings of a tune that is already decided: other voices, other places on the timeline, same notes."""
    beat, voices, _ = MOODS[mood]
    out = []
    for tune in tunes:
        raw, sung = tune["notes"], tune.get("gaps")
        key = best_key(raw, tune.get("weights") or [1.0] * len(raw))
        tonic, scale = snd.parse_key(key)
        for v, (voice, under) in enumerate(voices):
            lift = 12 * round((CENTRE[voice.split("+")[0]] - np.mean(raw)) / 12)        # same notes, in the octave where the voice sounds best
            notes = [n + lift for n in raw]
            root = tonic + 12 * int(np.ceil((46 - tonic) / 12))
            low = [root, root + 7, root + 14 + snd.SCALES[scale][2] - 2]
            ways = [("your rhythm, last note on the landing", sung, len(raw) - 1, []), ("your rhythm, first note on the landing", sung, 0, [])] if sung else []
            ways += [("on the beats of the picture, last note on the landing", [beat * 1.4] * (len(raw) - 1), len(raw) - 1, beats),
                     ("on the beats of the picture, first note on the landing", [beat * 1.4] * (len(raw) - 1), 0, beats)]
            for w, (how, gaps, lands, near) in enumerate(ways):
                times = place(gaps, lands, landing, near, sheet.speed)
                if times:
                    out.append({"shape": f"{tune['name']}{how}{voice}", "again": True, "key": key, "motif": motif(key, notes, times, voice, under, low, landing, f"{tune['name']}: {how}"),
                                "fit": 1.0 - 0.15 * v - 0.1 * w - 0.4 * tune.get("guess", 0),
                                "traits": {"turn": how, "count": 0, "where": tune["name"], "end": 0, "voice": voice.split("+")[0], "wide": False}})
    return spread(out)


def from_hum(path: Path) -> list[dict]:
    from p2m_hum import describe, transcribe
    heard = transcribe(path)
    print(describe(heard))
    notes = heard["notes"]
    if len(notes) > 6:
        print("  that is more than people can keep as a motif: using the first five; hum a shorter one for another choice")
        notes = notes[:5]
    if len(notes) < 2:
        raise snd.SheetError("one note is not a motif yet: hum at least two")
    gaps = [1000 * (b["at"] - a["at"]) for a, b in zip(notes, notes[1:])]
    squeeze = min(1.0, 1100 / sum(gaps))                                                 # people hum slower than logos move
    gaps = [max(g * squeeze, 115) for g in gaps]
    weights = [n["end"] - n["at"] for n in notes]
    tunes = [{"name": "as hummed", "notes": [float(n["note"]) for n in notes], "gaps": gaps, "weights": weights}]
    for i, n in enumerate(notes):
        if n["or"] is not None:
            other = [float(m["note"]) for m in notes]
            other[i] = float(n["or"])
            tunes.append({"name": f"note {i + 1} as {snd.note_name(n['or'])}", "notes": other, "gaps": gaps, "weights": weights, "guess": 1})
    return tunes[:3]


# -------------------------------------------------------------------------------------------------- output
def dump(sheet: dict) -> str:
    """JSON with one line per note and per sound, so the sheet stays readable and diffs stay small."""
    one = lambda v: json.dumps(v, ensure_ascii=False)
    def block(v, pad):
        if isinstance(v, list) and v and isinstance(v[0], (dict, list)):
            return "[\n" + ",\n".join(f"{pad}  {one(i)}" for i in v) + f"\n{pad}]"
        return one(v)
    rows = []
    for k, v in sheet.items():
        if k == "motif":
            v = "{\n" + ",\n".join(f"    {one(a)}: {block(b, '    ')}" for a, b in v.items()) + "\n  }"
        else:
            v = block(v, "  ")
        rows.append(f"  {one(k)}: {v}")
    return "{\n" + ",\n".join(rows) + "\n}\n"


def use(args) -> int:
    ideas = json.loads((args.out / "ideas.json").read_text(encoding="utf-8"))
    pick = ideas.get(args.use.upper())
    if not pick:
        raise snd.SheetError(f"no idea {args.use}; there are {', '.join(ideas)}")
    data = json.loads(args.sheet.read_text(encoding="utf-8"))
    data["key"], data["motif"] = pick["key"], pick["motif"]
    if "sfx" in data:
        data["sfx"] = data.pop("sfx")                                                    # the motif reads first
    args.sheet.write_text(dump(data), encoding="utf-8")
    print(f"{args.sheet}: motif {args.use.upper()} in {pick['key']}, {' '.join(n['note'] for n in pick['motif']['notes'])}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("sheet", type=Path, help='sound sheet with at least "duration" and "landing"')
    ap.add_argument("--mood", choices=MOODS, default="friendly", help="the personality chosen in references/motion-personality.md")
    ap.add_argument("--beats", help='moments notes may fall on: marks or ms, e.g. "sun,1509,dot" (default: all marks)')
    ap.add_argument("--notes", help='a tune that is already decided, e.g. "D4 A4 F#5"')
    ap.add_argument("--hum", type=Path, help="recording of someone humming, singing or whistling it")
    ap.add_argument("--html", type=Path, help="finished motion page: makes an audition page with the picture")
    ap.add_argument("--out", type=Path, default=Path("outputs/motif"))
    ap.add_argument("--count", type=int, default=6)
    ap.add_argument("--page", type=int, default=1, help="2 gives the next ideas")
    ap.add_argument("--use", metavar="LETTER", help="write this idea into the sheet")
    args = ap.parse_args()
    try:
        if args.use:
            return use(args)
        base = args.sheet.parent
        data = json.loads(args.sheet.read_text(encoding="utf-8"))
        sheet = snd.Sheet(data, base)
        if "landing" not in data:
            raise snd.SheetError('the sheet needs "landing": the moment the logo arrives (ms or a mark)')
        landing = round(sheet.ms(data["landing"], "landing"))
        beats = sorted({round(sheet.ms(b.strip() if not b.strip().replace(".", "").isdigit() else float(b), "--beats")) for b in args.beats.split(",")} if args.beats else {round(v) for v in sheet.marks.values()})
        if args.hum:
            tunes = from_hum(args.hum)
        elif args.notes:
            tunes = [{"name": "your notes", "notes": [snd.midi(n) for n in args.notes.replace(",", " ").split()]}]
        else:
            tunes = None
        if tunes and len(tunes[0]["notes"]) < 2:
            raise snd.SheetError("give at least two notes")
        ideas = arrange(sheet, args.mood, landing, beats, tunes) if tunes else invent(sheet, args.mood, landing, beats)
        ideas = ideas[(args.page - 1) * args.count: args.page * args.count]
        if not ideas:
            raise snd.SheetError("no more ideas for this mood; try another --mood, or --notes")
        lib = snd.Library(extra=base)
        mixes = [snd.render({**data, "key": c["key"], "motif": c["motif"]}, base, lib) for c in ideas]
    except (snd.SheetError, json.JSONDecodeError, OSError) as err:
        print(f"{args.sheet}: {err}", file=sys.stderr)
        return 2

    args.out.mkdir(parents=True, exist_ok=True)
    named, options, stems = {}, [{"label": "Off", "tracks": [], "note": "Pick a letter: the animation replays with that motif."}], {}
    for letter, c, mix in zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", ideas, mixes):
        m = c["motif"]
        names = " ".join(n["note"] for n in m["notes"])
        named[letter] = {"key": c["key"], "motif": m}
        snd.write_wav(args.out / f"{letter}.wav", mix.full)
        print(f"  {letter}  {names:20s} {m['voice']:14s} at {' '.join(str(n['at']) for n in m['notes'])} ms   {m['idea']}")
        known = resembles([snd.midi(n["note"]) for n in m["notes"]])
        if known:
            print(f"     WARN: the same melody as {known}, a protected sound mark. Change a note.")
        if args.html:
            from add_sound import stem
            stems[letter] = stem(mix.full, 128)
            options.append({"label": letter, "tracks": [letter], "note": f"{names} · {m['voice']} · {m['idea']}"})
    (args.out / "ideas.json").write_text(json.dumps(named, indent=1, ensure_ascii=False), encoding="utf-8")
    if args.html:
        from add_sound import inject
        page = args.out / "motif_audition.html"
        payload = {"title": data.get("title"), "speed": sheet.speed, "label": "Motif", "dock": True, "stems": stems, "options": options}
        page.write_text(inject(args.html.read_text(encoding="utf-8"), payload), encoding="utf-8")
        print(f"listen: {page}")
    print(f"then:   python3 scripts/compose_motif.py {args.sheet} --out {args.out} --use <letter>")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
