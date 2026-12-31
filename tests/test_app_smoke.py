"""End-to-end smoke test: drives the real window through its menu actions.

Needs a display (X11/Wayland) and ffmpeg; skipped otherwise. Uses tiny
generated clips only.
"""

import locale
import os
import shutil
import subprocess
import time

import pytest
from PySide6.QtCore import Qt

pytestmark = pytest.mark.skipif(
    not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) or not shutil.which("ffmpeg"),
    reason="needs a display and ffmpeg")


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    folder = tmp_path_factory.mktemp("clips")
    for i, size in enumerate(["320x180", "180x320", "320x180", "240x180", "180x320", "320x180"]):
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        f"testsrc2=size={size}:rate=25:duration=2", "-c:v", "libx264", "-preset",
                        "ultrafast", "-pix_fmt", "yuv420p", str(folder / f"c{i}.mp4")], check=True)
    return folder


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication
    application = QApplication.instance() or QApplication([])
    locale.setlocale(locale.LC_NUMERIC, "C")
    yield application


def pump(app, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    from mosaicplayer.config import Config
    from mosaicplayer.window import MainWindow
    cfg = Config()
    monkeypatch.setattr(cfg, "save", lambda: None)
    # Never touch the real last session.
    monkeypatch.setattr(MainWindow, "_session_path",
                        staticmethod(lambda: tmp_path / "last-session.gpls"))
    win = MainWindow(cfg)
    win.resize(900, 600)
    win.show()
    yield win
    win.close()
    pump(app, 0.2)


def test_full_session(app, window, clips, tmp_path):
    from mosaicplayer.layout import LAYOUT_MODES
    from mosaicplayer.playlist import read_gpls
    from mosaicplayer.options import END_ACTIONS

    c = window.canvas
    window.load([clips])
    pump(app, 2.5)
    assert len(c.tiles) == 6
    assert all(t.aspect_known for t in c.tiles), "every tile reported its video size"
    assert len(c.rects) == 6

    # Every packing mode lays out all tiles inside the canvas.
    for mode in LAYOUT_MODES:
        window.set_layout_mode(mode)
        pump(app, 0.4)
        assert len(c.rects) == 6, mode
    window.set_layout_mode("rows")
    pump(app, 0.3)

    # Frames are actually rendered and composited.
    assert c.tile_fps() >= 0
    pump(app, 1.0)
    assert sum(t.frames_drawn for t in c.tiles) > 30
    image = c.grabFramebuffer()
    assert not image.isNull()

    # Playback controls.
    c.set_all_paused(True)
    pump(app, 0.3)
    assert c.all_paused()
    c.set_all_paused(False)
    window.toggle_mute_all()
    for tile in c.tiles:
        tile.seek(1)
    c.sync_to(c.tiles[0])
    c.set_all_speed(1.5)
    for action in END_ACTIONS:
        c.set_all_end_action(action)
    c.set_all_end_action("loop")

    # Arrange: swap, shuffle, sort, focus.
    first, second = c.tiles[0], c.tiles[1]
    c.swap(first, second)
    assert c.tiles[0] is second
    c.shuffle_order()
    c.sort_by_name()
    c.set_solo(c.tiles[2])
    pump(app, 0.3)
    assert len(c.rects) == 1
    c.set_solo(None)
    pump(app, 0.3)
    assert len(c.rects) == 6

    # Save and reload the playlist.
    out = tmp_path / "session.gpls"
    window._playlist_path = str(out)
    window.save_playlist()
    saved = read_gpls(out)
    assert len(saved.entries) == 6

    # Remove one, reload players (as after a decoder change), clear.
    c.remove_tile(c.tiles[-1])
    pump(app, 0.3)
    assert len(c.tiles) == 5
    c.reload_all()
    pump(app, 1.5)
    assert len(c.tiles) == 5
    window.close_all()
    pump(app, 0.3)
    assert not c.tiles

    window.load([str(out)])
    pump(app, 1.5)
    assert len(c.tiles) == 6


def test_focus_mode_and_playlist_with_videos(app, window, clips, tmp_path):
    from mosaicplayer.playlist import Entry, Playlist, write_gpls
    c = window.canvas
    window.load([clips])
    pump(app, 2.5)
    # Pause/play all only touches the focused video; the hidden ones stay paused.
    c.set_solo(c.tiles[0])
    pump(app, 0.3)
    c.set_all_paused(False)
    pump(app, 0.3)
    assert not c.tiles[0].paused
    assert all(t.paused for t in c.tiles[1:])
    c.set_solo(None)
    pump(app, 0.3)
    assert not any(t.paused for t in c.tiles)
    # A playlist opened together with other videos must not become the save target.
    extra = tmp_path / "extra.gpls"
    write_gpls(extra, Playlist([Entry(str(next(clips.iterdir())))]))
    window.close_all()
    window.load([str(extra), str(clips)])
    pump(app, 0.5)
    assert len(c.tiles) == 7 and window._playlist_path is None


def test_removed_tile_is_gone_at_once(app, window, clips):
    c = window.canvas
    window.load([clips])
    pump(app, 2.5)
    victim = c.tiles[2]
    rect = c._logical(c.rects[c._layout_tiles.index(victim)])
    c.remove_tile(victim)
    assert victim not in c._layout_tiles  # not drawn or clickable, even before relayout
    assert c.tile_at(rect.center()) is not victim
    assert len(c._layout_tiles) == len(c.rects) == 5


def test_stop_at_end_then_play_restarts(app, window, clips):
    c = window.canvas
    window.load([next(clips.iterdir())])
    pump(app, 2.0)
    tile = c.tiles[0]
    c.set_all_end_action("stop")
    tile.seek_to(1.9, exact=True)
    pump(app, 1.5)
    assert tile._at_end and tile.paused
    tile.set_paused(False)
    pump(app, 0.6)
    pos, _ = tile.progress()
    assert not tile.paused and pos < 1.5


def test_closed_tiles_are_freed(app, window, clips):
    import gc
    from PySide6.QtCore import QCoreApplication, QEvent
    from mosaicplayer.tile import Tile
    c = window.canvas
    for _ in range(3):
        window.load([clips])
        pump(app, 1.5)
        window.close_all()
        pump(app, 0.3)
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    gc.collect()
    assert not c.findChildren(Tile)
    assert sum(isinstance(o, Tile) for o in gc.get_objects()) <= 6  # not 18


def test_wheel_acts_once_per_notch(app, window, clips):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QWheelEvent
    c = window.canvas
    window.load([clips])
    pump(app, 2.5)
    tile = c._layout_tiles[0]
    pos = c._logical(c.rects[0]).center()

    def wheel(delta, mods=Qt.NoModifier):
        app.sendEvent(c, QWheelEvent(pos, c.mapToGlobal(pos), QPoint(0, 0), QPoint(0, delta),
                                     Qt.NoButton, mods, Qt.NoScrollPhase, False))

    for _ in range(8):  # one notch from a touchpad / high-resolution wheel
        wheel(15, Qt.AltModifier)
    assert tile.entry.size_weight == 1.41  # one step, not eight
    wheel(-120, Qt.AltModifier)
    assert tile.entry.size_weight == 1.0


def test_frame_steps(app, window, clips):
    c = window.canvas
    window.load([clips])
    pump(app, 2.5)
    c.hovered = None
    c.set_all_paused(True)
    for t in c.tiles:
        t.seek_to(1.0, exact=True)
    pump(app, 0.6)

    def times():
        return [t.player.time_pos for t in c.tiles]

    def moved(before):
        return [round(b - a, 2) for a, b in zip(before, times())]

    start = times()
    c.step_frames()
    pump(app, 0.6)
    assert moved(start) == [0.04] * 6  # the clips have 25 frames per second
    c.step_frames(back=True)
    pump(app, 1.0)
    assert moved(start) == [0.0] * 6
    c.hovered = c.tiles[2]  # only the video under the mouse
    c.step_frames()
    pump(app, 0.6)
    assert moved(start) == [0.0, 0.0, 0.04, 0.0, 0.0, 0.0]
    c.hovered = None
    c.set_all_paused(False)
    c.step_frames()  # stepping a playing video pauses it, and that is remembered
    pump(app, 0.3)
    assert c.all_paused() and all(t.entry.paused for t in c.tiles)


def test_keyboard_shortcuts(app, window, clips):
    import time
    from PySide6.QtTest import QTest
    c = window.canvas
    cfg = window.cfg
    window.activateWindow()
    window.load([clips])
    pump(app, 2.5)
    c.setFocus()

    def key(k, mod=Qt.NoModifier):
        # Shortcuts only reach the active window. While someone is using the
        # desktop, the window manager may keep focus elsewhere: skip, don't fail.
        deadline = time.monotonic() + 3
        while app.activeWindow() is not window and time.monotonic() < deadline:
            window.activateWindow()
            pump(app, 0.05)
        if app.activeWindow() is not window:
            pytest.skip("the window manager did not give the test window keyboard focus")
        QTest.keyClick(c, k, mod)
        pump(app, 0.2)

    key(Qt.Key_Space)
    assert c.all_paused()
    key(Qt.Key_Space)
    for i, mode in enumerate(["puzzle", "rows", "columns", "grid", "fixed-grid"], 1):
        key(getattr(Qt, f"Key_{i}"))
        assert cfg.layout_mode == mode
    key(Qt.Key_1)
    c.hovered = tile = c._layout_tiles[0]
    key(Qt.Key_Plus)
    assert tile.entry.size_weight == 1.41
    key(Qt.Key_0)
    assert tile.entry.size_weight == 1.0
    gap = cfg.gap
    key(Qt.Key_BracketRight)
    assert cfg.gap == gap + 2
    key(Qt.Key_N, Qt.ControlModifier)  # File > New clears everything
    assert not c.tiles
    window.load([clips])
    pump(app, 1.0)
    c.hovered = c._layout_tiles[0]
    key(Qt.Key_M, Qt.ControlModifier)
    assert not window.menuBar().isVisible()
    key(Qt.Key_M, Qt.ControlModifier)
    assert window.menuBar().isVisible()
    # Stay on top recreates the native window; it must get keyboard focus back.
    key(Qt.Key_T)
    deadline = time.monotonic() + 5
    while app.activeWindow() is not window and time.monotonic() < deadline:
        pump(app, 0.05)
    assert cfg.stay_on_top
    key(Qt.Key_Space)
    assert c.all_paused()
    key(Qt.Key_T)


def test_toasts_show_file_names_literally(app, window):
    window.toast("<i>clip</i> & co")
    assert window._toast.textFormat() == Qt.PlainText


def test_overlay_timer_idles(app, window, clips):
    c = window.canvas
    window.load([clips])
    pump(app, 2.0)
    c.hovered = None
    c._sync_overlay_timer()
    assert not c._overlay_timer.isActive()
    c.set_hud(True)
    assert c._overlay_timer.isActive()
    c.set_hud(False)
    assert not c._overlay_timer.isActive()


def test_many_videos_asks_first(app, window, clips, monkeypatch):
    from mosaicplayer.playlist import Entry
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "exec", lambda self: None)  # dialog "cancelled"
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda self: None)
    entries = [Entry(str(p)) for p in sorted(clips.iterdir())] * 12  # 72 videos
    assert window._confirm_many(entries) == []
    assert window._confirm_many(entries[:10]) == entries[:10]


def test_settings_dialog_round_trip(app, window):
    from dataclasses import replace
    from mosaicplayer.settings_dialog import SettingsDialog
    dialog = SettingsDialog(window.cfg, window)
    dialog.gap.setValue(6)
    dialog.layout_mode.setCurrentIndex(dialog.layout_mode.findData("columns"))
    dialog._accept()
    assert dialog.result_config.gap == 6
    assert dialog.result_config.layout_mode == "columns"
    window._replace_config(replace(dialog.result_config, titles="always"))
    assert window.cfg.layout_mode == "columns"
    # Menus show the new values.
    assert window.mode_actions["columns"].isChecked()
    assert window.title_actions["always"].isChecked()


def test_crop_toggle_keeps_custom_amount(app, window):
    window.cfg.max_crop = 0.25  # set in Settings
    window.set_crop(False)
    assert window.cfg.max_crop == 0.0
    window.set_crop(True)
    assert window.cfg.max_crop == 0.25


def test_fullscreen_returns_to_maximized(app, window):
    def wait_for(condition, seconds=4):
        end = time.monotonic() + seconds
        while not condition() and time.monotonic() < end:
            pump(app, 0.05)
        return condition()

    window.showMaximized()
    if not wait_for(window.isMaximized):
        pytest.skip("window manager did not maximize")
    window.toggle_fullscreen()
    assert wait_for(window.isFullScreen)
    window.toggle_fullscreen()
    assert wait_for(lambda: window.isMaximized() and not window.isFullScreen())


def test_settings_restore_defaults_waits_for_ok(app, window):
    from dataclasses import fields, replace
    from mosaicplayer.config import Config
    from mosaicplayer.settings_dialog import SettingsDialog
    changed = replace(window.cfg, gap=12, max_crop=0.35, decoder_mode="cpu", start_muted=True,
                      background="#123456", recent_files=["a.gpls", "b.gpls"], recent_limit=5)
    dialog = SettingsDialog(changed, window)
    assert dialog.max_crop.value() == 35  # not clamped to a lower maximum
    dialog._defaults()
    assert dialog.result_config is None  # nothing applied until OK
    dialog._accept()
    defaults = Config()
    for f in fields(Config):
        expected = changed.recent_files if f.name == "recent_files" else getattr(defaults, f.name)
        assert getattr(dialog.result_config, f.name) == expected, f.name


def test_settings_trims_recent_playlists(app, window):
    from dataclasses import replace
    from mosaicplayer.settings_dialog import SettingsDialog
    dialog = SettingsDialog(replace(window.cfg, recent_files=list("abcdef")), window)
    dialog.recent_limit.setValue(2)
    dialog._accept()
    assert dialog.result_config.recent_files == ["a", "b"]


def test_saving_at_once_keeps_saved_positions(app, window, clips, tmp_path):
    from mosaicplayer.playlist import Entry, Playlist, read_gpls, write_gpls
    source = tmp_path / "positions.gpls"
    paths = sorted(str(p) for p in clips.iterdir())[:3]
    write_gpls(source, Playlist([Entry(p, position=1.25) for p in paths]))
    window.load([str(source)])
    window.save_playlist()  # before the videos have loaded
    assert [e.position for e in read_gpls(source).entries] == [1.25] * 3


def test_adding_some_at_random_keeps_playlist_order(app, window, clips, monkeypatch):
    from mosaicplayer.playlist import Entry
    from PySide6.QtWidgets import QMessageBox
    monkeypatch.setattr(QMessageBox, "exec", lambda self: None)
    some = lambda self: next(b for b in self.buttons() if b.text().startswith("Add 64"))
    monkeypatch.setattr(QMessageBox, "clickedButton", some)
    entries = [Entry(f"/v/{i}.mp4") for i in range(100)]
    chosen = window._confirm_many(entries)
    assert len(chosen) == 64
    assert [int(e.path[3:-4]) for e in chosen] == sorted(int(e.path[3:-4]) for e in chosen)


def test_layout_in_flight_cannot_bring_back_closed_tiles(app, window, clips):
    c = window.canvas
    window.load([clips])
    pump(app, 2.5)
    old_tiles, old_result, generation = list(c._layout_tiles), c.layout_info, c._layout_generation
    window.close_all()
    # A refine thread that started before the close delivers its result now.
    c._layout_done.emit(generation, (old_tiles, old_result, None))
    pump(app, 0.05)
    assert not c._layout_tiles and c.tile_at(c.rect().center()) is None


def test_playlists_keep_their_settings(app, window, clips, tmp_path):
    import json
    from mosaicplayer.playlist import Entry, Playlist, write_gpls
    c, cfg = window.canvas, window.cfg
    defaults = cfg.playlist_settings()
    window.load([clips])
    pump(app, 1.0)
    # Changed from the menus and keys: this playlist only.
    window.set_layout_mode("rows")
    window.set_gap(8)
    cfg.max_crop = 0.25
    c.set_all_end_action("next")
    c.set_seed(3)
    out = tmp_path / "with-settings.gpls"
    window._playlist_path = str(out)
    window.save_playlist()
    saved = json.loads(next(ln for ln in out.read_text().splitlines() if ln.startswith("#P:"))[3:])
    assert saved["mosaicplayer"] == {**cfg.playlist_settings(), "seed": 3}
    assert cfg._defaults == defaults  # the defaults didn't change

    window.close_all()
    assert cfg.playlist_settings() == defaults and c.layout_seed == 0
    window.load([str(out)])
    assert (cfg.layout_mode, cfg.gap, cfg.max_crop, cfg.end_action) == ("rows", 8, 0.25, "next")
    assert c.layout_seed == 3
    assert window.mode_actions["rows"].isChecked() and window.crop_action.isChecked()
    pump(app, 1.0)
    assert all(t.end_action == "next" for t in c.tiles)

    # A playlist without settings (say, from GridPlayer) opens with the defaults.
    plain = tmp_path / "plain.gpls"
    write_gpls(plain, Playlist([Entry(str(next(clips.iterdir())))]))
    window.close_all()
    window.load([str(out)])
    window.close_all()
    window.load([str(plain)])
    assert cfg.playlist_settings() == defaults

    # Save as default.
    window.set_layout_mode("columns")
    window.save_settings_as_default()
    assert cfg._defaults["layout_mode"] == "columns" and cfg.is_default()
    window.set_layout_mode("grid")
    window.use_default_settings()
    assert cfg.layout_mode == "columns" and window.mode_actions["columns"].isChecked()


def test_random_positions_are_not_snapped_to_keyframes(app, window, tmp_path):
    # One keyframe in the whole clip: keyframe seeks would all land on 0.
    clip = tmp_path / "one_keyframe.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=size=320x180:rate=25:duration=8", "-c:v", "libx264", "-g", "1000",
                    "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(clip)], check=True)
    c = window.canvas
    window.load([str(clip)] * 4)
    pump(app, 2.0)
    c.set_all_paused(True)
    for tile in c.tiles:
        tile.seek_random()
    pump(app, 1.0)
    positions = [tile.progress()[0] for tile in c.tiles]
    assert len({round(p, 1) for p in positions}) >= 3, positions
    assert max(positions) > 1.0


def test_second_launch_adds_to_open_window(app, window, clips, tmp_path):
    """`mosaicplayer more.mp4` while a window is open adds to it and exits."""
    import sys
    from pathlib import Path
    from mosaicplayer.instance import SingleInstance
    name = f"/tmp/mp-smoke-{os.getpid()}"
    instance = SingleInstance(name)
    assert instance.claim()
    assert instance.listen(window.open_from_other_launch)
    try:
        window.load([str(clips / "c0.mp4")])
        pump(app, 1.0)
        assert len(window.canvas.tiles) == 1
        root = Path(__file__).resolve().parent.parent
        env = {**os.environ, "MOSAICPLAYER_INSTANCE": name, "PYTHONPATH": str(root)}
        proc = subprocess.Popen([sys.executable, "-m", "mosaicplayer", "c1.mp4", "c2.mp4"],
                                cwd=clips, env=env)
        end = time.monotonic() + 20
        while proc.poll() is None and time.monotonic() < end:
            pump(app, 0.05)
        assert proc.returncode == 0
        pump(app, 1.5)
        assert len(window.canvas.tiles) == 3  # appended, not replaced
    finally:
        instance.close()


def test_seek_bar_click_and_drag(app, window, clips):
    from PySide6.QtCore import QPointF
    from PySide6.QtTest import QTest
    c = window.canvas
    window.load([next(clips.iterdir())])
    pump(app, 2.0)
    tile = c._layout_tiles[0]
    c.set_all_end_action("loop")
    r = c._rect_of(tile)
    y = r.bottom() - 5
    at = lambda f: QPointF(r.left() + r.width() * f, y).toPoint()
    QTest.mouseMove(c, at(0.5))
    QTest.mouseClick(c, Qt.LeftButton, Qt.NoModifier, at(0.75))
    pump(app, 0.3)
    assert not tile.paused  # clicking the bar seeks, it doesn't pause
    assert abs(tile.progress()[0] - 1.5) < 0.35
    QTest.mousePress(c, Qt.LeftButton, Qt.NoModifier, at(0.6))
    QTest.mouseMove(c, at(0.4))
    QTest.mouseMove(c, QPointF(r.left() + r.width() * 0.1, r.center().y()).toPoint())  # off the bar
    QTest.mouseRelease(c, Qt.LeftButton, Qt.NoModifier, QPointF(r.left() + r.width() * 0.1, r.center().y()).toPoint())
    pump(app, 0.3)
    assert not tile.paused and c._scrub is None
    assert tile.progress()[0] < 0.6
    QTest.mouseClick(c, Qt.LeftButton, Qt.NoModifier, r.center().toPoint())
    pump(app, 0.1)
    assert tile.paused  # clicking the picture still pauses


def test_last_session_comes_back(app, window, clips, tmp_path):
    paths = sorted(str(p) for p in clips.iterdir())[:3]
    window.load(paths)
    window.set_layout_mode("rows")
    window.close_all()  # never saved as a playlist
    assert not window.canvas.tiles
    window.save_session()  # an empty window keeps the last session
    window.open_last_session()
    assert [t.entry.path for t in window.canvas.tiles] == paths
    assert window.cfg.layout_mode == "rows"
    assert window._playlist_path is None  # Ctrl+S asks where to save it
    assert not any("session" in p for p in window.cfg.recent_files)


def test_heavy_videos_switch_to_lighter_copies(app, window, clips, tmp_path):
    from mosaicplayer.config import Config
    assert not Config().proxies  # only when the user turns it on
    c = window.canvas
    c.proxies.folder = tmp_path / "proxies"
    window.load([clips / "c0.mp4"])
    pump(app, 1.0)
    assert not c.proxies.folder.exists() and not c.proxies.busy()
    window.close_all()

    window.cfg.proxies, window.cfg.proxy_threshold_mpx, c.proxies.height = True, 1.0, 120
    window.cfg.proxies = False
    window.load([clips / "c0.mp4"])
    pump(app, 1.0)
    tile = c.tiles[0]
    c.set_all_paused(True)
    tile.seek_to(1.0, exact=True)
    pump(app, 0.5)
    assert abs(tile.player.time_pos - 1.0) < 0.1
    window.cfg.proxies = True
    c._maybe_make_proxy(tile)
    end = time.monotonic() + 20
    while not tile.proxy_path and time.monotonic() < end:
        pump(app, 0.05)
    pump(app, 0.8)
    assert tile.proxy_path and tile.player.path == tile.proxy_path
    assert tile.paused and abs(tile.player.time_pos - 1.0) < 0.1  # same moment
    assert tile.entry.path == str(clips / "c0.mp4")  # playlists keep the original


def test_recent_playlist_replaces_open_videos(app, window, clips, tmp_path, monkeypatch):
    from mosaicplayer.playlist import Entry, Playlist, read_gpls, write_gpls
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    old, new, saved = tmp_path / "old.gpls", tmp_path / "new.gpls", tmp_path / "saved.gpls"
    write_gpls(old, Playlist([Entry(str(clips / "c0.mp4"))], {}))
    write_gpls(new, Playlist([Entry(str(clips / "c3.mp4"))], {}))

    def names(entries):
        return [os.path.basename(e.path) for e in entries]

    def open_recent(answer, save_as=""):
        monkeypatch.setattr(QMessageBox, "exec", lambda self: answer)
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a: (str(save_as), ""))
        window.close_all()
        window.load([str(old)])
        window.load([str(clips / "c1.mp4")])
        window.cfg.recent_files = [str(new)]
        window._fill_recent()
        window.recent_menu.actions()[0].trigger()
        pump(app, 0.3)
        return names(window.canvas.entries())

    assert open_recent(QMessageBox.Cancel) == ["c0.mp4", "c1.mp4"]
    assert open_recent(QMessageBox.Discard) == ["c3.mp4"]
    assert names(read_gpls(old).entries) == ["c0.mp4"]
    assert window._playlist_path == str(new)
    assert open_recent(QMessageBox.Save) == ["c3.mp4"]
    assert names(read_gpls(old).entries) == ["c0.mp4", "c1.mp4"]

    # Never saved before: Save asks where, and cancelling that keeps the videos.
    for target, expected in (("", ["c1.mp4"]), (saved, ["c3.mp4"])):
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, t=target: (str(t), ""))
        window.close_all()
        window.load([str(clips / "c1.mp4")])
        window.load([str(new)])
        assert names(window.canvas.entries()) == expected
    assert names(read_gpls(saved).entries) == ["c1.mp4"]


def test_playlist_replaces_however_it_is_opened(app, window, clips, tmp_path, monkeypatch):
    """Dropped, from the file manager or with Ctrl+O: never mixed into the open videos."""
    from mosaicplayer.playlist import Entry, Playlist, write_gpls
    from PySide6.QtCore import QMimeData, QPointF, QUrl
    from PySide6.QtGui import QDropEvent
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    new, broken = tmp_path / "new.gpls", tmp_path / "broken.gpls"
    write_gpls(new, Playlist([Entry(str(clips / "c3.mp4"))], {}))
    broken.write_bytes(b"\xff\xfe\x00")
    asked = []
    answer = QMessageBox.Discard
    monkeypatch.setattr(QMessageBox, "exec", lambda self: asked.append(1) or answer)

    def drop(path):
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(path))])
        window.dropEvent(QDropEvent(QPointF(50, 50), Qt.CopyAction, mime, Qt.LeftButton,
                                    Qt.NoModifier))

    def ctrl_o(path):
        monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *a: ([str(path)], ""))
        window.open_files()

    def opened(how, path):
        asked.clear()
        window.close_all()
        window.load([str(clips / "c0.mp4")])
        how(path)
        pump(app, 0.3)
        return [os.path.basename(e.path) for e in window.canvas.entries()]

    for how in (drop, ctrl_o, lambda path: window.open_from_other_launch([str(path)])):
        answer = QMessageBox.Discard
        assert opened(how, new) == ["c3.mp4"] and len(asked) == 1
        assert window._playlist_path == str(new)
        answer = QMessageBox.Cancel
        assert opened(how, new) == ["c0.mp4"] and len(asked) == 1
        # Videos are still added, and a playlist that can't be read closes nothing.
        assert opened(how, clips / "c1.mp4") == ["c0.mp4", "c1.mp4"] and not asked
        assert opened(how, broken) == ["c0.mp4"] and not asked


def test_control_bar_moves_all_videos_proportionally(app, window, tmp_path):
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest
    paths = []
    for seconds in (2, 6, 12):
        paths.append(tmp_path / f"{seconds}.mp4")
        subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        f"testsrc2=size=320x180:rate=25:duration={seconds}", "-c:v", "libx264",
                        "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(paths[-1])], check=True)
    c, bar = window.canvas, window.controls
    assert not bar.isVisible()  # only when turned on
    height = c.height()
    window.controls_action.trigger()
    pump(app, 0.2)
    assert window.cfg.show_controls and bar.isVisible() and c.height() == height - bar.height()
    window.load(paths)
    pump(app, 2.0)

    QTest.mouseClick(bar.play, Qt.LeftButton)
    assert c.all_paused() and bar.play.icon_name == "play"
    width, y = bar.seek.width(), bar.seek.height() // 2
    for part in (0.5, 0.25):
        x = round(bar.seek.MARGIN + (width - 2 * bar.seek.MARGIN) * part)
        QTest.mousePress(bar.seek, Qt.LeftButton, Qt.NoModifier, QPoint(width // 3, y))
        QTest.mouseMove(bar.seek, QPoint(x, y))
        QTest.mouseRelease(bar.seek, Qt.LeftButton, Qt.NoModifier, QPoint(x, y))
        pump(app, 0.8)
        for t, seconds in zip(c.tiles, (2, 6, 12)):  # the same part of each one
            assert abs(t.player.time_pos - seconds * part) < 0.1, (part, seconds)
        assert abs(bar.seek.fraction - part) < 0.02
    assert bar.time.text() == "0:03 / 0:12"  # the longest one's

    # With one video focused, the bar is for that one.
    c.set_solo(c.tiles[0])
    pump(app, 0.4)
    bar.seek.moved.emit(0.75, True)
    pump(app, 0.6)
    assert abs(c.tiles[0].player.time_pos - 1.5) < 0.1
    assert abs(c.tiles[2].player.time_pos - 3.0) < 0.1
    c.set_solo(None)

    QTest.mouseClick(bar.mute, Qt.LeftButton)
    assert not any(t.entry.muted for t in c.tiles) and bar.mute.icon_name == "sound"
    QTest.mouseClick(bar.mute, Qt.LeftButton)
    assert all(t.entry.muted for t in c.tiles) and bar.mute.icon_name == "muted"
    window.controls_action.trigger()
    assert not bar.isVisible()


def test_videos_move_between_windows(app, window, clips, tmp_path, monkeypatch):
    import json
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QDrag, QDropEvent
    from mosaicplayer import window as window_module
    from mosaicplayer.config import Config
    from mosaicplayer.windows import VIDEO_MIME, entry_from_json, new_window_command
    cfg = Config()
    monkeypatch.setattr(cfg, "save", lambda: None)
    other = window_module.MainWindow(cfg)
    other.show()
    try:
        c = window.canvas
        window.load([clips / "c0.mp4", clips / "c1.mp4", clips / "c2.mp4"])
        pump(app, 1.5)
        c.set_all_paused(True)
        tile = c.tiles[0]
        path = tile.entry.path
        tile.seek_to(1.0, exact=True)
        tile.set_speed(0.5)
        pump(app, 0.5)

        def exec_onto(target, source):
            """QDrag.exec, with the mouse let go over ``target``."""
            def run(drag, *_):
                mime = drag.mimeData()
                assert mime.formats() == [VIDEO_MIME]  # a file manager must not take the file
                event = QDropEvent(QPointF(target.canvas.rect().center()), Qt.MoveAction, mime,
                                   Qt.LeftButton, Qt.NoModifier)
                monkeypatch.setattr(QDropEvent, "source", lambda self: source)
                target.dropEvent(event)
                return event.dropAction() if event.isAccepted() else Qt.IgnoreAction
            return run

        # Dropped nowhere: nothing happens.
        monkeypatch.setattr(QDrag, "exec", lambda *_: Qt.IgnoreAction)
        c._drag_out(tile)
        assert len(c.tiles) == 3
        # Back in its own window: it stays.
        monkeypatch.setattr(QDrag, "exec", exec_onto(window, c))
        c._press = (QPointF(0, 0), tile)
        c._drag_out(tile)
        assert len(c.tiles) == 3 and tile in c.tiles
        # Onto another window: it moves there, as it was.
        monkeypatch.setattr(QDrag, "exec", exec_onto(other, None))
        c._drag_out(tile)
        assert [t.entry.path for t in other.canvas.tiles] == [path]
        assert len(c.tiles) == 2 and path not in [t.entry.path for t in c.tiles]
        pump(app, 1.5)
        moved = other.canvas.tiles[0]
        assert moved.paused and moved.entry.rate == 0.5
        assert abs(moved.player.time_pos - 1.0) < 0.1

        # "Move to a new window" starts one with this video, and only then removes it.
        started = []
        monkeypatch.setattr(window_module, "open_new_window", lambda e: started.append(e) or False)
        window.new_window(c.tiles[0])
        assert len(c.tiles) == 2
        monkeypatch.setattr(window_module, "open_new_window", lambda e: started.append(e) or True)
        window.new_window(c.tiles[0])
        assert len(c.tiles) == 1
        command, _ = new_window_command(started[1])
        assert "--new-window" in command
        assert entry_from_json(command[-1]).path == started[1].path
    finally:
        other.close()
    for bad in ("", "[]", "{}", '{"path": 3}', json.dumps({"path": str(tmp_path / "gone.mp4")})):
        assert entry_from_json(bad) is None
