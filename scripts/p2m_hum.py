#!/usr/bin/env python3
"""Turn a hummed, sung, whistled or played melody into notes. Used by compose_motif.py --hum.

    python3 scripts/p2m_hum.py hum.m4a          # print what was heard, with how sure each note is

People hum between the keys and drift. So the tuning of the whole take is estimated first, every note
is then rounded in two independent ways (against that tuning, and as a step from the note before), and
where the two disagree the note is reported as a question instead of a fact.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np

import p2m_sound as snd

RATE, HOP, FRAME = 16000, 128, 1024


def track(x: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per 8 ms: pitch (fractional MIDI), clarity 0..1, level in dB. McLeod pitch method."""
    y = np.concatenate([np.zeros(FRAME // 2), x, np.zeros(FRAME)])
    count = len(x) // HOP + 1
    fr = y[np.arange(FRAME) + HOP * np.arange(count)[:, None]]
    ac = np.fft.irfft(np.abs(np.fft.rfft(fr, 2 * FRAME, axis=1)) ** 2, axis=1)[:, :FRAME // 2]
    sq = np.concatenate([np.zeros((count, 1)), np.cumsum(fr ** 2, axis=1)], axis=1)
    lag = np.arange(FRAME // 2)
    nsdf = 2 * ac / np.maximum(sq[:, FRAME - lag] + sq[:, [-1]] - sq[:, lag], 1e-12)
    lo, hi = RATE // 2000, RATE // 62
    pitch, clear = np.zeros(count), np.zeros(count)
    for i in range(count):
        r = nsdf[i]
        below = np.nonzero(r[1:hi] < 0)[0]                      # skip the slope that starts at lag 0
        a = max(lo, int(below[0]) + 1) if len(below) else hi
        k = np.arange(a + 1, hi - 1)
        k = k[(r[k] > r[k - 1]) & (r[k] >= r[k + 1])] if len(k) else k
        if not len(k):
            continue
        k = int(k[r[k] >= 0.88 * r[k].max()][0])
        a0, a1, a2 = r[k - 1], r[k], r[k + 1]
        shift = 0.5 * (a0 - a2) / min(a0 - 2 * a1 + a2, -1e-9)
        pitch[i], clear[i] = 69 + 12 * np.log2(RATE / (k + shift) / 440), min(1.0, a1)
    mid = fr[:, FRAME // 4:-FRAME // 4]
    return pitch, clear, 10 * np.log10(np.mean(mid ** 2, axis=1) + 1e-12)


def segment(pitch: np.ndarray, sounding: np.ndarray, change: float = 4.0) -> list[tuple[int, int]]:
    """Cheapest staircase through the pitch curve: vibrato and slides stay inside a note, steps start a new one."""
    if not sounding.any():
        return []
    grid = np.arange(np.floor(pitch[sounding].min()), np.ceil(pitch[sounding].max()) + 0.1, 0.1)
    rest = len(grid)                                            # one extra state: silence
    cost = np.full((len(pitch), rest + 1), 0.6)
    cost[sounding, :rest] = np.minimum(np.abs(pitch[sounding, None] - grid), 1.5)
    cost[~sounding, rest] = 0.0
    total, back = cost[0].copy(), np.zeros(cost.shape, int)
    for i in range(1, len(pitch)):
        best = int(np.argmin(total))
        move = total[best] + change < total
        back[i] = np.where(move, best, np.arange(rest + 1))
        total = np.minimum(total, total[best] + change) + cost[i]
    path = np.empty(len(pitch), int)
    path[-1] = int(np.argmin(total))
    for i in range(len(pitch) - 1, 0, -1):
        path[i - 1] = back[i][path[i]]
    cuts = [0, *(np.nonzero(np.diff(path))[0] + 1), len(path)]
    return [(a, b) for a, b in zip(cuts, cuts[1:]) if path[a] != rest]


def transcribe(path: Path) -> dict:
    """{"notes": [{"at", "end" (s), "pitch" (as sung), "note" (rounded), "or" (second reading) , "off" (cents)}], "tuning": cents}"""
    raw, rate = snd.read_audio(path)
    x = snd.repitch(snd.eq(snd.repitch(raw.mean(axis=1), rate / snd.SR), hp=60), snd.SR / RATE)
    pitch, clear, level = track(x)
    pad = np.pad(level, 9, mode="edge")
    around = np.lib.stride_tricks.sliding_window_view(pad, 19)  # a dip between two syllables on one pitch
    dip = np.minimum(around[:, :9].max(axis=1), around[:, 10:].max(axis=1)) - level > 7
    loud = (level > level.max() - 34) & ~dip
    sounding = loud & (clear > 0.7)
    spans = []
    for a, b in segment(pitch, sounding):                       # "da da da" on one pitch is three notes
        gaps = [i for i in range(a + 4, b - 6) if not loud[i:i + 3].any()]
        cuts = [a, *(g for g, before in zip(gaps, [-9, *gaps]) if g - before > 1), b]
        spans += zip(cuts, cuts[1:])
    notes = []
    for a, b in spans:
        idx = np.arange(a, b)[sounding[a:b]]
        if len(idx) * HOP / RATE < 0.06:
            continue
        core = idx[len(idx) // 5: max(len(idx) // 5 + 1, len(idx) * 9 // 10)]
        notes.append({"at": a * HOP / RATE, "end": b * HOP / RATE, "pitch": float(np.median(pitch[core]))})
    if not notes:
        raise snd.SheetError(f"{path}: no melody found. Hum closer to the microphone, one clear note after the other")
    p = np.array([n["pitch"] for n in notes])
    w = np.sqrt([n["end"] - n["at"] for n in notes])
    tuning = float(np.angle(np.sum(w * np.exp(2j * np.pi * p))) / (2 * np.pi))
    whole = np.round(p - tuning).astype(int)
    for i, n in enumerate(notes):
        n["note"] = int(whole[i])
        n["off"] = round(100 * float(p[i] - tuning - whole[i]))
        step = int(whole[i - 1] + round(p[i] - p[i - 1])) if i else int(whole[i])
        near = int(whole[i] + (1 if n["off"] > 0 else -1))
        n["or"] = step if step != whole[i] else near if abs(n["off"]) > 35 else None
    return {"notes": notes, "tuning": round(100 * tuning)}


def describe(heard: dict) -> str:
    lines = [f"heard {len(heard['notes'])} notes, the take is {heard['tuning']:+d} cents off concert pitch"]
    for i, n in enumerate(heard["notes"], 1):
        doubt = f"   not sure: could be {snd.note_name(n['or'])}" if n["or"] is not None else ""
        lines.append(f"  {i}  {snd.note_name(n['note']):4s} {n['at']:5.2f} s  for {n['end'] - n['at']:.2f} s  {n['off']:+4d} cents{doubt}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("audio", type=Path)
    try:
        print(describe(transcribe(ap.parse_args().audio)))
    except snd.SheetError as err:
        print(err)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
