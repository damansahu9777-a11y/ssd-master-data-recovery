"""Programmatic vector logo generator for Partition Data Recovery (works cleanly inside PyInstaller)."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap


def create_app_pixmap(size: int = 28) -> QPixmap:
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)

    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    s = float(size)
    pad = s * 0.08
    rect = QRectF(pad, pad, s - 2 * pad, s - 2 * pad)

    # Shield background gradient
    grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
    grad.setColorAt(0.0, QColor("#1f6feb"))
    grad.setColorAt(1.0, QColor("#0d419d"))

    shield = QPainterPath()
    cx = s * 0.5
    shield.moveTo(cx, pad)
    shield.lineTo(s - pad, s * 0.24)
    shield.cubicTo(s - pad, s * 0.62, s * 0.78, s * 0.86, cx, s - pad)
    shield.cubicTo(s * 0.22, s * 0.86, pad, s * 0.62, pad, s * 0.24)
    shield.closeSubpath()

    p.fillPath(shield, grad)
    p.setPen(QPen(QColor("#79c0ff"), max(1.0, s * 0.05)))
    p.drawPath(shield)

    # Inner disk platter + recovered partition arc
    disk_r = s * 0.22
    disk_rect = QRectF(cx - disk_r, s * 0.49 - disk_r, disk_r * 2, disk_r * 2)
    p.setPen(QPen(QColor("#ffffff"), max(1.3, s * 0.065)))
    p.drawEllipse(disk_rect)

    # Highlighted green partition arc
    p.setPen(QPen(QColor("#3fb950"), max(1.6, s * 0.085), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawArc(disk_rect, 30 * 16, 120 * 16)

    # Center spindle
    p.setBrush(QColor("#e6edf3"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(QPointF(cx, s * 0.49), max(1.2, s * 0.055), max(1.2, s * 0.055))

    p.end()
    return pix


def create_app_icon() -> QIcon:
    icon = QIcon()
    for sz in (16, 24, 32, 48, 64):
        icon.addPixmap(create_app_pixmap(sz))
    return icon
