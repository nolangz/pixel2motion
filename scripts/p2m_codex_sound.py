"""Prepare Sound tool arguments in Codex and mix the returned recordings.

Codex owns tool calls and receipts. This module only sees a sound sheet and
local WAVs. A track runs on the playback clock, including any leading silence.
"""
from __future__ import annotations

import math
import struct
from pathlib import Path

import numpy as np

import p2m_sound as snd


BRIEFS = {
    "sfx": "Isolated logo sound effects. No music, speech or vocals.",
    "motif": "An original, short instrumental sonic logo. No sound effects, speech or vocals.",
}


def attack_sample(x: np.ndarray) -> int:
    """First strong transient in either channel of an isolated recording."""
    envelope = np.abs(x).max(axis=1)
    return int(np.argmax(envelope >= 0.4 * envelope.max()))


def _wav(path: Path) -> tuple[np.ndarray, int]:
    with path.open("rb") as f:
        header = f.read(12)
    if header[:4] != b"RIFF" or header[8:] != b"WAVE":
        raise snd.SheetError(f"{path}: expected the WAV from Sound")
    try:
        x, rate = snd.read_audio(path)
    except (struct.error, ZeroDivisionError, ValueError, TypeError) as err:
        raise snd.SheetError(f"{path}: invalid WAV data") from err
    if x.shape[1] not in (1, 2) or not 8000 <= rate <= 384000 or not np.isfinite(x).all():
        raise snd.SheetError(f"{path}: expected finite mono or stereo WAV audio")
    if x.shape[1] == 1:
        x = snd.stereo(x[:, 0])
    return snd.repitch(x, rate / snd.SR), rate


class SoundPlan:
    def __init__(self, data: dict, base: Path):
        snd._check_keys("Codex sheet", data, {"title", "duration", "speed", "motion", "marks", "landing", "loudness", "codex"})
        if not isinstance(data.get("marks", {}), dict):
            raise snd.SheetError("marks must map names to times or measured events")
        self.sheet = s = snd.Sheet({k: v for k, v in data.items() if k != "codex"}, base)
        if not (0 < s.speed < math.inf and 0 < s.duration / s.speed <= 180000):
            raise snd.SheetError("Sound needs a positive speed and up to 180 seconds of playback")
        self.end = s.duration / 1000 / s.speed
        for name, ms in s.marks.items():
            self._target(ms, f"mark {name}")
        if not -70 <= float(data.get("loudness", -18)) <= 0:
            raise snd.SheetError("expected loudness between -70 and 0 LUFS")
        if "landing" in data:
            self._target(data["landing"], "landing")
        self.tracks = data.get("codex")
        if not isinstance(self.tracks, dict) or not self.tracks:
            raise snd.SheetError('provide "codex" with the requested "sfx" and/or "motif" track')
        snd._check_keys("codex", self.tracks, BRIEFS)
        for name, track in self.tracks.items():
            if not isinstance(track, dict) or not all(isinstance(track.get(k), str) and track[k].strip() for k in ("description", "wav")):
                raise snd.SheetError(f"codex.{name} needs a description and a WAV path")
            snd._check_keys(f"codex.{name}", track, {"description", "wav", "level", "offset_ms", "align_attack"})
            if Path(track["wav"]).suffix.lower() != ".wav":
                raise snd.SheetError(f"codex.{name}.wav must point to a WAV file")
            offset = float(track.get("offset_ms", 0)) / 1000
            if not -120 <= float(track.get("level", 0)) <= 24 or not abs(offset) < self.end:
                raise snd.SheetError(f"codex.{name} needs level in -120..24 dB and an offset shorter than playback")
            if "align_attack" in track:
                target = self._target(track["align_attack"], "align_attack")
                if not 0 <= target + offset <= self.end:
                    raise snd.SheetError("the aligned attack plus offset falls outside playback")
        if len({(base / t["wav"]).resolve() for t in self.tracks.values()}) != len(self.tracks):
            raise snd.SheetError("save each Sound track to a separate WAV file")

    def _target(self, value, field: str) -> float:
        seconds = self.sheet.sec(value, field)
        if not 0 <= seconds <= self.end:
            raise snd.SheetError(f"{field} must be within the animation")
        return seconds

    def requests(self) -> dict:
        """One generate_audio argument object per stem. No file paths or private receipts."""
        s = self.sheet
        seconds = max(0.1, math.floor(self.end * 10 + 0.5) / 10)
        marks = sorted(s.marks.items(), key=lambda item: item[1])
        cues = [f"{name} at {s.sec(ms):.3f}s" for name, ms in marks]
        if "landing" in s.data:
            cues.append(f"main landing at {s.sec(s.data['landing'], 'landing'):.3f}s")
        timing = " Picture timing: " + ", ".join(cues) + "." if cues else ""
        return {
            name: {"seconds": seconds, "caption": {"description": f"{BRIEFS[name]} {track['description']}{timing} Let the sound decay by the end."}}
            for name, track in self.tracks.items()
        }

    def render(self, out: Path) -> snd.Mix:
        """Keep the generated stereo image and tail. Supply silent buses for the existing player."""
        stems, recordings = {}, {}
        for name, track in self.tracks.items():
            path = self.sheet.base / track["wav"]
            if path.resolve().parent == out.resolve():
                raise snd.SheetError("keep original Sound WAVs outside the mix output folder")
            x, rate = _wav(path)
            offset = float(track.get("offset_ms", 0))
            shift = round(offset * snd.SR / 1000)
            level = float(track.get("level", 0))
            info = {"source_hz": rate, "level_db": level}
            if "align_attack" in track and len(x):
                # A single transient can arrive far from its prompt time. Keep
                # softer pre-roll where possible and move the whole recording.
                attack = attack_sample(x)
                target = self._target(track["align_attack"], "align_attack")
                shift += snd.samps(target) - attack
                info.update(source_attack_ms=round(attack * 1000 / snd.SR, 2), target_ms=target * 1000 + offset)
            if shift < 0:
                x = snd.fades(x[-shift:], fin=0.002)
            elif shift > 0:
                x = np.pad(x, ((shift, 0), (0, 0)))
            if not len(x) or np.abs(x).max() < 1e-6:
                raise snd.SheetError(f"{path}: empty or silent after offset")
            stems[name] = x * snd.gain(level)
            recordings[name] = {**info, "offset_ms": round(shift * 1000 / snd.SR, 2), "end_ms": round(len(x) * 1000 / snd.SR, 3)}

        n = max(snd.samps(self.end), *(len(x) for x in stems.values()))
        buses = {k: snd.fit(stems[k], n) if k in stems else np.zeros((n, 2)) for k in BRIEFS}
        buses, stats = snd.master(buses, float(self.sheet.data.get("loudness", -18)))
        for name in recordings:
            if np.abs(buses[name]).max() <= 1e-4:
                raise snd.SheetError(f"codex.{name} is too quiet for playback, check the track level")
        return snd.Mix(**buses, full=buses["sfx"] + buses["motif"], recordings=recordings,
                       cues=[], sheet=self.sheet, stats=stats, seconds=n / snd.SR, end=self.end)
