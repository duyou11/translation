"""Programmatically drawn crisp vector icons (zero external asset dependencies)."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap


def create_app_icon(size: int = 64) -> QIcon:
    """Create a vibrant rounded-square translation app icon."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    rect = QRectF(2, 2, size - 4, size - 4)
    radius = size * 0.24
    gradient = QLinearGradient(0, 0, size, size)
    gradient.setColorAt(0.0, QColor("#3B82F6"))
    gradient.setColorAt(1.0, QColor("#1D4ED8"))

    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    painter.fillPath(path, gradient)

    # Subtle inner border highlight
    painter.setPen(QPen(QColor(255, 255, 255, 55), max(1.0, size * 0.025)))
    painter.drawPath(path)

    # Draw stylized "A" / "文" badge
    painter.setPen(QColor("#FFFFFF"))
    font = QFont("Segoe UI", int(size * 0.36), QFont.Weight.Bold)
    painter.setFont(font)
    painter.drawText(QRectF(size * 0.08, size * 0.08, size * 0.56, size * 0.56), Qt.AlignmentFlag.AlignCenter, "A")

    font_small = QFont("Microsoft YaHei UI", int(size * 0.28), QFont.Weight.DemiBold)
    painter.setFont(font_small)
    painter.setPen(QColor(219, 234, 254))
    painter.drawText(QRectF(size * 0.36, size * 0.36, size * 0.56, size * 0.56), Qt.AlignmentFlag.AlignCenter, "译")

    painter.end()
    return QIcon(pixmap)


def create_translate_badge_icon(size: int = 24) -> QIcon:
    """Crisp icon for the floating selection translate button."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    painter.setPen(QColor("#FFFFFF"))
    font = QFont("Segoe UI", int(size * 0.54), QFont.Weight.Bold)
    painter.setFont(font)
    painter.drawText(QRectF(0, -1, size, size), Qt.AlignmentFlag.AlignCenter, "译")

    painter.end()
    return QIcon(pixmap)


def create_settings_icon(size: int = 18, color: str = "#475569") -> QIcon:
    """Simple crisp gear icon."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    cx = size / 2.0
    cy = size / 2.0
    pen = QPen(QColor(color), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    outer_r = size * 0.34
    inner_r = size * 0.16
    painter.drawEllipse(QPointF(cx, cy), outer_r, outer_r)
    painter.drawEllipse(QPointF(cx, cy), inner_r, inner_r)

    import math

    for i in range(8):
        angle = math.radians(i * 45)
        x1 = cx + math.cos(angle) * (outer_r + 0.3)
        y1 = cy + math.sin(angle) * (outer_r + 0.3)
        x2 = cx + math.cos(angle) * (size * 0.46)
        y2 = cy + math.sin(angle) * (size * 0.46)
        painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

    painter.end()
    return QIcon(pixmap)


def create_copy_icon(size: int = 16, color: str = "#475569") -> QIcon:
    """Simple crisp overlapping-sheets copy icon."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color), 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    back = QRectF(size * 0.32, size * 0.14, size * 0.52, size * 0.58)
    front = QRectF(size * 0.16, size * 0.30, size * 0.52, size * 0.58)
    painter.drawRoundedRect(back, 2.0, 2.0)
    painter.setBrush(QColor("#FFFFFF"))
    painter.drawRoundedRect(front, 2.0, 2.0)

    painter.end()
    return QIcon(pixmap)


def create_maximize_icon(size: int = 14, color: str = "#64748B") -> QIcon:
    """Crisp single-square maximize icon."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color), 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    pad = size * 0.18
    painter.drawRoundedRect(QRectF(pad, pad, size - 2 * pad, size - 2 * pad), 1.8, 1.8)
    painter.end()
    return QIcon(pixmap)


def create_restore_icon(size: int = 14, color: str = "#64748B") -> QIcon:
    """Crisp overlapping-squares restore-down icon."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor(color), 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    back = QRectF(size * 0.30, size * 0.16, size * 0.54, size * 0.54)
    front = QRectF(size * 0.16, size * 0.30, size * 0.54, size * 0.54)
    painter.drawRoundedRect(back, 1.6, 1.6)
    painter.setBrush(QColor("#FFFFFF"))
    painter.drawRoundedRect(front, 1.6, 1.6)

    painter.end()
    return QIcon(pixmap)


def create_speaker_icon(size: int = 15, color: str = "#2563EB") -> QIcon:
    """Crisp speaker with dual sound waves icon for English TTS pronunciation."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(color)
    pen = QPen(c, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(c)

    # Speaker cone body
    body = QPainterPath()
    body.moveTo(size * 0.14, size * 0.38)
    body.lineTo(size * 0.32, size * 0.38)
    body.lineTo(size * 0.52, size * 0.20)
    body.lineTo(size * 0.52, size * 0.80)
    body.lineTo(size * 0.32, size * 0.62)
    body.lineTo(size * 0.14, size * 0.62)
    body.closeSubpath()
    painter.drawPath(body)

    # Sound wave arcs
    painter.setBrush(Qt.BrushStyle.NoBrush)
    arc1 = QRectF(size * 0.48, size * 0.32, size * 0.24, size * 0.36)
    arc2 = QRectF(size * 0.56, size * 0.20, size * 0.32, size * 0.60)
    painter.drawArc(arc1, -45 * 16, 90 * 16)
    painter.drawArc(arc2, -48 * 16, 96 * 16)

    painter.end()
    return QIcon(pixmap)


def create_stop_icon(size: int = 14, color: str = "#DC2626") -> QIcon:
    """Crisp rounded stop square icon for interrupting active TTS playback."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))

    pad = size * 0.24
    painter.drawRoundedRect(QRectF(pad, pad, size - 2 * pad, size - 2 * pad), 2.2, 2.2)

    painter.end()
    return QIcon(pixmap)


def create_chat_icon(size: int = 16, color: str = "#1D4ED8") -> QIcon:
    """Crisp speech-bubble icon for the pure-English AI chat window."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(color)
    pen = QPen(c, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    bubble = QPainterPath()
    r = size * 0.18
    left = size * 0.14
    top = size * 0.16
    right = size * 0.86
    bottom = size * 0.72
    bubble.addRoundedRect(QRectF(left, top, right - left, bottom - top), r, r)
    painter.drawPath(bubble)

    # Small speech tail on bottom-left
    tail = QPainterPath()
    tail.moveTo(size * 0.28, bottom)
    tail.lineTo(size * 0.20, size * 0.87)
    tail.lineTo(size * 0.42, bottom)
    painter.drawPath(tail)

    # Three subtle chat dots inside the bubble
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(c)
    dot_r = max(1.0, size * 0.065)
    cy = (top + bottom) / 2.0
    for fx in (0.34, 0.50, 0.66):
        painter.drawEllipse(QPointF(size * fx, cy), dot_r, dot_r)

    painter.end()
    return QIcon(pixmap)


def create_mic_icon(size: int = 15, color: str = "#1D4ED8") -> QIcon:
    """Crisp microphone icon for voice input & dictation."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(color)
    pen = QPen(c, 1.45, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(c)

    # Capsule head
    cap_w = size * 0.28
    cap_h = size * 0.44
    cap_x = (size - cap_w) / 2.0
    cap_y = size * 0.13
    painter.drawRoundedRect(QRectF(cap_x, cap_y, cap_w, cap_h), cap_w / 2.0, cap_w / 2.0)

    # U-shaped cradle arc
    painter.setBrush(Qt.BrushStyle.NoBrush)
    arc_rect = QRectF(size * 0.23, size * 0.28, size * 0.54, size * 0.44)
    painter.drawArc(arc_rect, 180 * 16, 180 * 16)

    # Stand stem & base
    cx = size / 2.0
    painter.drawLine(QPointF(cx, size * 0.72), QPointF(cx, size * 0.87))
    painter.drawLine(QPointF(size * 0.34, size * 0.87), QPointF(size * 0.66, size * 0.87))

    painter.end()
    return QIcon(pixmap)


def create_waveform_icon(size: int = 16, color: str = "#047857") -> QIcon:
    """Crisp audio waveform icon for live audio transcription."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(color)
    pen = QPen(c, max(1.6, size * 0.11), Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)

    bars = (
        (0.18, 0.36, 0.64),
        (0.34, 0.22, 0.78),
        (0.50, 0.14, 0.86),
        (0.66, 0.26, 0.74),
        (0.82, 0.38, 0.62),
    )
    for fx, y1, y2 in bars:
        x = size * fx
        painter.drawLine(QPointF(x, size * y1), QPointF(x, size * y2))

    painter.end()
    return QIcon(pixmap)


def create_image_icon(size: int = 15, color: str = "#1D4ED8") -> QIcon:
    """Crisp picture/OCR icon for uploading or pasting an image."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(color)
    pen = QPen(c, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    frame = QRectF(size * 0.13, size * 0.17, size * 0.74, size * 0.66)
    painter.drawRoundedRect(frame, 2.2, 2.2)

    # Sun dot
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(c)
    painter.drawEllipse(QPointF(size * 0.34, size * 0.37), size * 0.08, size * 0.08)

    # Mountain ridge
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    ridge = QPainterPath()
    ridge.moveTo(size * 0.18, size * 0.74)
    ridge.lineTo(size * 0.44, size * 0.49)
    ridge.lineTo(size * 0.60, size * 0.64)
    ridge.lineTo(size * 0.72, size * 0.52)
    ridge.lineTo(size * 0.84, size * 0.74)
    painter.drawPath(ridge)

    painter.end()
    return QIcon(pixmap)


def create_snip_icon(size: int = 15, color: str = "#475569") -> QIcon:
    """Crisp corner-crop viewfinder icon for screen snip OCR."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    c = QColor(color)
    pen = QPen(c, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)

    p1 = size * 0.16
    p2 = size * 0.84
    arm = size * 0.22
    # 4 corner brackets
    corners = (
        ((p1, p1 + arm), (p1, p1), (p1 + arm, p1)),
        ((p2 - arm, p1), (p2, p1), (p2, p1 + arm)),
        ((p1, p2 - arm), (p1, p2), (p1 + arm, p2)),
        ((p2 - arm, p2), (p2, p2), (p2, p2 - arm)),
    )
    for a, b, d in corners:
        path = QPainterPath()
        path.moveTo(*a)
        path.lineTo(*b)
        path.lineTo(*d)
        painter.drawPath(path)

    # Center dot
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(c)
    painter.drawEllipse(QPointF(size * 0.5, size * 0.5), size * 0.08, size * 0.08)

    painter.end()
    return QIcon(pixmap)
