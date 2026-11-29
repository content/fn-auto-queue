"""Debug screenshots for later analysis.

Each run gets its own folder: debug/<YYYYmmdd_HHMMSS>/. Every saved frame is a
PNG of the game client area plus a .txt file with the same name holding the
detection and tracker details. The PNGs can be fed back into
`auto_queue.py --test` to reproduce a decision.
"""

from __future__ import annotations

import time
from collections import deque
from pathlib import Path

from PIL import Image


class DebugRecorder:
    def __init__(self, base_dir: Path, enabled: bool, max_files: int = 2000,
                 ring_size: int = 15) -> None:
        self.enabled = enabled
        self.max_files = max_files
        self.written: deque[str] = deque()
        self.ring: deque[tuple[float, Image.Image, list[str]]] = deque(maxlen=ring_size)
        self.last_by_tag: dict[str, float] = {}
        self.dir = base_dir / time.strftime("%Y%m%d_%H%M%S")
        if enabled:
            self.dir.mkdir(parents=True, exist_ok=True)

    def _write(self, ts: float, frame: Image.Image, tag: str, info: list[str]) -> None:
        # Rotate: once the cap is reached, drop the oldest frames so the
        # latest matches are always on disk.
        while len(self.written) >= self.max_files:
            old = self.written.popleft()
            for ext in (".png", ".txt"):
                (self.dir / f"{old}{ext}").unlink(missing_ok=True)
        stem = time.strftime("%H%M%S", time.localtime(ts)) + f"_{int(ts * 1000) % 1000:03d}_{tag}"
        frame.save(self.dir / f"{stem}.png")
        (self.dir / f"{stem}.txt").write_text("\n".join(info), encoding="utf-8")
        self.written.append(stem)

    def save(self, frame: Image.Image | None, tag: str, info: list[str],
             min_interval: float = 0.0) -> None:
        """Save one frame. `min_interval` rate-limits frequent tags."""
        if not self.enabled or frame is None:
            return
        now = time.time()
        if now - self.last_by_tag.get(tag, 0.0) < min_interval:
            return
        self.last_by_tag[tag] = now
        self._write(now, frame, tag, info)

    def remember(self, frame: Image.Image, info: list[str]) -> None:
        """Keep the last frames in memory; dump_ring() writes them out."""
        if self.enabled:
            self.ring.append((time.time(), frame, info))

    def dump_ring(self, tag: str) -> None:
        if not self.enabled:
            return
        for i, (ts, frame, info) in enumerate(self.ring):
            self._write(ts, frame, f"{tag}_hist{i:02d}", info)
        self.ring.clear()

    def clear_ring(self) -> None:
        self.ring.clear()
