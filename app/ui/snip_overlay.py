"""Lightweight full-screen region snip overlay for local OCR translation (no global hotkey needed)."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QGuiApplication,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QWidget


class ScreenSnipOverlay(QWidget):
    """Full-screen frozen-desktop drag-selection overlay that emits the cropped QImage."""

    region_captured = Signal(QImage)
    cancelled = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._full_pixmap: QPixmap = QPixmap()
        self._origin: QPoint | None = None
        self._current: QPoint | None = None
        self._virtual_geo = QRect()

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)

    def start_snip(self) -> None:
        """Freeze the active monitor (or virtual desktop) and open the drag-select overlay."""
        cursor_pos = QGuiApplication.primaryScreen().availableGeometry().center()
        try:
            from PySide6.QtGui import QCursor

            cursor_pos = QCursor.pos()
        except Exception:
            pass

        screen = QGuiApplication.screenAt(cursor_pos) or QGuiApplication.primaryScreen()
        if screen is None:
            self.cancelled.emit()
            self.close()
            return

        geo = screen.geometry()
        self._virtual_geo = geo
        self._full_pixmap = screen.grabWindow(0)
        self.setGeometry(geo)
        self.show()
        self.raise_()
        self.activateWindow()

    def _selection_rect(self) -> QRect:
        if self._origin is None or self._current is None:
            return QRect()
        return QRect(self._origin, self._current).normalized()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Draw frozen desktop screenshot
        if not self._full_pixmap.isNull():
            painter.drawPixmap(self.rect(), self._full_pixmap)

        # Draw semi-transparent dark mask
        mask_color = QColor(15, 23, 42, 118)
        sel = self._selection_rect()
        if sel.isValid() and sel.width() > 2 and sel.height() > 2:
            # Fill 4 bands around the selected rectangle so the selection stays crystal clear
            w, h = self.width(), self.height()
            painter.fillRect(QRect(0, 0, w, sel.top()), mask_color)
            painter.fillRect(QRect(0, sel.bottom() + 1, w, h - sel.bottom() - 1), mask_color)
            painter.fillRect(QRect(0, sel.top(), sel.left(), sel.height()), mask_color)
            painter.fillRect(QRect(sel.right() + 1, sel.top(), w - sel.right() - 1, sel.height()), mask_color)

            # Crisp blue selection border
            painter.setPen(QPen(QColor("#3B82F6"), 2.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(sel)

            # Compact dimension pill above/inside selection
            dim_text = f"{sel.width()} × {sel.height()}"
            font = QFont("Segoe UI", 10, QFont.Weight.DemiBold)
            painter.setFont(font)
            fm = painter.fontMetrics()
            tw = fm.horizontalAdvance(dim_text) + 14
            th = fm.height() + 6
            badge_x = max(8, min(sel.left(), w - tw - 8))
            badge_y = sel.top() - th - 6 if sel.top() >= th + 10 else sel.top() + 6
            badge_rect = QRectF(badge_x, badge_y, tw, th)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(15, 23, 42, 210))
            painter.drawRoundedRect(badge_rect, 5.0, 5.0)
            painter.setPen(QColor("#FFFFFF"))
            painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, dim_text)
        else:
            painter.fillRect(self.rect(), mask_color)

        # Top-center unobtrusive instruction pill
        hint = "左键框选要识别翻译的文字区域 · 右键或 Esc 取消"
        font = QFont("Microsoft YaHei UI", 10, QFont.Weight.DemiBold)
        painter.setFont(font)
        fm = painter.fontMetrics()
        hw = fm.horizontalAdvance(hint) + 26
        hh = fm.height() + 12
        hint_rect = QRectF((self.width() - hw) / 2.0, 18.0, hw, hh)
        painter.setPen(QPen(QColor(255, 255, 255, 70), 1.0))
        painter.setBrush(QColor(15, 23, 42, 200))
        painter.drawRoundedRect(hint_rect, 8.0, 8.0)
        painter.setPen(QColor("#F8FAFC"))
        painter.drawText(hint_rect, Qt.AlignmentFlag.AlignCenter, hint)
        painter.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.cancelled.emit()
            self.close()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = event.position().toPoint()
            self._current = self._origin
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._origin is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self._current = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._origin is not None:
            self._current = event.position().toPoint()
            sel = self._selection_rect()
            self._origin = None
            self._current = None

            if sel.width() < 8 or sel.height() < 8 or self._full_pixmap.isNull():
                self.cancelled.emit()
                self.close()
                return

            dpr = self._full_pixmap.devicePixelRatio() or 1.0
            phys_rect = QRect(
                int(round(sel.x() * dpr)),
                int(round(sel.y() * dpr)),
                max(1, int(round(sel.width() * dpr))),
                max(1, int(round(sel.height() * dpr))),
            )
            cropped = self._full_pixmap.copy(phys_rect).toImage()
            self.hide()
            self.region_captured.emit(cropped)
            self.close()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.cancelled.emit()
            self.close()
            return
        super().keyPressEvent(event)
