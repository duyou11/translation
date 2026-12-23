"""Reusable selectable output editor with underlined word/phrase lookup, smart auto-scroll & AI drawer."""

from __future__ import annotations

import html
import re

import pyperclip
from PySide6.QtCore import QEvent, QObject, QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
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
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.offline_engine import (
    SYNTAX_ROLE_COLORS,
    ComplexSentenceItem,
    IdiomItem,
    SyntaxSegment,
    TextSpan,
)
from app.translator import is_clause_or_sentence_selection, is_primarily_english
from app.ui.icons import create_copy_icon, create_speaker_icon, create_stop_icon
from app.ui.syntax_view import SyntaxDiagramCanvas

_NAV_KEYS = {
    Qt.Key.Key_Up,
    Qt.Key.Key_Down,
    Qt.Key.Key_PageUp,
    Qt.Key.Key_PageDown,
    Qt.Key.Key_Home,
    Qt.Key.Key_End,
}


class SmartAutoScrollController(QObject):
    """Auto-scrolls a QTextEdit during streaming until the user manually scrolls.

    Default mode is auto-scroll (tracks newly streamed text). As soon as the user
    manually interacts with the scrollbar, mouse wheel, or navigation keys, it enters
    manual mode and stops auto-scrolling for the remainder of the current stream.
    """

    def __init__(self, text_edit: QTextEdit, parent=None) -> None:
        super().__init__(parent or text_edit)
        self._text_edit = text_edit
        self._scrollbar = text_edit.verticalScrollBar()
        self._auto_scroll = True
        self._programmatic_scroll = False

        self._scrollbar.sliderPressed.connect(self._on_manual_interaction)
        self._scrollbar.actionTriggered.connect(self._on_scrollbar_action)
        self._text_edit.installEventFilter(self)
        self._text_edit.viewport().installEventFilter(self)

    @property
    def is_auto_scroll(self) -> bool:
        return self._auto_scroll

    def reset(self) -> None:
        """Return to default auto-scroll mode for a new streaming session."""
        self._auto_scroll = True

    def append_token(self, token: str) -> None:
        """Append streamed text without disturbing user selection or manual scroll position."""
        saved_value = self._scrollbar.value()

        cursor = QTextCursor(self._text_edit.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(token)

        if self._auto_scroll:
            self._set_scroll_value(self._scrollbar.maximum())
        elif not self._scrollbar.isSliderDown() and self._scrollbar.value() != saved_value:
            self._set_scroll_value(saved_value)

    def _enter_manual_mode(self) -> None:
        if not self._programmatic_scroll:
            self._auto_scroll = False

    def _on_manual_interaction(self) -> None:
        self._enter_manual_mode()

    def _on_scrollbar_action(self, _action: int) -> None:
        self._enter_manual_mode()

    def _set_scroll_value(self, value: int) -> None:
        self._programmatic_scroll = True
        try:
            self._scrollbar.setValue(value)
        finally:
            self._programmatic_scroll = False

    def eventFilter(self, watched, event: QEvent) -> bool:
        etype = event.type()
        if etype == QEvent.Type.Wheel:
            self._enter_manual_mode()
        elif etype == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            if event.key() in _NAV_KEYS:
                self._enter_manual_mode()
        return super().eventFilter(watched, event)


class SelectableOutputEdit(QTextEdit):
    """QTextEdit supporting English sub-selection AI analysis and underlined word/phrase lookup."""

    selection_text_changed = Signal(str)
    analyze_requested = Signal(str)
    # Emits (snippet, kind: "word"|"phrase", global_bottom_right: QPoint)
    offline_lookup_requested = Signal(str, str, QPoint)

    def __init__(self, parent=None, read_only: bool = True) -> None:
        super().__init__(parent)
        self.setReadOnly(read_only)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)

        self._auto_scroll = SmartAutoScrollController(self, self)
        self._spans: list[TextSpan] = []
        self._hovered_span: TextSpan | None = None
        self._press_pos: QPoint | None = None
        self._ai_analysis_enabled = True
        self._show_ai_analysis_menu = True
        self._offline_lookup_enabled = True
        self._applying_spans = False
        self._has_applied_formatting = False
        self._span_block_bg: QColor | None = QColor("#F3F7FD")

        self.selectionChanged.connect(self._on_selection_changed)

    def set_analysis_menu_visible(self, visible: bool) -> None:
        self._show_ai_analysis_menu = bool(visible)

    def set_span_block_background(self, color: QColor | str | None) -> None:
        """Override or disable (None) the paragraph tint applied alongside word/phrase underlines."""
        if color is None:
            self._span_block_bg = None
        elif isinstance(color, QColor):
            self._span_block_bg = color
        else:
            self._span_block_bg = QColor(color)

    def set_ai_analysis_enabled(self, enabled: bool) -> None:
        self._ai_analysis_enabled = bool(enabled)

    def set_offline_lookup_enabled(self, enabled: bool) -> None:
        self._offline_lookup_enabled = bool(enabled)
        if not enabled:
            self.clear_phrase_spans()

    def reset_stream_scroll(self) -> None:
        self._auto_scroll.reset()

    def append_stream_token(self, token: str) -> None:
        self._auto_scroll.append_token(token)

    def clear_phrase_spans(self) -> None:
        self._spans = []
        self._hovered_span = None
        self.setExtraSelections([])
        self.viewport().setCursor(Qt.CursorShape.IBeamCursor)

        if self._has_applied_formatting:
            self._has_applied_formatting = False
            if self.toPlainText():
                saved_scroll = self.verticalScrollBar().value()
                saved_cursor = self.textCursor()
                prev_blocked = self.blockSignals(True)
                self._applying_spans = True
                try:
                    doc = self.document()
                    c = QTextCursor(doc)
                    c.select(QTextCursor.SelectionType.Document)

                    block_fmt = QTextBlockFormat()
                    block_fmt.setBackground(Qt.BrushStyle.NoBrush)
                    block_fmt.setLineHeight(100, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
                    c.mergeBlockFormat(block_fmt)

                    char_fmt = QTextCharFormat()
                    char_fmt.setFontUnderline(False)
                    char_fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.NoUnderline)
                    c.mergeCharFormat(char_fmt)
                    self.setTextCursor(saved_cursor)
                finally:
                    self._applying_spans = False
                    self.blockSignals(prev_blocked)
                self.verticalScrollBar().setValue(saved_scroll)

    def apply_phrase_spans(self, spans: list[TextSpan]) -> None:
        """Render unified sentence tint + distinct underlines for words and true contextual phrases."""
        self.clear_phrase_spans()
        if not self._offline_lookup_enabled or not spans:
            return

        doc = self.document()
        plain = self.toPlainText()
        if not plain:
            return

        valid_spans = [sp for sp in spans if 0 <= sp.start < sp.end <= len(plain)]
        if not valid_spans:
            return

        self._spans = valid_spans
        saved_scroll = self.verticalScrollBar().value()
        saved_cursor = self.textCursor()
        prev_blocked = self.blockSignals(True)
        self._applying_spans = True
        try:
            # Subtle unified sentence background tint (transparent when disabled for colored chat bubbles)
            block_cursor = QTextCursor(doc)
            block_cursor.select(QTextCursor.SelectionType.Document)
            block_fmt = QTextBlockFormat()
            if self._span_block_bg is not None:
                block_fmt.setBackground(self._span_block_bg)
            else:
                block_fmt.setBackground(Qt.BrushStyle.NoBrush)
            block_fmt.setLineHeight(138, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
            block_cursor.mergeBlockFormat(block_fmt)

            # Reset base character underline across document so spaces/punctuation stay clean separators
            reset_fmt = QTextCharFormat()
            reset_fmt.setFontUnderline(False)
            reset_fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.NoUnderline)
            block_cursor.mergeCharFormat(reset_fmt)

            # Phrase: solid indigo-blue underline; Word: dotted slate-blue underline
            phrase_fmt = QTextCharFormat()
            phrase_fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.SingleUnderline)
            phrase_fmt.setUnderlineColor(QColor("#2563EB"))

            word_fmt = QTextCharFormat()
            word_fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.DotLine)
            word_fmt.setUnderlineColor(QColor("#64748B"))

            for sp in valid_spans:
                c = QTextCursor(doc)
                c.setPosition(sp.start)
                c.setPosition(sp.end, QTextCursor.MoveMode.KeepAnchor)
                c.mergeCharFormat(phrase_fmt if sp.kind == "phrase" else word_fmt)

            self._has_applied_formatting = True
            self.setTextCursor(saved_cursor)
        finally:
            self._applying_spans = False
            self.blockSignals(prev_blocked)

        self.verticalScrollBar().setValue(saved_scroll)

    def _find_span_at_pos(self, viewport_pos: QPoint) -> TextSpan | None:
        if not self._spans or not self._offline_lookup_enabled:
            return None
        cursor = self.cursorForPosition(viewport_pos)
        char_pos = cursor.position()

        # Ensure the mouse is actually over the character rect rather than far right margin whitespace
        rect = self.cursorRect(cursor)
        if abs(viewport_pos.y() - rect.center().y()) > max(16, rect.height()):
            return None

        for sp in self._spans:
            if sp.start <= char_pos < sp.end:
                return sp
            if char_pos == sp.end and char_pos > sp.start:
                # Clicking right on the trailing half of the last character
                prev_cursor = QTextCursor(self.document())
                prev_cursor.setPosition(sp.end - 1)
                prev_rect = self.cursorRect(prev_cursor)
                if prev_rect.left() <= viewport_pos.x() <= prev_rect.right() + 12:
                    return sp
        return None

    def _span_bottom_right_global(self, span: TextSpan) -> QPoint:
        cursor = QTextCursor(self.document())
        cursor.setPosition(span.end)
        rect = self.cursorRect(cursor)
        return self.viewport().mapToGlobal(rect.bottomRight())

    def _update_hover_highlight(self, span: TextSpan | None) -> None:
        if span == self._hovered_span:
            return
        self._hovered_span = span
        if span is None:
            self.setExtraSelections([])
            self.viewport().setCursor(Qt.CursorShape.IBeamCursor)
            return

        sel = QTextEdit.ExtraSelection()
        c = QTextCursor(self.document())
        c.setPosition(span.start)
        c.setPosition(span.end, QTextCursor.MoveMode.KeepAnchor)
        sel.cursor = c
        fmt = QTextCharFormat()
        fmt.setBackground(QColor("#DBEAFE" if span.kind == "phrase" else "#E2E8F0"))
        sel.format = fmt
        self.setExtraSelections([sel])
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not (event.buttons() & Qt.MouseButton.LeftButton):
            span = self._find_span_at_pos(event.position().toPoint())
            self._update_hover_highlight(span)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._update_hover_highlight(None)
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_pos = event.position().toPoint()
        else:
            self._press_pos = None
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._press_pos is not None
            and self._offline_lookup_enabled
            and self._spans
        ):
            rel = event.position().toPoint()
            dist = (rel - self._press_pos).manhattanLength()
            self._press_pos = None
            # Pure click (not drag-selection): pop up offline word/phrase lookup
            if dist <= 5 and not self.textCursor().hasSelection():
                span = self._find_span_at_pos(rel)
                if span is not None:
                    anchor = self._span_bottom_right_global(span)
                    self.offline_lookup_requested.emit(span.text, span.kind, anchor)
                    return
        self._press_pos = None

    def selected_clean_text(self) -> str:
        raw = self.textCursor().selectedText()
        if not raw:
            return ""
        return raw.replace("\u2029", "\n").strip()

    def _on_selection_changed(self) -> None:
        self.selection_text_changed.emit(self.selected_clean_text())

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        menu = self.createStandardContextMenu()
        selected = self.selected_clean_text()
        full_text = self.toPlainText().strip()

        # Core principle: analysis & word/phrase lookup apply strictly to English content
        has_english_content = bool(full_text and is_primarily_english(full_text))
        if has_english_content and (selected or full_text):
            first_action = menu.actions()[0] if menu.actions() else None
            inserted: list = []

            if selected and is_primarily_english(selected):
                preview = " ".join(selected.split())
                if len(preview) > 22:
                    preview = preview[:22] + "…"

                # Sentence / clause selection -> AI sentence grammar analysis
                if is_clause_or_sentence_selection(selected):
                    if self._show_ai_analysis_menu:
                        ai_label = (
                            f"✨ AI 句段解析「{preview}」"
                            if self._ai_analysis_enabled
                            else "✨ AI 句段解析（方案 A 不可用）"
                        )
                        ai_action = menu.addAction(ai_label)
                        ai_action.setEnabled(self._ai_analysis_enabled)
                        if self._ai_analysis_enabled:
                            ai_action.triggered.connect(lambda _c=False, t=selected: self.analyze_requested.emit(t))
                        inserted.append(ai_action)
                else:
                    # Short word / phrase selection -> offline dictionary lookup + optional whole-sentence analysis
                    kind = "phrase" if " " in selected else "word"
                    lookup_label = (
                        f"📖 离线词典查词「{preview}」"
                        if self._offline_lookup_enabled
                        else "📖 离线查词（方案 A 模式下不可用）"
                    )
                    lookup_action = menu.addAction(lookup_label)
                    lookup_action.setEnabled(self._offline_lookup_enabled)
                    if self._offline_lookup_enabled:
                        anchor = event.globalPos()
                        lookup_action.triggered.connect(
                            lambda _c=False, t=selected, k=kind, a=anchor: self.offline_lookup_requested.emit(t, k, a)
                        )
                    inserted.append(lookup_action)

                    if full_text and self._show_ai_analysis_menu:
                        whole_label = (
                            "✨ AI 句段解析整段英文"
                            if self._ai_analysis_enabled
                            else "✨ AI 句段解析（方案 A 不可用）"
                        )
                        whole_action = menu.addAction(whole_label)
                        whole_action.setEnabled(self._ai_analysis_enabled)
                        if self._ai_analysis_enabled:
                            whole_action.triggered.connect(lambda _c=False, t=full_text: self.analyze_requested.emit(t))
                        inserted.append(whole_action)
            elif self._show_ai_analysis_menu:
                ai_label = (
                    "✨ AI 句段解析整段英文"
                    if self._ai_analysis_enabled
                    else "✨ AI 句段解析（方案 A 不可用）"
                )
                ai_action = menu.addAction(ai_label)
                ai_action.setEnabled(self._ai_analysis_enabled)
                if self._ai_analysis_enabled:
                    ai_action.triggered.connect(lambda _c=False, t=full_text: self.analyze_requested.emit(t))
                inserted.append(ai_action)

            if first_action is not None and inserted:
                for act in inserted:
                    menu.removeAction(act)
                    menu.insertAction(first_action, act)
                menu.insertSeparator(first_action)

        menu.exec(event.globalPos())


class AnalysisDrawer(QWidget):
    """Expandable visual syntax-diagram drawer showing colored syntactic underlines & concise notes."""

    collapsed = Signal()
    speak_requested = Signal(str)
    idiom_speak_requested = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("AnalysisDrawer")
        self._copyable_summary = ""
        self._current_english_text = ""
        self._current_segments: list[SyntaxSegment] = []
        self._current_complex: list[ComplexSentenceItem] = []
        self._current_idioms: list[IdiomItem] = []
        self._build_ui()
        self.hide()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(6)

        header = QHBoxLayout()
        header.setSpacing(6)

        self._title_label = QLabel("✨ AI 句段结构标注", self)
        self._title_label.setObjectName("AnalysisTitle")
        header.addWidget(self._title_label)

        self._target_chip = QLabel("", self)
        self._target_chip.setObjectName("AnalysisChip")
        header.addWidget(self._target_chip, 1)

        self._speak_btn = QPushButton(" 朗读", self)
        self._speak_btn.setObjectName("AnalysisMiniBtn")
        self._speak_btn.setIcon(create_speaker_icon(12, "#2563EB"))
        self._speak_btn.setIconSize(QSize(12, 12))
        self._speak_btn.setToolTip("美语朗读当前英文句段（Kokoro-82M 离线）")
        self._speak_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._speak_btn.setEnabled(False)
        self._speak_btn.clicked.connect(self._on_speak_clicked)
        header.addWidget(self._speak_btn)

        self._copy_btn = QPushButton(" 复制", self)
        self._copy_btn.setObjectName("AnalysisMiniBtn")
        self._copy_btn.setIcon(create_copy_icon(12, "#2563EB"))
        self._copy_btn.setIconSize(QSize(12, 12))
        self._copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._copy_btn.setEnabled(False)
        self._copy_btn.clicked.connect(self._copy_analysis)
        header.addWidget(self._copy_btn)

        self._collapse_btn = QPushButton("收起", self)
        self._collapse_btn.setObjectName("AnalysisMiniBtn")
        self._collapse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._collapse_btn.clicked.connect(self.collapse)
        header.addWidget(self._collapse_btn)

        root.addLayout(header)

        # Compact color legend bar
        self._legend_row = QHBoxLayout()
        self._legend_row.setContentsMargins(2, 0, 2, 0)
        self._legend_row.setSpacing(8)
        self._legend_widget = QWidget(self)
        self._legend_widget.setLayout(self._legend_row)
        self._legend_widget.hide()
        root.addWidget(self._legend_widget)

        # Scrollable container holding the visual diagram + concise grammar notes
        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; }")
        self._scroll.setMinimumHeight(125)

        scroll_body = QWidget()
        scroll_body.setObjectName("AnalysisScrollBody")
        scroll_body.setStyleSheet("QWidget#AnalysisScrollBody { background: transparent; }")
        body_layout = QVBoxLayout(scroll_body)
        body_layout.setContentsMargins(0, 2, 4, 4)
        body_layout.setSpacing(8)

        self._status_label = QLabel("正在分析英文句段语法结构…", scroll_body)
        self._status_label.setWordWrap(True)
        self._status_label.setStyleSheet("color: #64748B; font-size: 12.5px; padding: 8px 4px;")
        body_layout.addWidget(self._status_label)

        self._canvas = SyntaxDiagramCanvas(scroll_body)
        self._canvas.hide()
        body_layout.addWidget(self._canvas)

        # Dedicated Long/Complex Sentence Deep Breakdown card (indigo-tinted, hidden when none present)
        self._complex_box = QFrame(scroll_body)
        self._complex_box.setStyleSheet(
            "QFrame { background-color: #EEF2FF; border: 1px solid #C7D2FE; border-radius: 8px; }"
        )
        complex_layout = QVBoxLayout(self._complex_box)
        complex_layout.setContentsMargins(10, 8, 10, 8)
        complex_layout.setSpacing(4)

        complex_title = QLabel("🧩 长难句深度拆解", self._complex_box)
        complex_title.setStyleSheet(
            "color: #3730A3; font-size: 12px; font-weight: 700; border: none; background: transparent;"
        )
        complex_layout.addWidget(complex_title)

        self._complex_label = QLabel("", self._complex_box)
        self._complex_label.setWordWrap(True)
        self._complex_label.setTextFormat(Qt.TextFormat.RichText)
        self._complex_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self._complex_label.setOpenExternalLinks(False)
        self._complex_label.linkActivated.connect(self._on_complex_link_clicked)
        self._complex_label.setStyleSheet(
            "color: #1E293B; font-size: 12px; border: none; background: transparent;"
        )
        complex_layout.addWidget(self._complex_label)
        self._complex_box.hide()
        body_layout.addWidget(self._complex_box)

        # Dedicated Native Idioms / Colloquial Expressions card (hidden when none present)
        self._idioms_box = QFrame(scroll_body)
        self._idioms_box.setStyleSheet(
            "QFrame { background-color: #FFFBEB; border: 1px solid #FDE68A; border-radius: 8px; }"
        )
        idioms_layout = QVBoxLayout(self._idioms_box)
        idioms_layout.setContentsMargins(10, 8, 10, 8)
        idioms_layout.setSpacing(4)

        idioms_title = QLabel("💡 地道习语 / 常用表达", self._idioms_box)
        idioms_title.setStyleSheet(
            "color: #B45309; font-size: 12px; font-weight: 700; border: none; background: transparent;"
        )
        idioms_layout.addWidget(idioms_title)

        self._idioms_label = QLabel("", self._idioms_box)
        self._idioms_label.setWordWrap(True)
        self._idioms_label.setTextFormat(Qt.TextFormat.RichText)
        self._idioms_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self._idioms_label.setOpenExternalLinks(False)
        self._idioms_label.linkActivated.connect(self._on_idiom_link_clicked)
        self._idioms_label.setStyleSheet(
            "color: #1E293B; font-size: 12px; border: none; background: transparent;"
        )
        idioms_layout.addWidget(self._idioms_label)
        self._idioms_box.hide()
        body_layout.addWidget(self._idioms_box)

        self._notes_divider = QFrame(scroll_body)
        self._notes_divider.setFrameShape(QFrame.Shape.HLine)
        self._notes_divider.setStyleSheet("background-color: #DBEAFE; max-height: 1px; border: none;")
        self._notes_divider.hide()
        body_layout.addWidget(self._notes_divider)

        self._notes_label = QLabel("", scroll_body)
        self._notes_label.setWordWrap(True)
        self._notes_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._notes_label.setStyleSheet(
            "color: #334155; font-size: 12px; line-height: 1.5; padding: 2px 6px;"
        )
        self._notes_label.hide()
        body_layout.addWidget(self._notes_label)

        body_layout.addStretch(1)
        self._scroll.setWidget(scroll_body)
        root.addWidget(self._scroll, 1)

    def _rebuild_legend(self, segments: list[SyntaxSegment]) -> None:
        while self._legend_row.count():
            item = self._legend_row.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        seen: list[tuple[str, str]] = []
        seen_roles: set[str] = set()
        for seg in segments:
            if seg.role not in seen_roles:
                seen_roles.add(seg.role)
                seen.append((seg.role, seg.color))

        if not seen:
            self._legend_widget.hide()
            return

        for role, color in seen[:7]:
            chip = QLabel(f"━ {role}", self._legend_widget)
            chip.setStyleSheet(f"color: {color}; font-size: 11px; font-weight: 600;")
            self._legend_row.addWidget(chip)
        self._legend_row.addStretch(1)
        self._legend_widget.show()

    def start_loading(self, target_text: str) -> None:
        preview = " ".join(target_text.split())
        if len(preview) > 28:
            preview = preview[:28] + "…"
        self._target_chip.setText(f"「{preview}」")
        self._target_chip.setToolTip(target_text)
        self._title_label.setText("✨ 正在标注句段结构…")
        self._speak_btn.setEnabled(False)
        self.set_speaking_state("idle")
        self._copy_btn.setEnabled(False)
        self._copyable_summary = ""
        self._current_english_text = ""
        self._current_segments = []
        self._current_complex = []
        self._current_idioms = []
        self._legend_widget.hide()
        self._canvas.clear_data()
        self._canvas.hide()
        self._complex_box.hide()
        self._idioms_box.hide()
        self._notes_divider.hide()
        self._notes_label.hide()
        self._status_label.setStyleSheet("color: #64748B; font-size: 12.5px; padding: 8px 4px;")
        self._status_label.setText("正在解析英文句法结构…")
        self._status_label.show()
        self.show()

    def _rebuild_copyable_summary(
        self,
        english_text: str,
        segments: list[SyntaxSegment],
        complex_sentences: list[ComplexSentenceItem],
        idioms: list[IdiomItem],
        notes: list[str],
    ) -> None:
        lines = [english_text] if english_text else []
        if segments:
            lines.append("结构：" + " ｜ ".join(f"[{s.role}] {s.text}" for s in segments))
        if complex_sentences:
            lines.append("长难句深度拆解：")
            for item in complex_sentences:
                if item.sentence:
                    lines.append(f"▸ {item.sentence}")
                if item.skeleton:
                    lines.append(f"  主干：{item.skeleton}")
                for layer in item.layers:
                    lines.append(f"  ↳ {layer}")
                for kp in item.key_points:
                    lines.append(f"  ★ {kp}")
        if idioms:
            lines.append("地道习语 / 常用表达：")
            for item in idioms:
                detail = f"（{item.usage}）" if item.usage else ""
                meaning_part = f"：{item.meaning}" if item.meaning else ""
                lines.append(f"• {item.expr}{meaning_part}{detail}")
        if notes:
            lines.extend(f"• {n}" for n in notes)
        self._copyable_summary = "\n".join(lines)
        self._copy_btn.setEnabled(bool(self._copyable_summary))

    def show_syntax_immediate(self, english_text: str, segments: list[SyntaxSegment]) -> None:
        """Phase 1: Immediately render accurate local spaCy colored underlines while AI enriches."""
        self._current_english_text = english_text
        self._current_segments = list(segments)
        self._current_complex = []
        self._current_idioms = []
        self._title_label.setText("✨ 句段结构标注")
        self._status_label.hide()

        self._rebuild_legend(segments)
        self._canvas.set_syntax_data(english_text, segments)
        self._canvas.show()

        self._complex_label.clear()
        self._complex_box.hide()
        self._idioms_label.clear()
        self._idioms_box.hide()
        self._notes_divider.show()
        self._notes_label.setStyleSheet("color: #64748B; font-size: 11.5px; padding: 2px 6px;")
        self._notes_label.setText("⏳ 正在通过大模型生成长难句深度拆解与地道习语…")
        self._notes_label.show()

        self._rebuild_copyable_summary(english_text, segments, [], [], [])
        self._speak_btn.setEnabled(bool(english_text.strip()))
        self._scroll.verticalScrollBar().setValue(0)

    def apply_enrichment(
        self,
        complex_sentences: list[ComplexSentenceItem],
        idioms: list[IdiomItem],
        notes: list[str],
        error_note: str = "",
    ) -> None:
        """Phase 2: Append AI long-sentence breakdowns, native idioms & concise grammar notes below diagram."""
        self._current_complex = list(complex_sentences)
        if complex_sentences:
            c_blocks: list[str] = []
            for idx, item in enumerate(complex_sentences):
                top_margin = "0px" if idx == 0 else "8px"
                border_top = "" if idx == 0 else "border-top: 1px dashed #C7D2FE; padding-top: 7px;"
                parts = [f"<div style='margin-top:{top_margin}; {border_top} line-height:1.48;'>"]
                if item.sentence:
                    sent_html = html.escape(item.sentence)
                    parts.append(
                        f"<div style='color:#312E81; font-weight:700; margin-bottom:2px;'>"
                        f"{sent_html} "
                        f"<a href='speak_complex:{idx}' style='color:#2563EB; text-decoration:none; font-size:11px; font-weight:500;'>[🔊朗读]</a>"
                        f"</div>"
                    )
                if item.skeleton:
                    parts.append(
                        f"<div><span style='color:#4338CA; font-weight:700;'>主干：</span>"
                        f"<span style='color:#0F172A;'>{html.escape(item.skeleton)}</span></div>"
                    )
                for layer in item.layers:
                    parts.append(
                        f"<div style='color:#334155; padding-left:6px;'>↳ {html.escape(layer)}</div>"
                    )
                for kp in item.key_points:
                    parts.append(
                        f"<div style='color:#4F46E5; font-size:11.5px; padding-left:6px;'>★ {html.escape(kp)}</div>"
                    )
                parts.append("</div>")
                c_blocks.append("".join(parts))
            self._complex_label.setText("".join(c_blocks))
            self._complex_box.show()
        else:
            self._complex_label.clear()
            self._complex_box.hide()

        self._current_idioms = list(idioms)
        if idioms:
            blocks: list[str] = []
            for idx, item in enumerate(idioms):
                expr_html = html.escape(item.expr)
                meaning_html = html.escape(item.meaning)
                usage_html = html.escape(item.usage)
                line = (
                    f"<div style='margin-top:4px; line-height:1.45;'>"
                    f"<span style='color:#92400E; font-weight:700;'>{expr_html}</span>"
                    f" <a href='speak:{idx}' style='color:#2563EB; text-decoration:none; font-size:11px;'>[🔊朗读]</a>"
                )
                if meaning_html:
                    line += f"<span style='color:#1E293B;'> ：{meaning_html}</span>"
                if usage_html:
                    line += f"<br/><span style='color:#64748B; font-size:11.5px;'>　↳ {usage_html}</span>"
                line += "</div>"
                blocks.append(line)
            self._idioms_label.setText("".join(blocks))
            self._idioms_box.show()
        else:
            self._idioms_label.clear()
            self._idioms_box.hide()

        if notes:
            self._notes_label.setStyleSheet(
                "color: #334155; font-size: 12px; line-height: 1.5; padding: 2px 6px;"
            )
            self._notes_label.setText("\n".join(f"• {n}" for n in notes))
            self._notes_divider.show()
            self._notes_label.show()
        elif error_note:
            self._notes_label.setStyleSheet("color: #64748B; font-size: 11.5px; padding: 2px 6px;")
            self._notes_label.setText(f"ℹ️ {error_note}")
            self._notes_divider.show()
            self._notes_label.show()
        else:
            self._notes_divider.hide()
            self._notes_label.hide()

        self._rebuild_copyable_summary(
            self._current_english_text,
            self._current_segments,
            complex_sentences,
            idioms,
            notes,
        )

    def show_structured_result(
        self,
        english_text: str,
        segments: list[SyntaxSegment],
        idioms: list[IdiomItem],
        notes: list[str],
    ) -> None:
        self._current_english_text = english_text
        self._current_segments = list(segments)
        self._title_label.setText("✨ 句段结构标注")
        self._status_label.hide()

        self._rebuild_legend(segments)
        self._canvas.set_syntax_data(english_text, segments)
        self._canvas.show()
        self._speak_btn.setEnabled(bool(english_text.strip()))
        self.apply_enrichment([], idioms, notes)
        self._scroll.verticalScrollBar().setValue(0)

    def set_speaking_state(self, state: str) -> None:
        if state == "loading":
            self._speak_btn.setIcon(create_speaker_icon(12, "#94A3B8"))
            self._speak_btn.setText(" 合成中…")
        elif state == "playing":
            self._speak_btn.setIcon(create_stop_icon(11, "#DC2626"))
            self._speak_btn.setText(" 停止")
        else:
            self._speak_btn.setIcon(create_speaker_icon(12, "#2563EB"))
            self._speak_btn.setText(" 朗读")

    def _on_speak_clicked(self) -> None:
        if self._current_english_text.strip():
            self.speak_requested.emit(self._current_english_text.strip())

    def _on_complex_link_clicked(self, link: str) -> None:
        if not link.startswith("speak_complex:"):
            return
        try:
            idx = int(link.split(":", 1)[1])
            if 0 <= idx < len(self._current_complex):
                sent = self._current_complex[idx].sentence.strip()
                if sent:
                    self.idiom_speak_requested.emit(sent)
        except ValueError:
            pass

    def _on_idiom_link_clicked(self, link: str) -> None:
        if not link.startswith("speak:"):
            return
        try:
            idx = int(link.split(":", 1)[1])
            if 0 <= idx < len(self._current_idioms):
                expr = self._current_idioms[idx].expr.replace("...", " ").strip()
                if expr:
                    self.idiom_speak_requested.emit(expr)
        except ValueError:
            pass

    def show_error(self, message: str) -> None:
        self._title_label.setText("句段解析失败")
        self._speak_btn.setEnabled(False)
        self.set_speaking_state("idle")
        self._copy_btn.setEnabled(False)
        self._legend_widget.hide()
        self._canvas.hide()
        self._complex_box.hide()
        self._idioms_box.hide()
        self._notes_divider.hide()
        self._notes_label.hide()
        self._status_label.setStyleSheet("color: #DC2626; font-size: 12.5px; padding: 8px 4px;")
        self._status_label.setText(message)
        self._status_label.show()

    def collapse(self) -> None:
        if self.isVisible():
            self.hide()
            self.collapsed.emit()

    def reset(self) -> None:
        self._copyable_summary = ""
        self._current_english_text = ""
        self._current_segments = []
        self._current_complex = []
        self._current_idioms = []
        self._speak_btn.setEnabled(False)
        self.set_speaking_state("idle")
        self._copy_btn.setEnabled(False)
        self._legend_widget.hide()
        self._canvas.clear_data()
        self._canvas.hide()
        self._complex_label.clear()
        self._complex_box.hide()
        self._idioms_label.clear()
        self._idioms_box.hide()
        self._notes_divider.hide()
        self._notes_label.hide()
        self.hide()

    def _copy_analysis(self) -> None:
        if not self._copyable_summary:
            return
        try:
            pyperclip.copy(self._copyable_summary)
            self._copy_btn.setText(" 已复制")
            QTimer.singleShot(1400, self._reset_copy_text)
        except Exception:
            pass

    def _reset_copy_text(self) -> None:
        try:
            self._copy_btn.setText(" 复制")
        except RuntimeError:
            pass
