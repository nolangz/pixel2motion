# Sound Design: SFX and Motif

For hosts other than Codex. In Codex, follow [the Sound workflow](codex-sound.md) instead. Run `python3 scripts/render_sound.py --list` for the sounds and voices.

## Two layers

- **Motif**: two to five notes that can be hummed after one hearing. It carries the brand and also works without the picture (`motif.wav`, `motif.mid`).
- **SFX**: what the parts do on screen. Every entry says what it is `"for"`. An effect that answers nothing on screen goes out.

The local workflow starts from recordings (`assets/sounds`, all CC0). Whooshes are performed from recorded air, water or pencil; pads are smeared out of played notes. A final low-pass (`soften`, 13.5 kHz) keeps the top end natural.

## Choose a form for this logo

Find the form in the motion itself. Do not carry one over from the last logo, and do not default to swell, pause, hit.

| Form | The sound | Fits | Example |
|---|---|---|---|
| Question and answer | small falling sounds ask, the motif answers after the landing | calm marks where nothing collides | `horizon.json` |
| The tune is the drawing | one note at each turn of the pen; the last one waits until the shape closes | draw-on marks, loops | `continuum.json` |
| Machine, then tune | ticks and detents count in, the lock is the pickup, then only notes | mechanisms, lenses, grids | `focus.json` |
| Call and echo | two notes early, the same two higher and quicker at the end | long or playful choreography | `cuerecord.json` |
| Crouch and jump | the notes sit on the bounces, everything stops just before the last one | under a second, springy marks | `n.json` |
| Bloom | one chord opens at the landing, SFX stay under it | symmetrical reveals | |
| Motif first | the tune is over before the wordmark, which gets only tiny ticks | strong mark, quiet name | |
| Silence is the landing | texture builds and is cut; the final frame has one small sound or none | minimal, confident brands | |

The examples are in `references/sound-examples/`. They are for reading: four of them point at a `motion_map.json` that belongs to their own page.

## The sheet

```json
{
  "title": "Horizon", "duration": 1900, "speed": 1.0,
  "motion": "outputs/motion_map.json",
  "form": "one sentence on the idea",
  "key": "D major", "room": "hall",
  "marks": {"sun": "#sun.over", "dot": "#i-dot.land", "ripple": 780},
  "landing": "sun",
  "motif": {
    "voice": "felt",
    "notes": [{"note": "D4", "at": "sun"}, {"note": "A4", "at": 1509}, {"note": "F#5", "at": "dot", "level": -1}],
    "chord": {"at": "sun", "voice": "strings", "notes": ["D3", "A3", "E4"], "hold": 1500, "level": -11}
  },
  "sfx": [
    {"for": "three reflections", "run": "drop", "at": "ripple", "every": 150, "count": 3, "notes": ["F#5", "D5", "A4"], "level": -5}
  ]
}
```

- **Times** are milliseconds on the choreography clock, the same clock as `?t=<ms>`, or a mark with an offset (`"sun+40"`). A mark can name a measured event: `#part.` plus `appear`, `start`, `fastest`, `land`, `over` or `settle`.
- **`speed`** is the playback speed people will watch. Sounds are rendered for it, not stretched to it.
- **Levels** are heard levels in dB; 0 is a full motif note.
- **`room`**: `close`, `room`, `hall`, `vast`. The tail may ring past the last frame, and should.
- Paths are relative to the sheet. A sound can also be your own file: `"hit": "mine/stamp.wav"`.
- A misspelled field or sound stops the render with a suggestion.

Each SFX entry has one action. All take `for`, `level`, `pan` (-1 to 1, `[from, to]`, or `"#part"`), `room`, `hp`, `lp`.

| Action | For | Main fields |
|---|---|---|
| `hit` | one event; layers as `["pop", ["click", -6]]` | `at`, `note`, `semis`, `length`, `reverse` |
| `run` | staggered parts | `at`+`every`+`count`, or `times`, or `from`+`to`+`count`+`pace`, or `along: "#ring.rotation"`+`step`; `notes`, `semis`, `levels` |
| `whoosh` | travel and strokes | `from`, `peak`, `to`, `band` (Hz), `open`, or `follow: "#part"`: level from speed, pan from x, brightness from height |
| `rise` | a swell that stops just before `to` | `from`, `to`, `notes`, `semis` |
| `tone` | a sustained note that moves with a part | `from`, `to`, `notes`, `semis`, `bright`, `shape`, `follow` |
| `bed` | a barely audible place | `from`, `to` |

## Motif

`compose_motif.py` proposes ideas for the mood found in `motion-personality.md` and puts the notes on the beats you name. `--html` makes a page where each idea plays with the real animation. A person chooses; the script cannot tell which one is the brand.

| Mood | Voices | One beat |
|---|---|---|
| playful | marimba, pizz, marimba+glock, piano | 150 ms |
| friendly | marimba, piano, harp | 180 ms |
| energetic | piano+glock, marimba, vibes, pizz, with timpani under the landing | 135 ms |
| trustworthy | vibes, piano, harp | 200 ms |
| elegant | harp, piano, felt, harp+glass | 260 ms |
| calm | felt, harp, glass | 300 ms |

- Somebody has a tune: `--notes "D4 A4 F#5"`, or `--hum recording.m4a`. The hum report marks notes it is not sure about; ask about those instead of guessing.
- Notes closer than about 90 ms are heard as a strum. Fast letter cascades are SFX, not melody.
- The script warns when a tune equals the NBC, Intel or Telekom sound mark. That is not a trademark search; a brand that will register its motif needs one.

## Balance

- One protagonist at a time. Low frequencies belong to the landing.
- The loudest SFX sits about 4 to 8 dB under the motif. Sustained SFX duck under it by themselves (`duck`, 4 dB).
- Place sounds on the event or a few ms later, never earlier.
- It has to work on a phone: a landing that only exists below 200 Hz does not exist there.

## Checks

`render_sound.py` measures the written files: sync of every attack, motif pitch, motif against SFX, balance, loudness and true peak, loudest moment against the landing, phone speaker, mono, ending, number of events. Fix each WARN or say why it stays. `--html` draws `sound_strip.png`, picture and both stems on one time axis: look at it.

None of this says whether it sounds good. Say so, and ask the user to listen.

## Pages driven by their own script

CSS animations need nothing. A page animated with `requestAnimationFrame` has to start each run like this so that the sound can set the start time; without sound it runs as before:

```js
(window.__p2mConduct || (begin => begin(performance.now())))(startAt => { /* t = 0 at startAt */ }, playbackRate);
```
