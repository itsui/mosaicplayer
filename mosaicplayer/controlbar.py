"""The optional control bar under the videos: one bar for all of them.

The seek bar is proportional: halfway means halfway through every video,
however long each one is. It follows the longest video, whose time it shows.
"""

from __future__ import annotations

import time

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import QAbstractButton, QHBoxLayout, QLabel, QWidget

ACCENT = QColor(120, 200, 255)
REFRESH_MS = 250


def fmt(seconds: float) -> str:
    seconds = int(seconds or 0)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


class SeekBar(QWidget):
    """A line with a handle; click or drag anywhere on it."""

    moved = Signal(float, bool)  # position 0..1, True when the mouse was released

    MARGIN = 8

    def __init__(self, parent=None):
        super().__init__(parent)
        self.fraction = 0.0
        self.dragging = False
        self.setMinimumWidth(80)
        self.setCursor(Qt.PointingHandCursor)

    def set_fraction(self, fraction: float):
        fraction = min(max(fraction, 0.0), 1.0)
        if fraction != self.fraction:
            self.fraction = fraction
            self.update()

    def _fraction_at(self, x: float) -> float:
        width = max(self.width() - 2 * self.MARGIN, 1)
        return min(max((x - self.MARGIN) / width, 0.0), 1.0)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.dragging = True
            self.set_fraction(self._fraction_at(event.position().x()))
            self.moved.emit(self.fraction, False)

    def mouseMoveEvent(self, event):
        if self.dragging:
            self.set_fraction(self._fraction_at(event.position().x()))
            self.moved.emit(self.fraction, False)

    def mouseReleaseEvent(self, event):
        if self.dragging and event.button() == Qt.LeftButton:
            self.dragging = False
            self.set_fraction(self._fraction_at(event.position().x()))
            self.moved.emit(self.fraction, True)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        y, width = self.height() / 2, self.width() - 2 * self.MARGIN
        x = self.MARGIN + width * self.fraction
        p.setBrush(QColor(255, 255, 255, 60))
        p.drawRoundedRect(QRectF(self.MARGIN, y - 2, width, 4), 2, 2)
        p.setBrush(ACCENT)
        p.drawRoundedRect(QRectF(self.MARGIN, y - 2, x - self.MARGIN, 4), 2, 2)
        p.setBrush(Qt.white)
        p.drawEllipse(QPointF(x, y), 6, 6)


class IconButton(QAbstractButton):
    """Flat button that draws its own icon, so it looks the same on every system."""

    def __init__(self, icon: str, tip: str, slot, parent=None):
        super().__init__(parent)
        self.icon_name = icon
        self.setToolTip(tip)
        self.setAccessibleName(tip)
        self.setFocusPolicy(Qt.NoFocus)  # Space and the other keys stay with the window
        self.clicked.connect(slot)

    def sizeHint(self):
        return QSize(32, 32)

    def set_icon(self, icon: str):
        if icon != self.icon_name:
            self.icon_name = icon
            self.update()

    def enterEvent(self, event):
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        if self.underMouse():
            p.setBrush(QColor(255, 255, 255, 80 if self.isDown() else 35))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(2, 2, -2, -2), 4, 4)
        p.translate(self.width() / 2, self.height() / 2)
        p.setBrush(QColor(235, 235, 235))
        if self.icon_name == "play":
            p.drawPolygon(QPolygonF([QPointF(-5, -7), QPointF(-5, 7), QPointF(7, 0)]))
        elif self.icon_name == "pause":
            p.drawRect(QRectF(-6, -7, 4, 14))
            p.drawRect(QRectF(2, -7, 4, 14))
        elif self.icon_name == "restart":
            p.drawRect(QRectF(-7, -6, 3, 12))
            p.drawPolygon(QPolygonF([QPointF(7, -6), QPointF(7, 6), QPointF(-3, 0)]))
        else:  # "sound" or "muted"
            p.drawPolygon(QPolygonF([QPointF(-9, -3), QPointF(-5, -3), QPointF(0, -7),
                                     QPointF(0, 7), QPointF(-5, 3), QPointF(-9, 3)]))
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(235, 235, 235), 1.8, Qt.SolidLine, Qt.RoundCap))
            if self.icon_name == "sound":
                p.drawArc(QRectF(-3, -4, 8, 8), -60 * 16, 120 * 16)
                p.drawArc(QRectF(-4, -7, 14, 14), -60 * 16, 120 * 16)
            else:
                p.drawLine(QPointF(4, -3), QPointF(10, 3))
                p.drawLine(QPointF(4, 3), QPointF(10, -3))


class ControlBar(QWidget):
    def __init__(self, canvas, toggle_mute, parent=None):
        super().__init__(parent)
        self.canvas = canvas
        self._last_seek = 0.0
        self._longest = None
        self._longest_checked = 0.0
        self.setAttribute(Qt.WA_StyledBackground)
        self.setStyleSheet("ControlBar { background: #1b1b1e; } QLabel { color: #ebebeb; }")
        self.setFixedHeight(38)

        def after(action):
            def run():
                action()
                self.refresh()
            return run

        self.play = IconButton("pause", "Pause / play all (Space)",
                               after(lambda: canvas.set_all_paused(not canvas.all_paused())))
        self.restart = IconButton("restart", "Restart all (Home)", after(canvas.restart_all))
        self.mute = IconButton("muted", "Mute / unmute all (M)", after(toggle_mute))
        self.seek = SeekBar()
        self.seek.setToolTip("Move all videos: halfway is halfway through each one")
        self.seek.moved.connect(self._seek)
        self.time = QLabel()
        self.time.setToolTip("Time of the longest video")
        row = QHBoxLayout(self)
        row.setContentsMargins(6, 0, 10, 0)
        row.setSpacing(2)
        row.addWidget(self.play)
        row.addWidget(self.restart)
        row.addWidget(self.seek, 1)
        row.addWidget(self.time)
        row.addSpacing(4)
        row.addWidget(self.mute)

        self._timer = QTimer(self, interval=REFRESH_MS)
        self._timer.timeout.connect(self.refresh)
        canvas.tiles_changed.connect(self._forget_longest)

    def showEvent(self, event):
        self._forget_longest()
        self.refresh()
        self._timer.start()
        super().showEvent(event)

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def _forget_longest(self):
        self._longest = None

    def _seek(self, fraction: float, final: bool):
        now = time.monotonic()
        # Fast keyframe seeks while dragging, fewer per second the more videos
        # there are; an exact one on release.
        wait = 0.05 + 0.005 * len(self.canvas.tiles)
        if final or now - self._last_seek > wait:
            self._last_seek = now
            self.canvas.seek_all_to(fraction, exact=final)
        if self._longest is not None:
            self._show_time(fraction * self._longest.progress()[1], self._longest.progress()[1])

    def refresh(self):
        tiles = self.canvas.active_tiles()
        self.play.set_icon("play" if not tiles or self.canvas.all_paused() else "pause")
        self.mute.set_icon("sound" if any(not t.entry.muted for t in tiles) else "muted")
        now = time.monotonic()
        # Lengths rarely change (a video still loading, or replaced by another):
        # asking every player several times a second would be a waste.
        if self._longest not in tiles or now - self._longest_checked > 2.0:
            self._longest_checked = now
            self._longest = max(tiles, key=lambda t: t.progress()[1], default=None)
        position, duration = self._longest.progress() if self._longest else (0.0, 0.0)
        # Keep showing where the handle was let go until the players get there.
        if self.seek.dragging or now - self._last_seek < 0.3:
            return
        self.seek.set_fraction(position / duration if duration > 0 else 0.0)
        self._show_time(position, duration)

    def _show_time(self, position: float, duration: float):
        self.time.setText(f"{fmt(position)} / {fmt(duration)}" if duration > 0 else "")
