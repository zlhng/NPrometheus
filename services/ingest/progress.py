"""Progress bars for the ingest log.

The container has no TTY, so a bar that redraws in place (tqdm-style carriage
returns) turns into garbage in `docker compose logs`. Each update is a whole
log line instead, throttled so a long run prints a line every few seconds.
"""
import logging
import os
import time

log = logging.getLogger("ingest")

PROGRESS_SECONDS = float(os.getenv("PROGRESS_SECONDS", "2"))
WIDTH = 24


def _clock(seconds: float) -> str:
    s = int(seconds + 0.5)
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class Overall:
    """Whole-folder progress, in files: `overall 35% 1840/5200 files ETA ~1:12:00`.

    Files already in the index count as done, so after a restart this picks up
    where it left off instead of starting from zero. The ETA is rough: it
    assumes the remaining files take as long as the ones done in this pass.
    """

    def __init__(self, total: int, done: int):
        self.total = total
        self.done = self.done_at_start = done
        self.start = time.monotonic()

    def advance(self, n: int = 1) -> None:
        self.done += n

    def __str__(self) -> str:
        pct = self.done * 100 // self.total if self.total else 100  # floored: 100% only when finished
        line = f"overall {pct}% {self.done}/{self.total} files"
        fresh = self.done - self.done_at_start
        if fresh and self.done < self.total:
            per_file = (time.monotonic() - self.start) / fresh
            line += f" ETA ~{_clock((self.total - self.done) * per_file)}"
        return line


class Bar:
    """Logs `label [#####-----] 42% 105/250 files 3.1/s ETA 0:47`.

    quiet=True suppresses the bar entirely for work that finishes within one
    interval, so fast inner loops (a text-only PDF) add no log noise.
    `overall`, if given, is appended to every line as the whole-folder position.
    """

    def __init__(self, label: str, total: int, unit: str = "files", quiet: bool = False,
                 overall: "Overall | None" = None):
        self.label = label
        self.total = total
        self.unit = unit
        self.quiet = quiet
        self.overall = overall
        self.n = 0
        self.note = ""  # default suffix for each line, e.g. the file being worked on
        self.start = self.last = time.monotonic()
        self.shown = False
        if total and not quiet:
            self._emit()

    def _emit(self, note: str = "") -> None:
        now = time.monotonic()
        elapsed = now - self.start
        frac = self.n / self.total if self.total else 1.0
        filled = int(WIDTH * frac)
        line = f"{self.label} [{'#' * filled}{'-' * (WIDTH - filled)}] {frac:4.0%} {self.n}/{self.total} {self.unit}"
        if self.n and elapsed > 0:
            rate = self.n / elapsed
            line += f" {rate:.1f}/s" if rate >= 1 else f" {elapsed / self.n:.1f}s/{self.unit.rstrip('s')}"
            if self.n < self.total:
                line += f" ETA {_clock((self.total - self.n) / rate)}"
            else:
                line += f" in {_clock(elapsed)}"
        note = note or self.note
        if note:
            line += f" | {note}"
        if self.overall:
            line += f" | {self.overall}"
        log.info(line)
        self.last = now
        self.shown = True

    def advance(self, n: int = 1, note: str = "") -> None:
        """Count `n` more items done. `note` is appended to the line (e.g. the current file)."""
        self.n += n
        if self.n >= self.total:
            if self.shown or not self.quiet:
                self._emit(note)
        elif time.monotonic() - self.last >= PROGRESS_SECONDS:
            self._emit(note)
