/* Pixel2Motion sound player: keeps recorded stems in step with a logo animation. No dependencies.
 *
 * The picture waits for the sound, never the other way round. When a run begins, its CSS animations are
 * held on frame 0, the stems are scheduled for the first instant the loudspeaker can deliver (Bluetooth
 * included), and the animations get that same instant as their start time.
 *
 * Nothing is heard before someone presses a sound option. A page that is animated by its own script
 * instead of CSS starts every run like this, and stays silent and unchanged when no sound is on:
 *     (window.__p2mConduct || (begin => begin(performance.now())))(startAt => { ... }, playbackRate);
 */
window.P2MSound = (() => {
  "use strict";
  let context = null;
  let sounding = null; // one logo at a time
  let count = 0;

  // ------------------------------------------------------------------------------------------- audio
  const toBytes = src => Uint8Array.from(atob(src.slice(src.indexOf(",") + 1)), c => c.charCodeAt(0)).buffer;

  /** Centre of the energy in seconds. MP3 decoders add a delay, each its own; it shows as a shift of this value. */
  function centreOf(buffer) {
    let sum = 0, moment = 0;
    for (let c = 0; c < buffer.numberOfChannels; c++) {
      const x = buffer.getChannelData(c);
      for (let i = 0; i < x.length; i++) {
        const p = x[i] * x[i];
        sum += p;
        moment += p * i;
      }
    }
    return sum ? moment / sum / buffer.sampleRate : 0;
  }

  async function decode(data) {
    const stems = {};
    await Promise.all(Object.entries(data.stems).map(async ([name, stem]) => {
      const buffer = await context.decodeAudioData(toBytes(stem.src));
      stems[name] = { buffer, shift: centreOf(buffer) - stem.centre };
    }));
    return { speed: data.speed || 1, stems };
  }

  /** The context time that is heard at performance time `at`. */
  function heardAt(at) {
    const now = performance.now();
    const stamp = context.getOutputTimestamp ? context.getOutputTimestamp() : {};
    const usable = stamp.performanceTime > 0 && Math.abs(now - stamp.performanceTime) < 1000;
    return usable
      ? stamp.contextTime + (at - stamp.performanceTime) / 1000
      : context.currentTime - (context.outputLatency || context.baseLatency || 0) + (at - now) / 1000;
  }

  /** The first performance time for which sound can still be scheduled. */
  function soonest() {
    const now = performance.now();
    return now + Math.max(10, (context.currentTime + 0.03 - heardAt(now)) * 1000);
  }

  // ------------------------------------------------------------------------------------------ player
  function createPlayer({ frame, data, setSpeed }) {
    const page = () => (typeof frame === "function" ? frame() : frame);
    let clip = null, wanted = null, sources = [], run = null, ticking = 0, turn = 0;

    function quiet() {
      for (const { node, level } of sources) {
        level.gain.setTargetAtTime(0, context.currentTime, 0.02);
        node.stop(context.currentTime + 0.15);
      }
      sources = [];
    }

    /** Hear the recording from animation time `ms` on, starting at performance time `at`. */
    function sound(at, ms, rate) {
      quiet();
      const factor = rate / clip.speed;
      const when = heardAt(at);
      const late = Math.max(0, context.currentTime + 0.005 - when);
      for (const name of wanted) {
        const { buffer, shift } = clip.stems[name];
        const node = new AudioBufferSourceNode(context, { buffer, playbackRate: factor });
        const level = new GainNode(context);
        node.connect(level).connect(context.destination);
        node.start(when + late, Math.max(0, ms / 1000 / clip.speed + shift + late * factor));
        sources.push({ node, level });
      }
    }

    const animations = () => {
      const root = page().document.getElementById("logo-root");
      return root ? root.getAnimations({ subtree: true }).filter(a => !("transitionProperty" in a)) : [];
    };
    const endOf = a => a.effect.getComputedTiming().endTime;
    const longest = list => list.filter(a => Number.isFinite(endOf(a))).sort((a, b) => endOf(b) - endOf(a))[0] || list[0];
    const local = at => at + performance.timeOrigin - page().performance.timeOrigin;

    function begin(list) {
      quiet();
      list.forEach(a => { a.pause(); a.currentTime = 0; });
      run = { list, lead: longest(list), known: new WeakSet(list), wait: 3, at: 0, time: 0, rate: 0, resync: 0 };
    }

    function follow(frameTime) {
      if (run.wait) { // a few frames for the page to set its own speed
        if (--run.wait) return;
        if (!page().setPlaybackRate) run.list.forEach(a => { a.playbackRate = clip.speed; });
        run.rate = run.lead.playbackRate;
        run.at = soonest();
        sound(run.at, 0, run.rate);
      } else if (run.at) {
        if (performance.now() < run.at - 4) return;
        run.list.forEach(a => { a.startTime = local(run.at); });
        run.at = 0;
      } else {
        const { playState, playbackRate, currentTime } = run.lead;
        if (playState === "paused") {
          if (sources.length) quiet();
          run.resync = frameTime;
        } else if (playbackRate !== run.rate) { // slowed down or sped up: like a tape, then back in step
          run.rate = playbackRate;
          sources.forEach(s => { s.node.playbackRate.value = playbackRate / clip.speed; });
          run.resync = frameTime + 120;
        } else if (run.resync && frameTime >= run.resync && playState === "running") {
          const at = soonest();
          sound(at, currentTime + (at - frameTime) * playbackRate, playbackRate);
          run.resync = 0;
        }
        run.time = currentTime;
      }
    }

    function tick(frameTime) {
      ticking = wanted ? requestAnimationFrame(tick) : 0;
      if (!wanted) return;
      const list = animations();
      if (!list.length) return;
      const same = run && list.some(a => run.known.has(a)) && !(list.includes(run.lead) && !run.at && !run.wait && run.lead.currentTime < run.time - 30);
      if (same) follow(frameTime);
      else begin(list);
    }

    function replay() {
      const doc = page().document;
      const button = doc.querySelector("#btnReplay, #p2m-replay, #heroReplay, [data-p2m-replay]");
      if (button) return button.click();
      const root = doc.getElementById("logo-root"); // fresh nodes restart every CSS animation
      if (root) root.replaceChildren(...Array.from(root.childNodes, n => n.cloneNode(true)));
    }

    const api = {
      /** Replay with these stems; an empty list is "off". */
      async play(tracks) {
        const mine = ++turn;
        if (context) quiet();
        wanted = run = null;
        if (!tracks.length) {
          page().__p2mConduct = null;
          if (sounding === api) sounding = null;
          return;
        }
        if (sounding && sounding !== api) sounding.off();
        sounding = api;
        context = context || new AudioContext({ latencyHint: "interactive" });
        if (context.state !== "running") await context.resume();
        clip = clip || await decode(typeof data === "function" ? await data() : data);
        for (let i = 0; i < 30 && context.currentTime < 0.2; i++) await new Promise(requestAnimationFrame); // a new context does not know its delay yet
        if (mine !== turn) return;
        wanted = tracks;
        const target = page();
        target.__p2mConduct = (start, rate = 1) => {
          const at = soonest();
          sound(at, 0, rate);
          start(local(at));
        };
        if (setSpeed) setSpeed(clip.speed);
        else if (target.setPlaybackRate) target.setPlaybackRate(clip.speed, false);
        if (target.matchMedia("(prefers-reduced-motion: reduce)").matches) sound(soonest(), 0, clip.speed);
        else replay();
        if (!ticking) ticking = requestAnimationFrame(tick);
      },
      off() { api.play([]); if (api.onoff) api.onoff(); },
    };
    return api;
  }

  // ----------------------------------------------------------------------------------------- control
  /** Adds the control. options: [{label, tracks: ["sfx", "motif"], note}], the first one is "Off". */
  function mount({ host, frame = window, data, options, setSpeed, title = "Sound" }) {
    const player = createPlayer({ frame, data, setSpeed });
    const box = document.createElement("div");
    box.className = "p2m-sound";
    box.setAttribute("role", "radiogroup");
    box.setAttribute("aria-label", title);
    const name = `p2m-sound-${++count}`;
    box.append(Object.assign(document.createElement("span"), { className: "p2m-sound-title", textContent: title }));
    const inputs = options.map((option, i) => {
      const label = document.createElement("label");
      const input = Object.assign(document.createElement("input"), { type: "radio", name, checked: i === 0 });
      label.append(input, Object.assign(document.createElement("span"), { textContent: option.label }));
      box.append(label);
      input.addEventListener("click", () => {
        if (note) note.textContent = option.note || "";
        player.play(option.tracks);
      });
      return input;
    });
    const note = options.some(o => o.note) ? Object.assign(document.createElement("p"), { className: "p2m-sound-note" }) : null;
    player.onoff = () => { inputs[0].checked = true; };
    host.append(box);
    if (note) {
      note.setAttribute("aria-live", "polite");
      note.textContent = options[0].note || "";
      host.append(note);
    }
    return player;
  }

  return { mount };
})();
