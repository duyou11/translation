"""Structured, scannable popup card appearing at the bottom-right of a clicked word or phrase."""

from __future__ import annotations

import re

import pyperclip
from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QKeyEvent,
    QMouseEvent,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.ui.icons import create_copy_icon, create_speaker_icon, create_stop_icon
from app.ui.output_edit import SmartAutoScrollController
from app.ui.styles import LOOKUP_POPUP_QSS, apply_drop_shadow, clamp_point_to_screen

# Color-coded dictionary section headers for instant visual scanning
_SECTION_STYLES: dict[str, tuple[str, bool]] = {
    "音标": ("#4F46E5", False),
    "词性": ("#0284C7", False),
    "释义": ("#1D4ED8", True),
    "语境讲解": ("#0F766E", False),
    "语境": ("#0F766E", False),
    "讲解": ("#0F766E", False),
    "使用案例": ("#B45309", False),
    "例句": ("#B45309", False),
    "用法": ("#0F766E", False),
    "机翻释义": ("#1D4ED8", True),
}

_SECTION_LINE_RE = re.compile(
    r"^\s*(音标|词性|释义|语境讲解|语境|讲解|使用案例|例句|用法|机翻释义)\s*([：:])"
)


class OfflineLookupPopup(QWidget):
    """Floating resizable dictionary card showing structured word/phrase explanations."""

    closed = Signal()
    speak_requested = Signal(str)

    _OUTER_RESIZE_MARGIN = 6
    _INNER_RESIZE_MARGIN = 7
    _CORNER_EXTRA_MARGIN = 5

    def __init__(self, snippet: str, kind: str, engine_mode: str, parent=None) -> None:
        super().__init__(parent)
        self._snippet = snippet
        self._kind = kind
        self._engine_mode = engine_mode

        self._drag_offset: QPoint | None = None
        self._resize_edges: Qt.Edge = Qt.Edge(0)
        self._resize_start_global: QPoint | None = None
        self._resize_start_geo: QRect | None = None
        self._user_resized = False

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMouseTracking(True)

        self._build_ui()
        self.setStyleSheet(LOOKUP_POPUP_QSS)
        self.setMinimumSize(310, 175)
        self.setMaximumSize(760, 640)
        self.resize(395, 255)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)

        self._container = QWidget(self)
        self._container.setObjectName("LookupContainer")
        self._container.setMouseTracking(True)
        self._container.installEventFilter(self)
        apply_drop_shadow(self._container, blur_radius=20, offset_y=5, alpha=52)
        outer.addWidget(self._container)

        layout = QVBoxLayout(self._container)
        layout.setContentsMargins(14, 10, 14, 12)
        layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(6)

        word_lbl = QLabel(self._snippet, self._container)
        word_lbl.setObjectName("LookupTerm")
        word_lbl.setWordWrap(False)
        word_lbl.setToolTip(self._snippet)
        header.addWidget(word_lbl, 1)

        self._speak_btn = QPushButton(self._container)
        self._speak_btn.setObjectName("LookupIconBtn")
        self._speak_btn.setFixedSize(24, 24)
        self._speak_btn.setToolTip("美语朗读该词条（Kokoro-82M 离线）")
        self._speak_btn.setIcon(create_speaker_icon(14, "#2563EB"))
        self._speak_btn.setIconSize(QSize(14, 14))
        self._speak_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._speak_btn.clicked.connect(lambda: self.speak_requested.emit(self._snippet))
        header.addWidget(self._speak_btn)

        kind_text = "词组" if self._kind == "phrase" else "单词"
        engine_text = "本地 Ollama" if self._engine_mode == "ollama" else "离线 Argos"
        badge = QLabel(f"{kind_text} · {engine_text}", self._container)
        badge.setObjectName("LookupBadge")
        header.addWidget(badge)

        self._copy_btn = QPushButton(self._container)
        self._copy_btn.setObjectName("LookupIconBtn")
        self._copy_btn.setFixedSize(22, 22)
        self._copy_btn.setToolTip("复制释义")
        self._copy_btn.setIcon(create_copy_icon(12, "#475569"))
        self._copy_btn.setIconSize(QSize(12, 12))
        self._copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._copy_btn.setEnabled(False)
        self._copy_btn.clicked.connect(self._copy_text)
        header.addWidget(self._copy_btn)

        close_btn = QPushButton("×", self._container)
        close_btn.setObjectName("LookupCloseBtn")
        close_btn.setFixedSize(22, 22)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.close)
        header.addWidget(close_btn)

        layout.addLayout(header)

        divider = QFrame(self._container)
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet("background-color: #E2E8F0; max-height: 1px; border: none;")
        layout.addWidget(divider)

        self._output = QTextEdit(self._container)
        self._output.setObjectName("LookupOutput")
        self._output.setReadOnly(True)
        self._output.setMinimumHeight(105)
        self._output.setPlaceholderText("正在生成结构化离线词典释义…")
        self._scroll_ctrl = SmartAutoScrollController(self._output, self)
        layout.addWidget(self._output, 1)

    def show_at_bottom_right(self, anchor: QPoint) -> None:
        desired = QPoint(anchor.x() + 4, anchor.y() + 6)
        target = clamp_point_to_screen(desired, self.size(), margin=10)
        self.move(target)
        self.show()
        self.raise_()

    def start_streaming(self) -> None:
        self._output.clear()
        self._scroll_ctrl.reset()
        self._copy_btn.setEnabled(False)

    def append_token(self, token: str) -> None:
        self._scroll_ctrl.append_token(token)
        if "\n" in token or "：" in token or ":" in token:
            self._format_structured_sections()

    def finish_streaming(self, full_text: str) -> None:
        if full_text and not self._output.toPlainText():
            self._output.setPlainText(full_text)
        self._format_structured_sections()
        self._copy_btn.setEnabled(bool(self._output.toPlainText().strip()))
        self._auto_fit_height()

    def set_speaking_state(self, state: str) -> None:
        """Update speak button icon/tooltip: 'idle' | 'loading' | 'playing'."""
        if state == "loading":
            self._speak_btn.setIcon(create_speaker_icon(14, "#94A3B8"))
            self._speak_btn.setToolTip("正在合成语音…")
        elif state == "playing":
            self._speak_btn.setIcon(create_stop_icon(12, "#DC2626"))
            self._speak_btn.setToolTip("停止朗读")
        else:
            self._speak_btn.setIcon(create_speaker_icon(14, "#2563EB"))
            self._speak_btn.setToolTip("美语朗读该词条（Kokoro-82M 离线）")

    def show_error(self, message: str) -> None:
        self._copy_btn.setEnabled(False)
        self._output.setPlainText(message)
        self._auto_fit_height()

    def _format_structured_sections(self) -> None:
        """Apply clear vertical spacing and color-coded bold titles to each dictionary field."""
        doc = self._output.document()
        scrollbar = self._output.verticalScrollBar()
        saved_scroll = scrollbar.value()
        was_auto = self._scroll_ctrl.is_auto_scroll

        block = doc.begin()
        is_first = True
        while block.isValid():
            text = block.text()
            match = _SECTION_LINE_RE.match(text)

            block_cursor = QTextCursor(block)
            block_fmt = QTextBlockFormat()
            block_fmt.setLineHeight(142, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
            if match:
                block_fmt.setTopMargin(0 if is_first else 7)
                block_fmt.setBottomMargin(2)
            else:
                block_fmt.setTopMargin(2)
                block_fmt.setBottomMargin(2)
            block_cursor.setBlockFormat(block_fmt)

            if match:
                label_key = match.group(1)
                color_hex, emphasize_body = _SECTION_STYLES.get(label_key, ("#1D4ED8", False))
                label_end = match.end()

                # Highlighted bold section label (e.g. "音标：", "词性：", "释义：")
                label_cursor = QTextCursor(block)
                label_cursor.setPosition(block.position())
                label_cursor.setPosition(block.position() + label_end, QTextCursor.MoveMode.KeepAnchor)
                label_fmt = QTextCharFormat()
                label_fmt.setFontWeight(QFont.Weight.Bold)
                label_fmt.setForeground(QColor(color_hex))
                label_cursor.setCharFormat(label_fmt)

                # Clean body text after colon
                if label_end < len(text):
                    body_cursor = QTextCursor(block)
                    body_cursor.setPosition(block.position() + label_end)
                    body_cursor.setPosition(block.position() + len(text), QTextCursor.MoveMode.KeepAnchor)
                    body_fmt = QTextCharFormat()
                    body_fmt.setFontWeight(QFont.Weight.DemiBold if emphasize_body else QFont.Weight.Normal)
                    body_fmt.setForeground(QColor("#0F172A"))
                    body_cursor.setCharFormat(body_fmt)

            is_first = False
            block = block.next()

        if was_auto:
            self._scroll_ctrl._set_scroll_value(scrollbar.maximum())
        elif not scrollbar.isSliderDown():
            self._scroll_ctrl._set_scroll_value(saved_scroll)

    def _auto_fit_height(self) -> None:
        if self._user_resized:
            return
        doc_h = int(self._output.document().size().height())
        ideal = max(210, min(390, doc_h + 86))
        if ideal != self.height():
            self.resize(self.width(), ideal)
            clamped = clamp_point_to_screen(self.pos(), self.size(), margin=10)
            self.move(clamped)

    def _copy_text(self) -> None:
        text = self._output.toPlainText().strip()
        if not text:
            return
        try:
            pyperclip.copy(f"{self._snippet}\n{text}")
            self._copy_btn.setToolTip("已复制")
            QTimer.singleShot(1200, lambda: self._copy_btn.setToolTip("复制释义"))
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 8-direction edge & corner manual resizing + header dragging
    # ------------------------------------------------------------------
    def _hit_test_edges(self, pos: QPoint) -> Qt.Edge:
        rect = self._container.geometry()
        if not rect.isValid():
            return Qt.Edge(0)

        outer = self._OUTER_RESIZE_MARGIN
        inner = self._INNER_RESIZE_MARGIN
        corner_extra = self._CORNER_EXTRA_MARGIN
        x, y = pos.x(), pos.y()

        if (
            x < rect.left() - outer
            or x > rect.right() + outer
            or y < rect.top() - outer
            or y > rect.bottom() + outer
        ):
            return Qt.Edge(0)

        near_left = x <= rect.left() + inner
        near_right = x >= rect.right() - inner
        near_top = y <= rect.top() + inner
        near_bottom = y >= rect.bottom() - inner

        if near_left or near_right:
            near_top = near_top or y <= rect.top() + inner + corner_extra
            near_bottom = near_bottom or y >= rect.bottom() - inner - corner_extra
        if near_top or near_bottom:
            near_left = near_left or x <= rect.left() + inner + corner_extra
            near_right = near_right or x >= rect.right() - inner - corner_extra

        edges = Qt.Edge(0)
        if near_left:
            edges |= Qt.Edge.LeftEdge
        elif near_right:
            edges |= Qt.Edge.RightEdge
        if near_top:
            edges |= Qt.Edge.TopEdge
        elif near_bottom:
            edges |= Qt.Edge.BottomEdge
        return edges

    def _update_resize_cursor(self, edges: Qt.Edge) -> None:
        if edges in (
            Qt.Edge.LeftEdge | Qt.Edge.TopEdge,
            Qt.Edge.RightEdge | Qt.Edge.BottomEdge,
        ):
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif edges in (
            Qt.Edge.RightEdge | Qt.Edge.TopEdge,
            Qt.Edge.LeftEdge | Qt.Edge.BottomEdge,
        ):
            self.setCursor(Qt.CursorShape.SizeBDiagCursor)
        elif edges in (Qt.Edge.LeftEdge, Qt.Edge.RightEdge):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        elif edges in (Qt.Edge.TopEdge, Qt.Edge.BottomEdge):
            self.setCursor(Qt.CursorShape.SizeVerCursor)
        else:
            self.unsetCursor()

    def _begin_resize(self, edges: Qt.Edge, global_pos: QPoint) -> None:
        self._resize_edges = edges
        self._resize_start_global = global_pos
        self._resize_start_geo = QRect(self.geometry())
        self._user_resized = True
        self._update_resize_cursor(edges)

    def _perform_resize(self, global_pos: QPoint) -> None:
        if not self._resize_edges or self._resize_start_global is None or self._resize_start_geo is None:
            return
        delta = global_pos - self._resize_start_global
        geo = QRect(self._resize_start_geo)
        min_w, min_h = self.minimumWidth(), self.minimumHeight()
        max_w, max_h = self.maximumWidth(), self.maximumHeight()

        if self._resize_edges & Qt.Edge.LeftEdge:
            new_left = geo.left() + delta.x()
            geo.setLeft(max(geo.right() - max_w + 1, min(new_left, geo.right() - min_w + 1)))
        elif self._resize_edges & Qt.Edge.RightEdge:
            geo.setWidth(max(min_w, min(max_w, geo.width() + delta.x())))

        if self._resize_edges & Qt.Edge.TopEdge:
            new_top = geo.top() + delta.y()
            geo.setTop(max(geo.bottom() - max_h + 1, min(new_top, geo.bottom() - min_h + 1)))
        elif self._resize_edges & Qt.Edge.BottomEdge:
            geo.setHeight(max(min_h, min(max_h, geo.height() + delta.y())))

        self.setGeometry(geo)

    def _end_resize(self, local_pos: QPoint) -> None:
        self._resize_edges = Qt.Edge(0)
        self._resize_start_global = None
        self._resize_start_geo = None
        self._update_resize_cursor(self._hit_test_edges(local_pos))

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.HoverMove and not self._resize_edges and self._drag_offset is None:
            pos = event.position().toPoint()  # type: ignore[attr-defined]
            self._update_resize_cursor(self._hit_test_edges(pos))
        elif event.type() == QEvent.Type.HoverLeave and not self._resize_edges:
            self.unsetCursor()
        return super().event(event)

    def eventFilter(self, watched, event: QEvent) -> bool:
        if watched is self._container:
            etype = event.type()
            if etype == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent):
                if event.button() == Qt.MouseButton.LeftButton:
                    local_pos = self._container.mapToParent(event.position().toPoint())
                    edges = self._hit_test_edges(local_pos)
                    if edges:
                        self._begin_resize(edges, event.globalPosition().toPoint())
                        return True
                    if local_pos.y() <= self._container.geometry().top() + 36:
                        self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                        return True
            elif etype == QEvent.Type.MouseMove and isinstance(event, QMouseEvent):
                if self._resize_edges and (event.buttons() & Qt.MouseButton.LeftButton):
                    self._perform_resize(event.globalPosition().toPoint())
                    return True
                if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
                    self.move(event.globalPosition().toPoint() - self._drag_offset)
                    return True
            elif etype == QEvent.Type.MouseButtonRelease and isinstance(event, QMouseEvent):
                if self._resize_edges:
                    local_pos = self._container.mapToParent(event.position().toPoint())
                    self._end_resize(local_pos)
                    return True
                if self._drag_offset is not None:
                    self._drag_offset = None
                    return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            edges = self._hit_test_edges(pos)
            if edges:
                self._begin_resize(edges, event.globalPosition().toPoint())
                event.accept()
                return
            if pos.y() <= self._container.geometry().top() + 36:
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._resize_edges and (event.buttons() & Qt.MouseButton.LeftButton):
            self._perform_resize(event.globalPosition().toPoint())
            event.accept()
            return
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._resize_edges:
            self._end_resize(event.position().toPoint())
            event.accept()
            return
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def closeEvent(self, event) -> None:
        self.closed.emit()
        super().closeEvent(event)
