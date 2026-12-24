# Scoring a logo in Codex

Use the installed **Sound** skill (`audiogen:generate-audio`) for generation, saving, recovery and listening. Codex makes the plugin calls. The Python tools measure the picture, prepare the requests and mix the saved recordings locally. The host determines the route. A folder name, environment variable or installed CLI cannot tell which agent is running the skill.

## Plan the requested layers

Run `python3 scripts/measure_motion.py logo_motion.html --out outputs/motion_map.json`. Use that page's duration, intended playback speed and a few significant events in `sound.json`. Give each event a descriptive name. Keep private information out of descriptions and mark names, which are sent to Sound.

```json
{
  "title": "Aperture",
  "motion": "outputs/motion_map.json",
  "duration": 1700,
  "speed": 1,
  "marks": {"blades turn": "#aperture.fastest", "lock": "#aperture.land", "letters appear": "#letter-f.appear"},
  "landing": "lock",
  "codex": {
    "sfx": {
      "description": "Close, dry camera aperture. A soft metal turn ends in one precise click at lock, then silence.",
      "wav": "work/sound/sfx.wav",
      "align_attack": "lock"
    },
    "motif": {
      "description": "Warm, poised felt piano signature, very short and easy to hum. Resolve at lock and fade behind the letters.",
      "wav": "work/sound/motif.wav"
    }
  }
}
```

- Substitute real part IDs and events from the map. Marks also accept numeric choreography milliseconds. Only include a `landing` if it should be the loudest moment.
- For effects alone omit `motif`. For a sonic logo alone omit `sfx`. Keep separate calls for both so the listener can switch layers. Preserve any supplied audio the user wants to keep.
- Keep source WAVs in a private working directory separate from the mix. Paths are relative to the sheet. Use a fresh directory for a new take. Never put credentials, receipt IDs, temporary links or continuation data in the sheet.

## Generate in Codex

1. Discover Sound's `generate_audio` and `get_audio_result` tools. If unavailable, tell the user to add the Sound plugin in Codex. Continue the visual work with audio omitted.
2. Run `python3 scripts/render_sound.py sound.json --sound-requests`. This prints a JSON object keyed by track. Each value contains `caption.description` and `seconds`. Cue times use playback seconds, and duration rounds to the nearest tenth up to 180 seconds.
3. **Call the plugin** once per requested new track. Pass the value for that track directly. For example, with the parsed JSON in `requests`, the Codex tool call for the effects stem is

   ```js
   const result = await tools.mcp__codex_apps__sound_generate_audio(requests.sfx)
   ```

   Use the discovered tool name if it differs. For the instrumental stem use `requests.motif`. Keep the result private. Follow Sound's instructions for pending, unknown, blocked or failed tasks. Never resubmit to check status or switch to local synthesis.
4. Follow Sound's file-saving guide for the WAV and matching private `.dat`. Verify sizes and listen to each completed take. Point the sheet at the saved WAV, keeping the original pair intact. Never publish the continuation file. If a take is missing, follow Sound's recovery instructions. Reuse saved recordings for all mix revisions.

On macOS, if Sound's local Python downloader has an empty certificate store, set `SSL_CERT_FILE` for that subprocess to an installed trusted CA bundle before saving. Keep TLS verification enabled.

For a page driven by its own JavaScript timeline, use the [playback start hook](sound-design.md#pages-driven-by-their-own-script) so the player can schedule picture and audio together. CSS animations are handled automatically.

## Check and deliver

```bash
python3 scripts/render_sound.py sound.json --out outputs/sound --html logo_motion.html
python3 scripts/add_sound.py logo_motion.html outputs/sound
python3 scripts/export_video.py logo_motion.html --sound outputs/sound --out outputs/logo_motion.mp4
```

Inspect `sound_strip.png`, read `sound_report.json` and listen to the mix before embedding. A render exit code of 1 means review the warnings, 2 indicates an input error. Recheck the exported video, replay, speed changes, silence before interaction, and frame parity at `?t=` and `?static=1`.

- Timing in the prompt is approximate. For **one distinct hit**, `align_attack` moves the first sample reaching 40% of the stem peak to the chosen mark. Check the reported attack against the picture. Leave it out for swells, multiple hits or a musical phrase.
- Adjust `level` in dB or `offset_ms` in playback milliseconds, then remix the same WAVs. Positive offsets delay, negative offsets trim the start. An offset applies after alignment. Listen for clipped attacks and tails.
- The report measures levels and any explicitly aligned attack. It cannot establish the pitch or exact timing of every generated sound. No MIDI is inferred. Missing layers use silent placeholders for the player and should be left out of the handoff.
