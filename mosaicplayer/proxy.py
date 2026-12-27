"""Lighter copies ("proxies") of heavy videos, made in the background with ffmpeg.

A wall of 1080p60, 1440p and 4K videos needs more decoding than the GPU's video
decoder can give (it sat at 99% with 15 such videos while 84 small ones played
fine on the CPU). Tiles are much smaller than those videos anyway, so a heavy
video gets a copy scaled down to ``height`` on its short side, and its tile
switches to the copy once it is ready. Copies are cached by the original's
path, size and modification time, so they are made once.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QStandardPaths, Signal

log = logging.getLogger(__name__)

CACHE_VERSION = 1  # bump when the copies' settings change, so old ones are remade
CACHE_LIMIT_BYTES = 30 * 1024 ** 3  # oldest copies are deleted beyond this
MAX_FPS = 60


def default_cache_dir() -> Path:
    base = QStandardPaths.writableLocation(QStandardPaths.GenericCacheLocation)
    return Path(base or Path.home() / ".cache") / "mosaicplayer" / "proxies"


def proxy_name(path: str, height: int) -> str | None:
    """File name of the copy of ``path``; None if the file can't be read."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = f"{os.path.abspath(path)}|{st.st_size}|{st.st_mtime_ns}|{height}|{CACHE_VERSION}"
    return hashlib.sha1(key.encode("utf-8", "surrogatepass")).hexdigest() + ".mp4"


def proxy_command(src: str, dst: str, height: int, encoder: str) -> list[str]:
    """ffmpeg command that writes a lighter copy of ``src`` to ``dst``.

    The short side becomes at most ``height`` (never upscaled; portrait videos
    keep their orientation), the frame rate at most 60, 8-bit H.264 + AAC.
    """
    landscape = "gt(iw,ih)"
    scale = (f"scale=w='if({landscape},-2,trunc(min({height},iw)/2)*2)'"
             f":h='if({landscape},trunc(min({height},ih)/2)*2,-2)'")
    if encoder == "h264_nvenc":
        video = ["-c:v", "h264_nvenc", "-preset", "p4", "-rc", "vbr", "-cq", "23", "-b:v", "0"]
    else:
        video = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]
    return ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-v", "error", "-nostats",
            "-progress", "pipe:1", "-i", src,
            "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
            "-vf", f"{scale},format=yuv420p", "-fpsmax", str(MAX_FPS),
            *video, "-g", str(2 * MAX_FPS),
            "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart", "-f", "mp4", dst]


def parse_progress(text: str) -> float | None:
    """Seconds encoded so far, from ffmpeg's -progress output (last value wins)."""
    seconds = None
    for line in text.splitlines():
        key, _, value = line.partition("=")
        if key in ("out_time_us", "out_time_ms") and value.strip().isdigit():
            seconds = int(value) / 1e6  # both are microseconds, despite the name
    return seconds


def prune_cache(folder: Path, limit: int = CACHE_LIMIT_BYTES) -> int:
    """Delete the least recently used copies beyond ``limit`` bytes; returns how many."""
    try:
        files = [(f.stat().st_mtime, f.stat().st_size, f) for f in folder.glob("*.mp4")]
    except OSError:
        return 0
    total = sum(size for _, size, _ in files)
    removed = 0
    for _, size, f in sorted(files):
        if total <= limit:
            break
        try:
            f.unlink()
            total -= size
            removed += 1
        except OSError:
            pass
    return removed


@dataclass
class _Job:
    src: str
    dst: Path
    duration: float
    encoder: str = "libx264"
    done_s: float = 0.0
    process: QProcess | None = None


class ProxyMaker(QObject):
    """Queue of copies to make; emits ``ready(original, copy)`` for each one done."""

    ready = Signal(str, str)

    def __init__(self, height=720, cache_dir: Path | None = None, max_jobs=2, parent=None):
        super().__init__(parent)
        self.height = height
        self.folder = Path(cache_dir) if cache_dir else default_cache_dir()
        self.max_jobs = max_jobs
        self.available = shutil.which("ffmpeg") is not None
        self._encoders: list[str] | None = None
        self._queue: list[_Job] = []
        self._running: list[_Job] = []
        self._failed: set[str] = set()
        self.made = 0
        if self.available and self.folder.is_dir():
            for part in self.folder.glob("*.part"):  # left by a crash or a kill
                part.unlink(missing_ok=True)
            prune_cache(self.folder)

    # --- lookups --------------------------------------------------------------

    def lookup(self, src: str) -> str | None:
        """The finished copy of ``src``, if there is one."""
        if "://" in src:
            return None
        name = proxy_name(src, self.height)
        if name is None:
            return None
        path = self.folder / name
        if not path.is_file():
            return None
        try:
            os.utime(path)  # recently used: pruned last
        except OSError:
            pass
        return str(path)

    def busy(self) -> bool:
        return bool(self._queue or self._running)

    def status(self) -> str:
        if not self.available:
            return "lighter copies: ffmpeg not found"
        parts = [f"lighter copies: {self.made} made"]
        if self._running:
            done = [j.done_s / j.duration for j in self._running if j.duration > 0]
            pct = f" {100 * sum(done) / len(done):.0f}%" if done else ""
            parts.append(f"{len(self._running)} making{pct}")
        if self._queue:
            parts.append(f"{len(self._queue)} waiting")
        if self._failed:
            parts.append(f"{len(self._failed)} failed")
        return "   ".join(parts)

    # --- making copies ----------------------------------------------------------

    def request(self, src: str, duration: float = 0.0) -> bool:
        """Queue a copy of ``src``; True if a new one was queued."""
        if not self.available or "://" in src or src in self._failed:
            return False
        if self.lookup(src) or any(j.src == src for j in self._queue + self._running):
            return False
        name = proxy_name(src, self.height)
        if name is None:
            return False
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            log.warning("no folder for lighter copies: %s", e)
            return False
        self._queue.append(_Job(src, self.folder / name, duration or 0.0))
        self._pump()
        return True

    def cancel(self, src: str) -> None:
        """Forget a queued copy (its video was closed); one being made carries on."""
        self._queue = [j for j in self._queue if j.src != src]

    def _encoder_order(self) -> list[str]:
        if self._encoders is None:
            try:
                out = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True,
                                     text=True, timeout=10, env=_system_env(),
                                     **_no_window()).stdout
            except (OSError, subprocess.SubprocessError):
                out = ""
            # NVENC is a separate chip from the decoder playback uses, and quick;
            # it may be listed without a usable NVIDIA GPU, so x264 is the fallback.
            self._encoders = (["h264_nvenc"] if "h264_nvenc" in out else []) + ["libx264"]
        return self._encoders

    def _pump(self):
        while self._queue and len(self._running) < self.max_jobs:
            job = self._queue.pop(0)
            job.encoder = self._encoder_order()[0]
            self._start(job)

    def _start(self, job: _Job):
        part = job.dst.with_suffix(".part")
        cmd = proxy_command(job.src, str(part), self.height, job.encoder)
        if sys.platform != "win32" and shutil.which("nice"):
            cmd = ["nice", "-n", "10", *cmd]  # playback comes first
        proc = QProcess(self)
        proc.setProgram(cmd[0])
        proc.setArguments(cmd[1:])
        env = QProcessEnvironment()
        for key, value in _system_env().items():
            env.insert(key, value)
        proc.setProcessEnvironment(env)
        proc.readyReadStandardOutput.connect(lambda j=job: self._on_output(j))
        proc.finished.connect(lambda code, _status, j=job: self._on_finished(j, code))
        proc.errorOccurred.connect(  # "finished" never comes if it can't start
            lambda err, j=job: err == QProcess.FailedToStart and self._on_finished(j, -1))
        job.process = proc
        job.done_s = 0.0
        self._running.append(job)
        log.info("making a lighter copy of %s with %s", job.src, job.encoder)
        proc.start()

    def _on_output(self, job: _Job):
        if job.process is None:
            return
        done = parse_progress(bytes(job.process.readAllStandardOutput()).decode(errors="replace"))
        if done is not None:
            job.done_s = done

    def _on_finished(self, job: _Job, code: int):
        proc, job.process = job.process, None
        if job in self._running:
            self._running.remove(job)
        part = job.dst.with_suffix(".part")
        error = bytes(proc.readAllStandardError()).decode(errors="replace").strip() if proc else ""
        if proc is not None:
            proc.deleteLater()
        if code == 0 and part.is_file() and part.stat().st_size > 0:
            os.replace(part, job.dst)
            self.made += 1
            self.ready.emit(job.src, str(job.dst))
        else:
            part.unlink(missing_ok=True)
            order = self._encoder_order()
            later = order[order.index(job.encoder) + 1:] if job.encoder in order else []
            if later:
                log.info("%s failed for %s, trying %s: %s", job.encoder, job.src, later[0],
                         error[-300:])
                if job.encoder == "h264_nvenc":
                    self._encoders = later  # don't try NVENC again this session
                job.encoder = later[0]
                self._start(job)
                return
            log.warning("could not make a lighter copy of %s: %s", job.src, error[-300:])
            self._failed.add(job.src)
        self._pump()

    def stop(self):
        """Stop every job (on exit); unfinished copies are deleted."""
        self._queue.clear()
        for job in list(self._running):
            proc = job.process
            job.process = None
            if proc is not None:
                proc.finished.disconnect()
                proc.errorOccurred.disconnect()
                proc.kill()
                proc.waitForFinished(2000)
            job.dst.with_suffix(".part").unlink(missing_ok=True)
        self._running.clear()


def _no_window() -> dict:
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def _system_env() -> dict:
    """Environment for the system's ffmpeg: a packaged build points the library
    path at its own copies, which can stop other programs from starting."""
    env = dict(os.environ)
    if getattr(sys, "frozen", False) and sys.platform != "win32":
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        env.pop("LD_LIBRARY_PATH", None)
        if original:
            env["LD_LIBRARY_PATH"] = original
    return env
