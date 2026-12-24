"""Open a Pixel2Motion page in a real browser and seek it: shared by measure_motion.py and export_video.py."""
from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from pathlib import Path

_SEEK = """t => {
  const root = document.getElementById('logo-root');
  const all = root.getAnimations ? root.getAnimations({subtree: true}) : [];
  for (const a of all) { a.pause(); a.currentTime = t; }
  return all.length;
}"""


class Page:
    def __init__(self, page, url: str):
        self.page, self.url, self.seekable = page, url, None

    def load(self, t: float) -> None:
        self.page.goto(f"{self.url}?t={t:g}")
        self.page.wait_for_function("window.__p2mReady === true")

    def seek(self, t: float) -> None:
        """Show the choreography at t ms. Pages driven by their own script are reloaded with ?t=."""
        if self.seekable is None:
            self.load(0)
            self.seekable = self.page.evaluate(_SEEK, 0) > 0
        if self.seekable:
            self.page.evaluate(_SEEK, t)
        else:
            self.load(t)

    def duration(self) -> float | None:
        value = self.page.evaluate("document.getElementById('logo-root')?.dataset.p2mDuration")
        return float(value) if value else None


def _launch(pw):
    """The browser Playwright brought, else an installed Chrome, else CHROME_BIN."""
    tries = [{}, {"channel": "chrome"}]
    if os.environ.get("CHROME_BIN"):
        tries.insert(0, {"executable_path": os.environ["CHROME_BIN"]})
    for i, options in enumerate(tries):
        try:
            return pw.chromium.launch(**options)
        except Exception as err:  # noqa: BLE001 - Playwright raises its own types
            if i == len(tries) - 1:
                sys.exit(f"No browser could be started. Run: python -m playwright install chromium\n{str(err)[:400]}")


@contextmanager
def open_page(html: Path, size: tuple[int, int] = (900, 600), scale: float = 1.0):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        sys.exit("Playwright is not installed. Run:\n  pip install playwright && python -m playwright install chromium")
    if not html.is_file():
        sys.exit(f"{html} does not exist")
    with sync_playwright() as pw:
        browser = _launch(pw)
        page = browser.new_page(viewport={"width": size[0], "height": size[1]}, device_scale_factor=scale)
        try:
            yield Page(page, html.resolve().as_uri())
        finally:
            browser.close()
