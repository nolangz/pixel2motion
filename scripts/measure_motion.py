#!/usr/bin/env python3
"""Measure what the picture really does, so the sound can be placed on it.

Seeks the finished page through its whole choreography and records, for every part with an id
inside #logo-root: when it appears, starts, is fastest, lands, overshoots and settles, plus its
path (x, y), size, rotation, opacity, draw-on progress and speed over time.

    python3 scripts/measure_motion.py logo_motion.html --out outputs/motion_map.json

The printed table is for writing the sound sheet's "marks"; the JSON is what "follow", "along"
and "pan": "#part" read. All times are ms on the ?t= clock.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

import numpy as np

from p2m_page import open_page

_SETUP = """() => {
  const svg = document.querySelector('#logo-root svg') || document.querySelector('#logo-root');
  const skip = 'defs, defs *, clipPath, clipPath *, mask, mask *, linearGradient, radialGradient, filter, symbol, symbol *';
  window.__p2mParts = [...svg.querySelectorAll('[id]')].filter(el => !el.matches(skip) && el.getBBox);
  window.__p2mStrokes = [...svg.querySelectorAll('mask [id], clipPath [id]')].filter(el => getComputedStyle(el).strokeDasharray !== 'none');
  const frames = el => el.getAnimations().flatMap(a => {
    const e = a.effect, t = e.getComputedTiming();
    if (!isFinite(t.activeDuration)) return [];
    return e.getKeyframes().map(k => ({t: t.delay + k.computedOffset * t.duration,
      props: Object.keys(k).filter(p => !['offset', 'computedOffset', 'easing', 'composite'].includes(p))}));
  });
  return [...window.__p2mParts, ...window.__p2mStrokes].map(el => ({id: el.id, frames: el.getAnimations ? frames(el) : []}));
}"""

_READ = """() => {
  const box = document.getElementById('logo-root').getBoundingClientRect();
  const read = el => {
    let o = 1;
    for (let n = el; n && n.id !== 'logo-root'; n = n.parentElement) {
      const s = getComputedStyle(n); o *= s.visibility === 'hidden' || s.display === 'none' ? 0 : +s.opacity;
    }
    const s = getComputedStyle(el), m = el.getScreenCTM(), b = el.getBBox(), pts = [];
    for (const [x, y] of [[b.x, b.y], [b.x + b.width, b.y], [b.x + b.width, b.y + b.height], [b.x, b.y + b.height]])
      pts.push((m.a * x + m.c * y + m.e - box.left) / box.width, (m.b * x + m.d * y + m.f - box.top) / box.height);
    const clip = (s.clipPath.match(/-?[\\d.]+/g) || []).map(Number).reduce((a, v) => a + v, 0);
    const along = parseFloat(s.offsetDistance) || 0;
    let tip = [null, null];                                  // where the pen is, on a stroke being drawn
    if (s.strokeDasharray !== 'none' && el.getTotalLength) {
      const total = el.getTotalLength(), unit = +el.getAttribute('pathLength') || total;
      const q = el.getPointAtLength(total * Math.min(1, Math.max(0, 1 - Math.abs(parseFloat(s.strokeDashoffset) || 0) / unit)));
      tip = [(m.a * q.x + m.c * q.y + m.e - box.left) / box.width, (m.b * q.x + m.d * q.y + m.f - box.top) / box.height];
    }
    return [...pts, o, Math.atan2(m.b, m.a) * 180 / Math.PI, Math.sqrt(Math.abs(m.a * m.d - m.b * m.c)),
            s.strokeDasharray === 'none' ? 0 : parseFloat(s.strokeDashoffset) || 0, clip, along, ...tip];
  };
  return [...window.__p2mParts, ...window.__p2mStrokes].map(read);
}"""


def describe(raw: np.ndarray, t: np.ndarray, aspect: float) -> tuple[dict, dict]:
    """raw: samples x [4 corners, opacity, angle, scale, dash, clip, offset, pen x, pen y] -> curves, events."""
    px, py = raw[:, 0:8:2], raw[:, 1:8:2] / aspect          # both in units of the stage width
    opacity, angle, scale = raw[:, 8], np.unwrap(raw[:, 9], period=360), raw[:, 10]
    dt = t[1] - t[0]
    reveal = np.zeros(len(t))                               # draw-on, wipe or travel along a path: 0..1
    for k in (11, 12, 13):
        v = raw[:, k]
        if np.ptp(v) > 1e-3:
            reveal = np.abs(v - v[0]) / np.ptp(v)
            break
    shape = np.concatenate([px, py], axis=1)
    path = np.sqrt(np.mean(np.gradient(shape, dt, axis=0) ** 2, axis=1) * 2)
    size = max(float(np.hypot(np.ptp(px[-1]), np.ptp(py[-1]))), 1e-4)
    speed = path + 0.6 * size * np.abs(np.gradient(reveal, dt))
    seen = opacity * np.clip(np.hypot(np.ptp(px, axis=1), np.ptp(py, axis=1)) / size / 0.05, 0, 1)
    if np.ptp(reveal) > 0 and raw[0, 13] == raw[-1, 13]:
        seen = seen * (reveal > 0.005)
    curves = {
        "x": px.mean(axis=1), "y": py.mean(axis=1) * aspect, "scale": scale / max(abs(scale[-1]), 1e-6), "rotation": angle - angle[-1],
        "opacity": opacity, "reveal": reveal, "speed": speed / max(speed.max(), 1e-9),
    }
    if np.isfinite(raw[:, 14:16]).all() and np.ptp(reveal) > 0.5:
        curves["x"], curves["y"] = raw[:, 14], raw[:, 15]
    ev: dict[str, float | None] = {}
    shown = np.nonzero(seen > 0.1)[0]
    if len(shown) and shown[0] > 0:
        ev["appear"] = float(t[shown[0]])
    travel = float(np.ptp(shape, axis=0).max())
    moving = speed > 0.04 * speed.max() if speed.max() * (t[-1] - t[0]) > 0.02 * size else np.zeros(len(t), bool)
    if moving.any():
        ev["start"], ev["fastest"] = float(t[np.argmax(moving)]), float(t[np.argmax(speed)])
        away = np.sqrt(np.mean((shape - shape[-1]) ** 2, axis=1) * 2) / max(travel, 1e-9) if travel > 0.01 * size else 1 - reveal
        outside = np.nonzero(away > 0.015)[0]
        ev["settle"] = float(t[min(len(t) - 1, outside[-1] + 1)]) if len(outside) else ev["start"]
        after = np.arange(len(t)) >= np.argmax(speed)
        k = int(np.argmax(np.abs(shape - shape[-1]).max(axis=0)))           # the corner coordinate that travels most
        side = np.sign(shape[:, k] - shape[-1, k]) * (away > 0.015)
        first = side[np.argmax(speed)] or side[np.nonzero(side)[0][0]] if side.any() else 0
        crossed = np.nonzero(after & (side == -first))[0] if first else []
        if len(crossed):                                    # it flies past its place: that is where it hits
            back = np.nonzero((np.arange(len(t)) >= crossed[0]) & (side != -first))[0]
            stretch = slice(crossed[0], back[0] if len(back) else len(t))
            ev["over"] = float(t[stretch][np.argmax(np.abs(shape[stretch, k] - shape[-1, k]))])
            ev["land"] = float(t[crossed[0]])
        else:
            near = np.nonzero(after & (away < 0.04))[0]
            ev["land"] = float(t[near[0]]) if len(near) else ev["settle"]
    return {k: [round(float(v), 4) for v in row] for k, row in curves.items()}, ev


def how(curves: dict, ev: dict) -> str:
    """A few words for what the part does."""
    said = []
    x, y, s = (np.asarray(curves[k]) for k in ("x", "y", "scale"))
    if np.ptp(curves["reveal"]) > 0.5:
        said.append("draws / wipes / travels")
    dx, dy = x[-1] - x[0], y[-1] - y[0]
    if max(abs(dx), abs(dy)) > 0.02:
        said.append("moves " + ("right" if dx > 0 else "left") if abs(dx) > abs(dy) else "moves " + ("down" if dy > 0 else "up"))
    if abs(s[0] - 1) > 0.05:
        said.append("grows" if s[0] < 1 else "shrinks")
    if np.ptp(curves["rotation"]) > 2:
        said.append(f"turns {np.ptp(curves['rotation']):.0f} deg")
    if min(curves["opacity"]) < 0.1 and "appear" in ev:
        said.append("fades in")
    if "over" in ev:
        said.append("overshoots")
    return ", ".join(said) or ("still" if "start" not in ev else "moves")


def cascades(parts: dict) -> list[str]:
    """Same-named parts that start (or show up) one after another, e.g. letters."""
    groups: dict[str, list[str]] = {}
    for name in parts:
        m = re.match(r"(.+[-_])[^-_]+$|(.+?)[0-9]+$", name)
        if m:
            groups.setdefault(m.group(1) or m.group(2), []).append(name)
    out = []
    for name, members in groups.items():
        for key in ("start", "appear"):
            rows = sorted((parts[m]["events"][key], m) for m in members if key in parts[m]["events"])
            gaps = np.diff([r[0] for r in rows])
            if len(rows) >= 3 and gaps.min() > 0:
                break
        else:
            continue
        if len(rows) >= 3:
            step = f"every {np.mean(gaps):.0f} ms" if np.ptp(gaps) <= max(12, 0.25 * np.mean(gaps)) else "gaps " + "/".join(f"{g:.0f}" for g in gaps) + " ms"
            out.append(f"{name}*: {len(rows)} parts, {step}, from {rows[0][0]:.0f}  ({', '.join(r[1] for r in rows)})")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("html", type=Path)
    ap.add_argument("--out", type=Path, default=Path("outputs/motion_map.json"))
    ap.add_argument("--duration", type=float, help="ms; default: data-p2m-duration of the page")
    ap.add_argument("--step", type=float, default=5, help="sampling step in ms (default 5; pages driven by their own script use 25)")
    ap.add_argument("--viewport", default="1000x700")
    args = ap.parse_args()
    w, _, h = args.viewport.partition("x")
    with open_page(args.html, (int(w), int(h))) as p:
        p.seek(0)
        total = args.duration or p.duration()
        if not total:
            ap.error("the page has no data-p2m-duration; pass --duration")
        step = args.step if p.seekable else max(args.step, 25)
        t = np.arange(0, total + step / 2, step)
        info = p.page.evaluate(_SETUP)
        rows = []
        for ms in t:
            p.seek(float(ms))
            if not p.seekable:
                info = p.page.evaluate(_SETUP)
            rows.append(p.page.evaluate(_READ))
        box = p.page.evaluate("(() => { const b = document.getElementById('logo-root').getBoundingClientRect(); return b.width / b.height; })()")
    if not info:
        raise SystemExit("No part with an id was found inside #logo-root: give the parts ids first (SKILL.md, Motion-Ready Structure).")
    raw = np.asarray(rows, float)
    parts = {}
    for i, row in enumerate(info):
        curves, ev = describe(raw[:, i], t, box)
        keys = sorted({round(f["t"]) for f in row["frames"]})
        parts[row["id"]] = {"does": how(curves, ev), "events": ev, "keyframes": keys, **curves}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"duration": total, "step": step, "parts": parts}, separators=(",", ":")), encoding="utf-8")

    cols = ("appear", "start", "fastest", "land", "over", "settle")
    print(f"{'part':20s}" + "".join(f"{c:>9s}" for c in cols) + "   what it does / its keyframes (ms)")
    for name, part in sorted(parts.items(), key=lambda kv: kv[1]["events"].get("start", kv[1]["events"].get("appear", 9e9))):
        ev = part["events"]
        if ev:
            keys = ", ".join(str(k) for k in part["keyframes"][:12])
            print(f"{'#' + name:20s}" + "".join(f"{ev[c]:9.0f}" if c in ev else f"{'':9s}" for c in cols) + f"   {part['does']}" + (f"  [{keys}]" if keys else ""))
    still = [n for n, part in parts.items() if not part["events"]]
    if still:
        print("does not move by itself: " + ", ".join(still))
    for line in cascades(parts):
        print("cascade  " + line)
    print(f"{len(parts)} parts, {total:g} ms, sampled every {step:g} ms -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
