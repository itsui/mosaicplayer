"""One video tile: an mpv player that renders into its own framebuffer."""

from __future__ import annotations

import logging
import math
import random
import sys
import time
from pathlib import Path

import mpv
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QOpenGLContext
from PySide6.QtOpenGL import QOpenGLFramebufferObject

from .playlist import Entry
from .render import TileTarget

log = logging.getLogger(__name__)

DEFAULT_ASPECT = 16 / 9

from .options import AUTO, CPU, GPU_COPY, GPU_ZERO_COPY, LOOP

SCALING = {
    "quality": dict(scale="spline36", dscale="mitchell", cscale="spline36"),
    # Tiles are nearly always smaller than the video; cheap downscaling keeps
    # dozens of tiles (and 4K sources) at full frame rate.
    "balanced": dict(scale="spline36", dscale="bilinear", cscale="bilinear",
                     correct_downscaling=False, linear_downscaling=False),
    "fast": dict(scale="bilinear", dscale="bilinear", cscale="bilinear",
                 correct_downscaling=False, linear_downscaling=False, sigmoid_upscaling=False),
}


def _while_open(method):
    """Skip player calls on a closed tile.

    mpv reports from its own threads, so a queued notification (say, the video
    size) can reach the UI after its tile was closed; acting on it would touch a
    shut-down player.
    """
    def wrapper(self, *args, **kwargs):
        if self.closed:
            return None
        return method(self, *args, **kwargs)
    wrapper.__name__, wrapper.__doc__ = method.__name__, method.__doc__
    return wrapper


def _mpv_log(level, prefix, text):
    log.debug("mpv[%s] %s: %s", level, prefix, text.rstrip())


def _get_proc_address(_ctx, name):
    gl = QOpenGLContext.currentContext()
    return gl.getProcAddress(name) if gl else 0


# Must outlive every render context, so keep a module-level reference.
_PROC_ADDRESS_FN = mpv.MpvGlGetProcAddressFn(_get_proc_address)


class DecoderPolicy:
    """Decides which tiles decode on the GPU (NVDEC) and which on the CPU.

    Measured on an RTX 3090 with 32 clips of 480p-1080p h264:
      * GridPlayer's VLC/VDPAU path pinned NVDEC at 100% and stuttered;
      * NVDEC zero-copy ran at ~45% (it showed green line artifacts until the
        render workers synchronised with glFinish before handing textures over);
      * every GPU tile costs a CUDA context (a few hundred MB of VRAM), and with
        zero-copy so does every tile, because the interop is set up per player;
      * CPU decoding cost ~3 of 24 cores and no VRAM.
    So by default small videos use the CPU and only large ones use the GPU.
    """

    def __init__(self, mode=AUTO, budget_mpx=1200.0, max_gpu_tiles=24, auto_threshold_mpx=70.0,
                 hwdec_api="nvdec"):
        self.mode = mode
        self.budget_mpx = budget_mpx
        self.max_gpu_tiles = max_gpu_tiles
        self.auto_threshold_mpx = auto_threshold_mpx  # 1080p30 is ~62 Mpx/s
        self.hwdec_api = hwdec_api
        self._gpu: dict[int, float] = {}

    @property
    def gpu_hwdec(self) -> str:
        return self.hwdec_api if self.mode == GPU_ZERO_COPY else f"{self.hwdec_api}-copy"

    @property
    def interop(self) -> str:
        # Interop is only needed for zero-copy; creating it costs a CUDA
        # context per tile even when the tile decodes on the CPU.
        return "auto" if self.mode == GPU_ZERO_COPY else "no"

    def used_mpx(self) -> float:
        return sum(self._gpu.values())

    def gpu_tiles(self) -> int:
        return len(self._gpu)

    def decide(self, tile_id: int, load_mpx: float) -> bool:
        """True if this tile should decode on the GPU."""
        self._gpu.pop(tile_id, None)
        if self.mode == CPU:
            return False
        if self.mode == AUTO and load_mpx < self.auto_threshold_mpx:
            return False
        if (self.used_mpx() + load_mpx > self.budget_mpx
                or self.gpu_tiles() >= self.max_gpu_tiles):
            return False
        self._gpu[tile_id] = load_mpx
        return True

    def release(self, tile_id: int) -> None:
        self._gpu.pop(tile_id, None)


class Tile(QObject):
    aspect_changed = Signal()
    failed = Signal()
    reached_end = Signal()
    _loaded = Signal()  # mpv thread -> UI thread

    def __init__(self, entry: Entry, policy: DecoderPolicy, end_action=LOOP,
                 scaling="balanced", parent=None, resolve=None):
        super().__init__(parent)
        self.entry = entry
        self.policy = policy
        self.end_action = end_action
        self.aspect = DEFAULT_ASPECT
        self.aspect_known = False
        self.created = time.monotonic()
        self.error: str | None = None
        self.uses_gpu = False
        self.load_mpx = 0.0
        self._ctx: mpv.MpvRenderContext | None = None
        self.target = TileTarget()
        self.worker = None  # RenderWorker that owns this tile's GL objects
        self.frames_drawn = 0  # for the stats overlay
        self._dirty = True
        self._paused = bool(entry.paused)
        self._hwdec_current = "no"
        self._resume_at = entry.position  # restore a saved playlist position once
        self._at_end = False
        self.closed = False
        self._video_pixels = 0
        # ``resolve(path)`` gives a lighter copy of a video to play instead, or None.
        self._resolve = resolve or (lambda _path: None)
        self.proxy_path: str | None = None  # the lighter copy being played, if any
        self._keep_position: float | None = None  # where to continue after switching files

        # GPU modes start on the GPU (if there's room) before the size is known;
        # auto/CPU start on the CPU and move up once the video turns out large.
        start_gpu = policy.mode in (GPU_COPY, GPU_ZERO_COPY) and policy.decide(id(self), 30.0)
        self.uses_gpu = start_gpu

        audio_options = {}
        if sys.platform == "win32":
            # Close WASAPI on the playback thread before terminate() runs
            # on the Qt thread, where WASAPI cleanup can tear down Qt's OLE.
            audio_options["gapless_audio"] = "no"

        self.player = mpv.MPV(
            vo="libmpv",
            hwdec=policy.gpu_hwdec if start_gpu else "no",
            gpu_hwdec_interop=policy.interop,
            loop_file="inf" if end_action == LOOP else "no",
            keep_open="yes",
            mute="yes" if entry.muted else "no",
            aid="no" if entry.muted else "auto",
            pause=entry.paused,
            speed=entry.rate,
            volume=entry.volume * 100,
            # Fill the tile; the layout keeps any crop small.
            keepaspect="yes",
            panscan=1.0,
            # Many players at once: keep each one lean.
            cache="no",
            demuxer_max_bytes="16MiB",
            demuxer_max_back_bytes="8MiB",
            vd_lavc_threads=2,
            hr_seek="no",
            osc=False,
            input_default_bindings=False,
            input_vo_keyboard=False,
            terminal=False,
            ytdl="://" in entry.path,  # resolve web pages via yt-dlp if installed
            sub_auto="no",
            log_handler=_mpv_log if log.isEnabledFor(logging.DEBUG) else None,
            loglevel="v" if log.isEnabledFor(logging.DEBUG) else "warn",
            **audio_options,
            **SCALING.get(scaling, SCALING["balanced"]),
        )
        self.player.observe_property("video-params", self._on_video_params)
        self.player.observe_property("pause", self._on_pause)
        self.player.observe_property("hwdec-current", self._on_hwdec)
        self.player.observe_property("eof-reached", self._on_eof)
        self.player.event_callback("end-file")(self._on_end_file)
        self.player.event_callback("file-loaded")(lambda _event: self._loaded.emit())
        self._loaded.connect(self._after_load)  # queued: runs on the UI thread
        # Playback starts in init_gl(): libmpv's video output fails to open
        # unless the render context already exists.

    # --- mpv callbacks -----------------------------------------------------
    #
    # These run on mpv's event thread. They only record values and emit
    # signals: calling into the player from here races with the UI thread
    # closing it, and a seek during terminate() crashed libmpv (use after free).

    def _on_video_params(self, _name, params):
        if not params or not params.get("aspect"):
            return
        aspect = params["aspect"]
        pixels = params.get("w", 0) * params.get("h", 0)
        # A lighter copy keeps the shape but not the size; the decoder choice
        # depends on the size, so report that too.
        if not self.aspect_known or abs(aspect - self.aspect) > 1e-3 \
                or pixels != self._video_pixels:
            self.aspect = aspect
            self.aspect_known = True
            self._video_pixels = pixels
            self.aspect_changed.emit()

    def _on_pause(self, _name, value):
        self._paused = bool(value)

    def _on_hwdec(self, _name, value):
        self._hwdec_current = value or "no"

    def _on_eof(self, _name, value):
        self._at_end = bool(value)
        if value and self.end_action != LOOP:
            self.reached_end.emit()

    @_while_open
    def _after_load(self):
        """UI thread: restore a saved position or jump to a random one."""
        if self._keep_position is not None:  # switched to a lighter copy mid-play
            self.seek_to(self._keep_position, exact=True)
            self._keep_position = None
        elif self._resume_at:
            self.seek_to(self._resume_at, exact=True)
            self._resume_at = 0.0
        elif self.entry.start_random:
            self.seek_random()

    def _on_end_file(self, event):
        if self.closed:
            # Closing frees the render context first, which mpv reports as a
            # playback error. Signalling it from here during teardown kept the
            # closed tile (and its player) alive for good.
            return
        reason = getattr(event.data, "reason", None)
        if reason == mpv.MpvEventEndFile.ERROR:
            self.error = "cannot play this file"
            self.failed.emit()

    # --- decoder assignment (UI thread) -------------------------------------

    @_while_open
    def apply_decoder_policy(self):
        fps = self.player.container_fps or 30.0
        self.load_mpx = self._video_pixels * fps / 1e6
        use_gpu = self.policy.decide(id(self), self.load_mpx)
        if use_gpu != self.uses_gpu:
            self.uses_gpu = use_gpu
            self.player.hwdec = self.policy.gpu_hwdec if use_gpu else "no"

    def wants_proxy(self, threshold_mpx: float) -> bool:
        """True if this video is heavy enough to be worth a lighter copy."""
        return (self.proxy_path is None and not self.error and "://" not in self.entry.path
                and self.load_mpx >= threshold_mpx)

    def _media(self, path: str) -> str:
        """What to play for ``path``: its lighter copy if there is one."""
        self.proxy_path = self._resolve(path) if "://" not in path else None
        return self.proxy_path or path

    @_while_open
    def use_proxy(self, proxy: str):
        """Switch to a lighter copy of the current video, at the same moment."""
        if self.proxy_path == proxy:
            return
        position = self.player.time_pos
        if self._resume_at:  # not at its saved position yet: go there instead
            position, self._resume_at = self._resume_at, 0.0
        self._keep_position = position  # None (not started yet): start as usual
        log.info("%s: switching to its lighter copy at %s s", self.title, position)
        self.proxy_path = proxy
        self.player.play(proxy)

    @property
    def on_gpu(self) -> bool:
        return self._hwdec_current not in ("no", "")

    # --- rendering (render-worker thread, its GL context current) -----------

    def init_gl(self):
        try:
            self._ctx = mpv.MpvRenderContext(
                self.player, "opengl",
                opengl_init_params={"get_proc_address": _PROC_ADDRESS_FN},
            )
        except Exception:
            log.exception("could not create the video output for %s", self.entry.path)
            self.error = "could not start video output"
            self.failed.emit()
            return
        self._ctx.update_cb = self._on_render_update
        if self.player.path is None:
            self.player.play(self._media(self.entry.path))

    def _on_render_update(self):
        self._dirty = True
        worker = self.worker
        if worker is not None:
            worker.mark(self)

    def needs_render(self) -> bool:
        return self._dirty

    def request_size(self, width: int, height: int):
        """Called by the window when the layout changes the tile's size."""
        if self.target.size != (width, height):
            self.target.size = (width, height)
            self._dirty = True
            if self.worker is not None:
                self.worker.mark(self)

    def render_into_back(self) -> bool | None:
        """Render a new frame into the back buffer.

        True if something was drawn, None if the window is drawing from this
        tile right now (try again shortly), False if there was nothing to do.
        """
        if self._ctx is None:
            return False
        width, height = self.target.size
        if width < 1 or height < 1:
            return False
        back = self.target.back
        resized = back is None or back.width() != width or back.height() != height
        has_frame = self._ctx.update()
        if not (has_frame or resized or self._dirty):
            return False
        # Wait until the window is done drawing from this buffer (also before
        # replacing it with a resized one).
        if not self.target.claim_back():
            self._dirty = True  # don't lose the new frame
            return None
        if resized:
            self.target.back = back = QOpenGLFramebufferObject(width, height)
        self._dirty = False
        # Don't wait for the frame's display time: with dozens of tiles those
        # waits add up and the whole wall drops frames.
        self._ctx.render(flip_y=False, block_for_target_time=False,
                         opengl_fbo={"w": width, "h": height, "fbo": back.handle()})
        return True

    def swap_buffers(self, written=None):
        """Show the frame just rendered; ``written`` is the fence after rendering it."""
        self.frames_drawn += 1
        with self.target.lock:
            self.target.front, self.target.back = self.target.back, self.target.front
            old, self.target.write_fence = self.target.write_fence, (
                written.acquire() if written is not None else None)
        if old is not None:
            old.release()  # an earlier frame the window never drew
        # The new back buffer still holds an older frame; re-render it next time
        # even if mpv has no new frame, so both buffers converge after a resize.
        self._dirty = self._dirty or self.target.back is None

    def release_gl(self):
        if self._ctx is not None:
            self._ctx.free()
            self._ctx = None
        self.target.drop_fences()
        with self.target.lock:
            self.target.front = self.target.back = None

    # --- controls (UI thread) -----------------------------------------------

    @property
    def title(self) -> str:
        return Path(self.entry.path).stem if "://" not in self.entry.path else self.entry.path

    @property
    def paused(self) -> bool:
        return self._paused

    @_while_open
    def set_paused(self, paused: bool):
        if not paused and self._at_end:
            self.seek_to(0)  # stopped at the end ("stop" mode): play again from the start
        self._paused = paused
        self.player.pause = paused
        self.entry.paused = paused

    def toggle_pause(self):
        self.set_paused(not self.paused)

    @_while_open
    def set_muted(self, muted: bool):
        self.entry.muted = muted
        if muted:
            self.player.mute = True
        track = "no" if muted else "auto"  # skip audio decoding entirely while muted
        if sys.platform == "win32":
            # Track deselection closes WASAPI. Keep its COM cleanup on the
            # playback thread so it cannot tear down Qt's OLE apartment.
            self.player.command_async("set", "aid", track)
        else:
            self.player.aid = track
        if not muted:
            self.player.mute = False

    @_while_open
    def set_volume(self, volume: float):
        self.entry.volume = max(0.0, min(volume, 1.5))
        self.player.volume = self.entry.volume * 100

    @_while_open
    def set_speed(self, rate: float):
        self.entry.rate = max(0.1, min(rate, 8.0))
        self.player.speed = self.entry.rate

    @_while_open
    def set_end_action(self, action: str):
        self.end_action = action
        self.player.loop_file = "inf" if action == LOOP else "no"

    def seek(self, seconds: float):
        self._seek(seconds, "relative", "keyframes")

    @_while_open
    def seek_to(self, seconds: float, exact=False):
        """Seek to a time. Keyframe seeks are fast; ``exact`` lands on the frame."""
        duration = self.player.duration
        if duration:  # past the end (e.g. syncing to a longer video): go near the end
            seconds = min(seconds, max(duration - 0.05, 0.0))
        self._seek(max(0.0, seconds), "absolute", "exact" if exact else "keyframes")

    @_while_open
    def _seek(self, amount, reference, precision):
        if self.error or self.player.duration is None or not math.isfinite(amount):
            return  # nothing playable (yet) to seek in, or a nonsense target
        try:
            self.player.seek(amount, reference, precision)
        except (SystemError, ValueError) as e:  # mpv refused (mid-load, odd file)
            log.warning("seek %s %s failed for %s: %s", amount, reference, self.title, e)

    @_while_open
    def step_frame(self, back=False):
        """Pause and move one frame forward or back."""
        self.set_paused(True)  # mpv pauses anyway; this also remembers it
        try:
            self.player.command("frame-back-step" if back else "frame-step")
        except (SystemError, ValueError) as e:  # mpv refused (mid-load, odd file)
            log.warning("frame step failed for %s: %s", self.title, e)

    @_while_open
    def seek_random(self):
        duration = self.player.duration
        if duration and math.isfinite(duration) and duration > 0:
            # Exact: a keyframe seek snaps to the nearest keyframe, often seconds
            # apart, so similar videos all landed on the same few spots.
            self.seek_to(random.uniform(0, duration * 0.9), exact=True)

    @_while_open
    def zoom_at(self, steps: float, fx: float, fy: float):
        """Zoom by ``steps`` (log2 units) keeping the point (fx, fy) of the tile still.

        fx, fy are the cursor's position inside the tile, 0..1.
        """
        z = self.player.video_zoom or 0.0
        s = 2.0 ** z
        new_z = max(0.0, min(z + steps, 4.0))
        s2 = 2.0 ** new_z
        if new_z == 0.0:
            self.reset_zoom()
            return
        # mpv maps video point u to screen x = 0.5 + (u - 0.5) * s + pan * s
        for axis, f in (("x", fx), ("y", fy)):
            pan = getattr(self.player, f"video_pan_{axis}") or 0.0
            u = (f - 0.5 - pan * s) / s + 0.5
            new_pan = (f - 0.5 - (u - 0.5) * s2) / s2
            setattr(self.player, f"video_pan_{axis}", new_pan)
        self.player.video_zoom = new_z

    @_while_open
    def reset_zoom(self):
        self.player.video_zoom = 0.0
        self.player.video_pan_x = 0.0
        self.player.video_pan_y = 0.0

    def progress(self) -> tuple[float, float]:
        if self.closed:
            return (0.0, 0.0)
        return (self.player.time_pos or 0.0, self.player.duration or 0.0)

    @_while_open
    def snapshot_position(self):
        """Copy the current position into the entry before saving a playlist.

        A video that hasn't loaded yet (or hasn't reached its saved position)
        keeps the position it was opened with.
        """
        if self._resume_at or self.error:
            return
        position = self.player.time_pos
        if position is not None:
            self.entry.position = position

    @_while_open
    def replace(self, path: str):
        self.entry.path = path
        self.error = None
        self.aspect_known = False
        self.created = time.monotonic()
        self._keep_position = None
        self.player.play(self._media(path))

    def close(self):
        """Free the player. GL resources must already be released by the worker."""
        self.policy.release(id(self))
        self.closed = True  # late calls (queued from mpv threads) become no-ops
        self.player.terminate()
