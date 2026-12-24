"""Offline Sound handoff tests. Both tracks use bundled CC0 effects as fixtures."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
import add_sound
import p2m_sound as snd


class CodexSoundTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.out = self.base / "rendered"
        self.sheet = {
            "duration": 3000, "speed": 2, "marks": {"lock": 1200}, "landing": "lock",
            "codex": {"sfx": {"description": "metal click", "wav": "raw/click.wav"}},
        }

    def fixture(self, name):
        raw = self.base / "raw"
        raw.mkdir(exist_ok=True)
        shutil.copyfile(ROOT / "assets/sounds/sfx" / name, raw / name)

    def cli(self, *args, invalid=False):
        path = self.base / "sound.json"
        path.write_text(json.dumps(self.sheet), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / "render_sound.py"), str(path), "--out", str(self.out), *args],
            capture_output=True, text=True,
        )
        # A valid render can still flag artistic or timing warnings.
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn(result.returncode, (2,) if invalid else (0, 1), result.stdout + result.stderr)
        return result.stdout

    def track(self, name):
        samples, rate = snd.read_audio(self.out / f"logo_{name}.wav")
        self.assertEqual((rate, samples.shape[1]), (48000, 2))
        return samples

    def player(self):
        with patch("add_sound.shutil.which", return_value=None):
            return add_sound.sound_data(self.out)

    def test_requests_follow_playback_clock_before_wavs_exist(self):
        self.sheet["codex"]["motif"] = {"description": "soft signature", "wav": "raw/other.wav"}
        requests = json.loads(self.cli("--sound-requests"))
        self.assertEqual(set(requests), {"sfx", "motif"})
        for name, params in requests.items():
            self.assertEqual(params["seconds"], 1.5)
            self.assertIn(self.sheet["codex"][name]["description"], params["caption"]["description"])
        self.sheet["marks"]["lock"] = 1800
        moved = json.loads(self.cli("--sound-requests"))
        self.assertNotEqual(requests["sfx"]["caption"], moved["sfx"]["caption"])
        self.sheet["speed"] = 1
        slower = json.loads(self.cli("--sound-requests"))
        self.assertEqual(slower["sfx"]["seconds"], 3)
        self.assertNotEqual(moved["sfx"]["caption"], slower["sfx"]["caption"])
        self.assertFalse((self.out / "logo_sound.wav").exists())

    def test_single_track_and_rejection_of_silent_input(self):
        self.fixture("click.wav")  # 44.1 kHz mono
        self.sheet["codex"]["sfx"]["offset_ms"] = 40
        self.cli()
        sfx = self.track("sfx")
        self.assertFalse(sfx[:snd.samps(0.04)].any())
        self.assertTrue(sfx[snd.samps(0.04):snd.samps(0.07)].any())
        self.assertFalse(self.track("motif").any())
        np.testing.assert_array_equal(sfx, self.track("sound"))
        self.assertEqual(set(self.player()["stems"]), {"sfx"})
        # Reuse the empty placeholder as an explicitly requested, invalid take.
        self.sheet["codex"]["sfx"]["wav"] = "rendered/logo_motif.wav"
        self.out = self.base / "invalid"
        self.cli(invalid=True)
        self.assertFalse((self.out / "logo_sound.wav").exists())

    def test_align_click_to_measured_landing_at_double_speed(self):
        self.fixture("click.wav")
        motion = {"duration": 3000, "parts": {"lens": {"events": {"land": 1200}}}}
        (self.base / "map.json").write_text(json.dumps(motion), encoding="utf-8")
        self.sheet.update(motion="map.json", marks={"lock": "#lens.land"})
        self.sheet["codex"]["sfx"].update(align_attack="lock", offset_ms=5)
        self.cli()
        envelope = np.abs(self.track("sfx")).max(axis=1)
        attack = np.argmax(envelope >= 0.4 * envelope.max())
        self.assertAlmostEqual(attack / snd.SR, 0.605, delta=0.001)
        report = json.loads((self.out / "sound_report.json").read_text(encoding="utf-8"))
        self.assertTrue(next(c["ok"] for c in report["checks"] if c["what"] == "sfx attack"))

    def test_motif_only_preserves_audio_without_inferring_notes(self):
        self.fixture("click.wav")
        self.sheet["codex"] = {"motif": {"description": "short signature", "wav": "raw/click.wav"}}
        self.cli()
        self.assertEqual(set(self.player()["stems"]), {"motif"})
        self.assertTrue((self.out / "motif.wav").is_file())
        self.assertFalse((self.out / "motif.mid").exists())
        np.testing.assert_array_equal(self.track("sound"), self.track("motif"))

    def test_tool_duration_rounding_and_limits(self):
        self.sheet.update(duration=3150)
        args = json.loads(self.cli("--sound-requests"))["sfx"]
        self.assertEqual(args["seconds"], 1.6)
        self.assertNotIn("raw/", json.dumps(args))
        for values in [{"speed": 0}, {"speed": 1, "duration": 180001}]:
            self.sheet.update(values)
            self.cli("--sound-requests", invalid=True)

    def test_both_tracks_reach_player_and_export_with_tail(self):
        self.fixture("click.wav")
        self.fixture("air.wav")
        self.sheet["codex"]["sfx"]["level"] = -4
        self.sheet["codex"]["motif"] = {"description": "soft signature", "wav": "raw/air.wav"}
        self.cli()
        report = json.loads((self.out / "sound_report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["provider"], "codex-sound")
        self.assertEqual((report["duration_ms"], report["speed"]), (3000, 2))
        mix = self.track("sound")
        self.assertTrue(mix[snd.samps(1.5):].any())
        np.testing.assert_allclose(mix, self.track("sfx") + self.track("motif"), atol=3e-7)
        self.assertEqual(set(self.player()["stems"]), {"sfx", "motif"})
        self.assertFalse((self.out / "motif.mid").exists())

    def test_reject_mixed_or_empty_sheet(self):
        self.fixture("click.wav")
        self.sheet["sfx"] = [{"hit": "click", "at": "lock", "for": "lock"}]
        self.cli(invalid=True)
        del self.sheet["sfx"]
        self.sheet["codex"] = {}
        self.cli(invalid=True)

    def test_missing_wav_never_uses_local_library(self):
        self.cli(invalid=True)
        self.assertFalse(self.out.exists())
        self.sheet["codex"]["sfx"]["wav"] = "audio.dat"
        self.cli("--sound-requests", invalid=True)

    def test_original_sfx_sheet(self):
        del self.sheet["codex"]
        self.sheet["sfx"] = [{"hit": "click", "at": "lock", "for": "lock"}]
        self.cli()
        self.assertTrue(self.track("sfx")[snd.samps(0.59):snd.samps(0.63)].any())
        self.assertEqual(set(self.player()["stems"]), {"sfx"})


if __name__ == "__main__":
    unittest.main()
