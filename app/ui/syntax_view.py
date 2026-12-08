"""Visual interlinear English syntax diagram widget with color-coded underlines and role labels."""

from __future__ import annotations

import html
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QToolTip, QWidget

from app.offline_engine import SyntaxSegment


@dataclass
class _Piece:
    text: str
    role: str  # empty for plain unannotated text/punctuation
    color: str
    note: str
    show_role: bool = True


@dataclass
class _PlacedBox:
    rect: QRectF
    text_rect: QRectF
    piece: _Piece


class SyntaxDiagramCanvas(QWidget):
    """Paints English text with wide line spacing, colored syntactic underlines, and role labels below."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._english_text = ""
        self._segments: list[SyntaxSegment] = []
        self._pieces: list[_Piece] = []
        self._boxes: list[_PlacedBox] = []
        self._hovered_idx: int = -1

        self._text_font = QFont("Segoe UI", 10)
        self._text_font.setPixelSize(14)
        self._role_font = QFont("Microsoft YaHei UI", 8)
        self._role_font.setPixelSize(11)
        self._role_font.setWeight(QFont.Weight.DemiBold)

        self._pad_x = 8
        self._pad_y = 8
        self._row_gap = 14
        self._underline_gap = 4
        self._role_gap = 3
        self._word_gap = 5
        self._content_height = 60

        self.setMouseTracking(True)
        self.setMinimumHeight(60)

    def set_syntax_data(self, english_text: str, segments: list[SyntaxSegment]) -> None:
        self._english_text = english_text.strip()
        self._segments = list(segments)
        self._pieces = self._build_pieces(self._english_text, self._segments)
        self._hovered_idx = -1
        self._relayout()
        self.update()

    def clear_data(self) -> None:
        self._english_text = ""
        self._segments = []
        self._pieces = []
        self._boxes = []
        self._hovered_idx = -1
        self._content_height = 60
        self.setMinimumHeight(60)
        self.update()

    @staticmethod
    def _build_pieces(text: str, segments: list[SyntaxSegment]) -> list[_Piece]:
        pieces: list[_Piece] = []
        cursor = 0
        for seg in segments:
            if seg.start > cursor:
                gap = text[cursor : seg.start]
                for part in _split_preserving_newlines(gap):
                    if part == "\n":
                        pieces.append(_Piece("\n", "", "", "", False))
                    elif part.strip():
                        pieces.append(_Piece(part.strip(), "", "", "", False))
            if seg.end > seg.start:
                pieces.append(_Piece(seg.text, seg.role, seg.color, seg.note, True))
            cursor = max(cursor, seg.end)

        if cursor < len(text):
            tail = text[cursor:]
            for part in _split_preserving_newlines(tail):
                if part == "\n":
                    pieces.append(_Piece("\n", "", "", "", False))
                elif part.strip():
                    pieces.append(_Piece(part.strip(), "", "", "", False))
        return pieces

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._relayout()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._relayout()

    def sizeHint(self) -> QSize:
        return QSize(max(260, self.width()), self._content_height)

    def _relayout(self) -> None:
        self._boxes = []
        avail_w = max(180, self.width() - self._pad_x * 2)
        tm = QFontMetrics(self._text_font)
        rm = QFontMetrics(self._role_font)

        text_h = tm.height()
        role_h = rm.height()
        row_h = text_h + self._underline_gap + 3 + self._role_gap + role_h

        x = float(self._pad_x)
        y = float(self._pad_y)

        # Expand overly long single pieces on word boundaries so nothing overflows right edge
        render_pieces: list[_Piece] = []
        for p in self._pieces:
            if p.text == "\n":
                render_pieces.append(p)
                continue
            pw = tm.horizontalAdvance(p.text)
            if pw <= avail_w or " " not in p.text:
                render_pieces.append(p)
                continue
            # Split long constituent across words while preserving role color on each wrapped chunk
            words = p.text.split(" ")
            buf: list[str] = []
            first_chunk = True
            for w in words:
                trial = " ".join(buf + [w])
                if buf and tm.horizontalAdvance(trial) > avail_w:
                    render_pieces.append(_Piece(" ".join(buf), p.role, p.color, p.note, first_chunk))
                    first_chunk = False
                    buf = [w]
                else:
                    buf.append(w)
            if buf:
                render_pieces.append(_Piece(" ".join(buf), p.role, p.color, p.note, first_chunk))

        for p in render_pieces:
            if p.text == "\n":
                x = float(self._pad_x)
                y += row_h + self._row_gap
                continue

            tw = tm.horizontalAdvance(p.text)
            rw = rm.horizontalAdvance(p.role) if (p.role and p.show_role) else 0
            # Give a tiny breathing room around underlined blocks so adjacent colored underlines stay clearly separated
            box_w = float(max(tw, rw) + (6 if p.role else 0))

            # Punctuation sticks tightly to previous token
            is_punct = (not p.role) and len(p.text) <= 2 and all(ch in ",.;:!?)]}—-" for ch in p.text)
            if is_punct and self._boxes and x > self._pad_x:
                x = max(float(self._pad_x), x - self._word_gap + 1)

            if x > self._pad_x and (x + box_w) > (self._pad_x + avail_w):
                x = float(self._pad_x)
                y += row_h + self._row_gap

            text_x = x + (box_w - tw) / 2.0
            full_rect = QRectF(x, y, box_w, row_h)
            text_rect = QRectF(text_x, y, float(tw), float(text_h))
            self._boxes.append(_PlacedBox(rect=full_rect, text_rect=text_rect, piece=p))

            x += box_w + self._word_gap

        self._content_height = max(60, int(y + row_h + self._pad_y))
        if self.minimumHeight() != self._content_height:
            self.setMinimumHeight(self._content_height)
            self.updateGeometry()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        tm = QFontMetrics(self._text_font)
        rm = QFontMetrics(self._role_font)

        for idx, box in enumerate(self._boxes):
            p = box.piece
            if idx == self._hovered_idx and p.role:
                tint = QColor(p.color)
                tint.setAlpha(24)
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(tint)
                painter.drawRoundedRect(box.rect.adjusted(-1, -1, 1, 1), 5, 5)

            # 1. Crisp English text on top
            painter.setFont(self._text_font)
            painter.setPen(QColor("#0F172A"))
            baseline_y = box.text_rect.top() + tm.ascent()
            painter.drawText(QPointF(box.text_rect.left(), baseline_y), p.text)

            # 2. Colored syntactic underline & Chinese role tag below
            if p.role:
                role_color = QColor(p.color)
                line_y = box.text_rect.bottom() + self._underline_gap
                pen = QPen(role_color, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
                painter.setPen(pen)
                line_left = box.rect.left() + 2
                line_right = box.rect.right() - 2
                painter.drawLine(QPointF(line_left, line_y), QPointF(line_right, line_y))

                if p.show_role:
                    painter.setFont(self._role_font)
                    painter.setPen(role_color)
                    rw = rm.horizontalAdvance(p.role)
                    rx = box.rect.left() + (box.rect.width() - rw) / 2.0
                    ry = line_y + self._role_gap + rm.ascent()
                    painter.drawText(QPointF(rx, ry), p.role)

        painter.end()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        hit = -1
        for idx, box in enumerate(self._boxes):
            if box.piece.role and box.rect.contains(pos):
                hit = idx
                break

        if hit != self._hovered_idx:
            self._hovered_idx = hit
            self.update()
            if hit != -1:
                p = self._boxes[hit].piece
                role_html = html.escape(p.role)
                preview_text = p.text if len(p.text) <= 44 else p.text[:44] + "…"
                tip = f"<b>【{role_html}】</b>{html.escape(preview_text)}"
                if p.note:
                    tip += f"<br/><span style='color:#475569;'>{html.escape(p.note)}</span>"
                QToolTip.showText(event.globalPosition().toPoint(), tip)
            else:
                QToolTip.hideText()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        if self._hovered_idx != -1:
            self._hovered_idx = -1
            self.update()
        QToolTip.hideText()
        super().leaveEvent(event)


def _split_preserving_newlines(chunk: str) -> list[str]:
    result: list[str] = []
    lines = chunk.split("\n")
    for i, line in enumerate(lines):
        if i > 0:
            result.append("\n")
        for token in line.split():
            if token:
                result.append(token)
    return result
