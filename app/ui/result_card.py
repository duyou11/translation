"""Floating card that streams translation results, supports resizing and AI analysis."""

from __future__ import annotations

import pyperclip
from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent, QMouseEvent, QResizeEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.translator import is_clause_or_sentence_selection, is_primarily_english
from app.ui.icons import create_app_icon, create_copy_icon, create_speaker_icon, create_stop_icon
from app.ui.output_edit import AnalysisDrawer, SelectableOutputEdit
from app.ui.styles import RESULT_CARD_QSS, apply_drop_shadow, clamp_point_to_screen


class FloatingResultCard(QWidget):
    """Frameless top-most card displaying full source & translated result, edge-resizable, with English-focused AI analysis."""

    closed = Signal()
    open_settings_requested = Signal()
    # Emits (selected_snippet, full_translation, source_text)
    analysis_requested = Signal(str, str, str)
    analysis_cancelled = Signal()
    # Emits (snippet, kind, full_translation, source_text, global_bottom_right)
    offline_lookup_requested = Signal(str, str, str, str, QPoint)
    speak_requested = Signal(str)
    analysis_speak_requested = Signal(str)
    idiom_speak_requested = Signal(str)

    _OUTER_RESIZE_MARGIN = 7
    _INNER_RESIZE_MARGIN = 8
    _CORNER_EXTRA_MARGIN = 6

    def __init__(self, source_text: str, parent=None) -> None:
        super().__init__(parent)
        self._source_text = source_text.strip()
        self._drag_offset: QPoint | None = None
        self._resize_edges: Qt.Edge = Qt.Edge(0)
        self._resize_start_global: QPoint | None = None
        self._resize_start_geo: QRect | None = None
        self._user_resized = False
        self._has_result = False
        self._is_streaming = False
        self._selected_snippet = ""
        self._effective_mode = "ai"
        self._is_fallback = False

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
        self.setStyleSheet(RESULT_CARD_QSS)
        self.setMinimumSize(340, 235)
        self.setMaximumSize(1280, 960)
        self.resize(450, 295)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)

        self._container = QWidget(self)
        self._container.setObjectName("ResultCardContainer")
        self._container.setMouseTracking(True)
        self._container.installEventFilter(self)
        apply_drop_shadow(self._container, blur_radius=24, offset_y=6, alpha=50)
        outer.addWidget(self._container)

        card_layout = QVBoxLayout(self._container)
        card_layout.setContentsMargins(14, 10, 14, 12)
        card_layout.setSpacing(6)

        # Header
        header = QHBoxLayout()
        header.setSpacing(6)

        icon_label = QLabel(self._container)
        icon_label.setPixmap(create_app_icon(18).pixmap(QSize(18, 18)))
        header.addWidget(icon_label)

        self._title_label = QLabel("地道美语翻译", self._container)
        self._title_label.setObjectName("CardTitle")
        header.addWidget(self._title_label)

        self._mode_badge = QLabel("", self._container)
        self._mode_badge.setObjectName("CardModeBadge")
        self._mode_badge.hide()
        header.addWidget(self._mode_badge)
        header.addStretch(1)

        self._analyze_header_btn = QPushButton("✨ 句段解析", self._container)
        self._analyze_header_btn.setObjectName("CardAnalyzeBtn")
        self._analyze_header_btn.setToolTip("解析英文句段的语法结构与地道习语（单词/词组请单击英文下划线查词）")
        self._analyze_header_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._analyze_header_btn.setEnabled(False)
        self._analyze_header_btn.clicked.connect(self._trigger_header_analysis)
        header.addWidget(self._analyze_header_btn)

        self._speak_btn = QPushButton(" 朗读", self._container)
        self._speak_btn.setObjectName("CardActionBtn")
        self._speak_btn.setIcon(create_speaker_icon(13, "#2563EB"))
        self._speak_btn.setIconSize(QSize(13, 13))
        self._speak_btn.setToolTip("美语朗读英文内容（Kokoro-82M 离线）")
        self._speak_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._speak_btn.setEnabled(False)
        self._speak_btn.clicked.connect(self._trigger_speak)
        header.addWidget(self._speak_btn)

        self._copy_btn = QPushButton(" 复制", self._container)
        self._copy_btn.setObjectName("CardActionBtn")
        self._copy_btn.setIcon(create_copy_icon(13))
        self._copy_btn.setIconSize(QSize(13, 13))
        self._copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._copy_btn.setEnabled(False)
        self._copy_btn.clicked.connect(self._copy_result)
        header.addWidget(self._copy_btn)

        self._close_btn = QPushButton("×", self._container)
        self._close_btn.setObjectName("CardCloseBtn")
        self._close_btn.setFixedSize(24, 24)
        self._close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._close_btn.clicked.connect(self.close)
        header.addWidget(self._close_btn)

        card_layout.addLayout(header)

        # Full formal source content (supports underlines, click lookup & AI analysis when source is English)
        self._source_section_label = QLabel("原文", self._container)
        self._source_section_label.setObjectName("CardSectionLabel")
        card_layout.addWidget(self._source_section_label)

        self._source_view = SelectableOutputEdit(self._container)
        self._source_view.setObjectName("CardSource")
        self._source_view.setPlainText(self._source_text)
        self._source_view.setMinimumHeight(46)
        self._source_view.set_ai_analysis_enabled(False)
        self._source_view.set_offline_lookup_enabled(False)
        self._source_view.selection_text_changed.connect(self._on_source_selection_changed)
        self._source_view.analyze_requested.connect(self._emit_analysis_request)
        self._source_view.offline_lookup_requested.connect(self._on_editor_offline_lookup)
        card_layout.addWidget(self._source_view, 1)

        # Streaming translation output (supports underlines, click lookup & AI analysis when output is English)
        self._output_section_label = QLabel("译文", self._container)
        self._output_section_label.setObjectName("CardSectionLabel")
        card_layout.addWidget(self._output_section_label)

        self._output = SelectableOutputEdit(self._container)
        self._output.setObjectName("CardOutput")
        self._output.setPlaceholderText("正在翻译…")
        self._output.setMinimumHeight(64)
        self._output.selection_text_changed.connect(self._on_output_selection_changed)
        self._output.analyze_requested.connect(self._emit_analysis_request)
        self._output.offline_lookup_requested.connect(self._on_editor_offline_lookup)
        card_layout.addWidget(self._output, 1)

        # Compact bottom hint bar for offline word/phrase lookup status
        lookup_bar = QHBoxLayout()
        lookup_bar.setContentsMargins(0, 0, 0, 0)
        self._lookup_chip = QLabel("", self._container)
        self._lookup_chip.setObjectName("CardLookupChip")
        self._lookup_chip.setProperty("disabled_state", False)
        self._lookup_chip.hide()
        lookup_bar.addWidget(self._lookup_chip)
        lookup_bar.addStretch(1)
        card_layout.addLayout(lookup_bar)

        # Instant selection action pill (appears automatically when user highlights an English sentence/clause)
        self._selection_pill = QPushButton(self._container)
        self._selection_pill.setObjectName("AnalyzePillBtn")
        self._selection_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self._selection_pill.clicked.connect(self._on_selection_pill_clicked)
        self._selection_pill.hide()
        card_layout.addWidget(self._selection_pill)

        # Expandable AI analysis drawer
        self._analysis_drawer = AnalysisDrawer(self._container)
        self._analysis_drawer.collapsed.connect(self._on_analysis_collapsed)
        self._analysis_drawer.speak_requested.connect(self.analysis_speak_requested.emit)
        self._analysis_drawer.idiom_speak_requested.connect(self.idiom_speak_requested.emit)
        card_layout.addWidget(self._analysis_drawer, 2)

        # Optional quick settings action (shown only on missing API key)
        self._settings_btn = QPushButton("前往设置配置 API Key", self._container)
        self._settings_btn.setObjectName("CardActionBtn")
        self._settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._settings_btn.clicked.connect(self._on_open_settings)
        self._settings_btn.hide()
        card_layout.addWidget(self._settings_btn, 0, Qt.AlignmentFlag.AlignLeft)

    def show_near_point(self, anchor: QPoint) -> None:
        desired = QPoint(anchor.x() + 10, anchor.y() + 14)
        target = clamp_point_to_screen(desired, self.size(), margin=12)
        self.move(target)
        self.show()
        self.raise_()
        QTimer.singleShot(0, self._auto_adjust_height)

    # ------------------------------------------------------------------
    # Translation streaming hooks & offline mode state
    # ------------------------------------------------------------------
    def _set_lookup_chip(self, text: str, disabled: bool = False, tooltip: str = "") -> None:
        if not text:
            self._lookup_chip.hide()
            return
        self._lookup_chip.setText(text)
        self._lookup_chip.setToolTip(tooltip or text)
        self._lookup_chip.setProperty("disabled_state", disabled)
        self._lookup_chip.style().unpolish(self._lookup_chip)
        self._lookup_chip.style().polish(self._lookup_chip)
        self._lookup_chip.show()

    def apply_effective_mode(self, effective_mode: str, is_fallback: bool = False, reason: str = "") -> None:
        """Update UI state based on whether Online AI, Scheme B (Ollama), or Scheme A (Argos) is running."""
        self._effective_mode = effective_mode
        self._is_fallback = is_fallback

        if is_fallback:
            # Clear any partial error/text before fallback output streams in
            self._output.clear()
            self._output.reset_stream_scroll()
            self._output.clear_phrase_spans()
            self._source_view.clear_phrase_spans()

        # All 3 modes support local spaCy syntax annotation + offline word/phrase lookup on English text
        self._output.set_ai_analysis_enabled(True)
        self._output.set_offline_lookup_enabled(True)
        self._source_view.set_ai_analysis_enabled(True)
        self._source_view.set_offline_lookup_enabled(True)

        if effective_mode == "ollama":
            self._analyze_header_btn.setToolTip("本地句法结构标注 + Ollama 习语与语法点评（单词/词组请单击英文下划线查词）")
            badge_text = "自动降级 · 本地 Ollama" if is_fallback else "本地大模型 · Ollama"
            self._mode_badge.setText(badge_text)
            self._mode_badge.setToolTip(reason or "当前由本地 Ollama 模型离线提供翻译与习语点评")
            self._mode_badge.show()
            self._title_label.setText("本地大模型翻译")
        elif effective_mode == "argos":
            self._analyze_header_btn.setToolTip("本地 spaCy 英文句法结构标注（方案 A 下仅提供结构标注，不含大模型习语点评）")
            self._mode_badge.setText("离线机翻 · Argos")
            self._mode_badge.setToolTip("当前为方案 A 离线机翻，支持本地句法结构标注与单词/词组离线查词（不含大模型点评）")
            self._mode_badge.show()
            self._title_label.setText("离线机翻")
        else:
            self._analyze_header_btn.setToolTip("本地句法结构标注 + 在线 AI 习语与语法点评（单词/词组请单击英文下划线查词）")
            self._mode_badge.hide()
            self._title_label.setText("地道美语互译")

    def start_streaming(self) -> None:
        self._has_result = False
        self._is_streaming = True
        self._selected_snippet = ""
        self._copy_btn.setEnabled(False)
        self._speak_btn.setEnabled(False)
        self.set_speaking_state("idle")
        self._analyze_header_btn.setEnabled(False)
        self._selection_pill.hide()
        self._lookup_chip.hide()
        self._analysis_drawer.reset()
        self._settings_btn.hide()
        self._source_view.clear_phrase_spans()
        self._source_section_label.setText("原文")
        self._output_section_label.setText("译文")
        self._output.clear()
        self._output.reset_stream_scroll()
        self._output.clear_phrase_spans()
        self._title_label.setText("正在翻译…")

    def append_token(self, token: str) -> None:
        if not self._has_result:
            self._has_result = True
            if self._effective_mode == "ai":
                self._title_label.setText("地道美语翻译")
            elif self._effective_mode == "ollama":
                self._title_label.setText("离线翻译")
            else:
                self._title_label.setText("离线机翻")
        self._output.append_stream_token(token)

    def replace_output_text(self, clean_text: str) -> None:
        """Replace output in-place when post-stream CJK leakage is auto-repaired."""
        self._output.setPlainText(clean_text)

    def _active_english_editor(self) -> SelectableOutputEdit | None:
        output_text = self._output.toPlainText().strip()
        if output_text and is_primarily_english(output_text):
            return self._output
        if self._source_text and is_primarily_english(self._source_text):
            return self._source_view
        return None

    def finish_streaming(self, full_text: str, effective_mode: str | None = None) -> None:
        self._is_streaming = False
        if effective_mode is not None:
            self._effective_mode = effective_mode
        if self._effective_mode == "ai":
            self._title_label.setText("地道美语翻译")
        elif self._effective_mode == "ollama":
            self._title_label.setText("离线翻译")
        else:
            self._title_label.setText("离线机翻")

        if full_text and not self._output.toPlainText():
            self._output.setPlainText(full_text)
        output_text = self._output.toPlainText().strip()
        has_text = bool(output_text)

        output_is_en = bool(output_text and is_primarily_english(output_text))
        source_is_en = bool(self._source_text and is_primarily_english(self._source_text))
        has_english = output_is_en or source_is_en

        # Core principle: only the English box carries underlines, click lookup & structure analysis (all 3 modes)
        self._output.set_ai_analysis_enabled(output_is_en)
        self._output.set_offline_lookup_enabled(output_is_en)
        self._source_view.set_ai_analysis_enabled((not output_is_en) and source_is_en)
        self._source_view.set_offline_lookup_enabled((not output_is_en) and source_is_en)

        if output_is_en:
            self._source_section_label.setText("原文")
            self._output_section_label.setText("译文 · 英文")
        elif source_is_en:
            self._source_section_label.setText("原文 · 英文")
            self._output_section_label.setText("译文")
        else:
            self._source_section_label.setText("原文")
            self._output_section_label.setText("译文")

        self._copy_btn.setEnabled(has_text)
        self._speak_btn.setEnabled(has_text and has_english)
        self._analyze_header_btn.setEnabled(has_text and has_english)
        if has_text and has_english:
            self._set_lookup_chip("📖 正在标注英文单词/词组…", disabled=False)
        else:
            self._lookup_chip.hide()
        self._auto_adjust_height()

    def apply_phrase_spans(self, spans: list, target_side: str = "output") -> None:
        self._source_view.clear_phrase_spans()
        self._output.clear_phrase_spans()
        if spans:
            target_editor = self._source_view if target_side == "source" else self._output
            target_editor.apply_phrase_spans(spans)
            self._set_lookup_chip(
                "📖 离线查词就绪 · 单击英文下划线单词/词组查看释义",
                disabled=False,
                tooltip="实线为语境词组，虚线为重点单词，单击英文中的下划线即可在右下方弹出离线释义",
            )
        else:
            self._lookup_chip.hide()
        self._auto_adjust_height()

    def show_error(self, message: str) -> None:
        self._is_streaming = False
        self._title_label.setText("翻译失败")
        self._copy_btn.setEnabled(False)
        self._speak_btn.setEnabled(False)
        self.set_speaking_state("idle")
        self._analyze_header_btn.setEnabled(False)
        self._lookup_chip.hide()
        self._output.setPlainText(message)
        if "API Key" in message or "Ollama" in message or "Argos" in message:
            self._settings_btn.setText("打开设置检查翻译引擎")
            self._settings_btn.show()

    # ------------------------------------------------------------------
    # Selection -> AI analysis & Click -> Offline Lookup hooks (English-only)
    # ------------------------------------------------------------------
    def _on_source_selection_changed(self, selected: str) -> None:
        self._handle_editor_selection(selected, self._source_view)

    def _on_output_selection_changed(self, selected: str) -> None:
        self._handle_editor_selection(selected, self._output)

    def _handle_editor_selection(self, selected: str, editor: SelectableOutputEdit) -> None:
        if self._is_streaming:
            self._selection_pill.hide()
            return
        if editor is not self._active_english_editor():
            return

        if selected and is_primarily_english(selected) and is_clause_or_sentence_selection(selected):
            self._selected_snippet = selected
            preview = " ".join(selected.split())
            if len(preview) > 26:
                preview = preview[:26] + "…"
            pill_prefix = "✨ 句段结构标注所选" if self._effective_mode == "argos" else "✨ AI 句段解析所选"
            self._selection_pill.setText(f"{pill_prefix}「{preview}」")
            self._selection_pill.setToolTip(f"对所选英文句段进行结构标注与解析：{selected}")
            was_hidden = not self._selection_pill.isVisible()
            self._selection_pill.show()
            if was_hidden:
                self._auto_adjust_height()
        else:
            self._selected_snippet = ""
            if self._selection_pill.isVisible():
                self._selection_pill.hide()
                self._auto_adjust_height()

    def _on_editor_offline_lookup(self, snippet: str, kind: str, anchor: QPoint) -> None:
        if not snippet.strip():
            return
        full_translation = self._output.toPlainText().strip()
        self.offline_lookup_requested.emit(snippet, kind, full_translation, self._source_text, anchor)

    def _on_selection_pill_clicked(self) -> None:
        active_en = self._active_english_editor()
        snippet = self._selected_snippet or (active_en.selected_clean_text() if active_en else "")
        if snippet and is_primarily_english(snippet) and is_clause_or_sentence_selection(snippet):
            self._emit_analysis_request(snippet)

    def _trigger_header_analysis(self) -> None:
        active_en = self._active_english_editor()
        if active_en is None:
            return
        selected = self._selected_snippet or active_en.selected_clean_text()
        target = (
            selected
            if selected and is_primarily_english(selected) and is_clause_or_sentence_selection(selected)
            else active_en.toPlainText().strip()
        )
        if target:
            self._emit_analysis_request(target)

    def _emit_analysis_request(self, target_text: str) -> None:
        cleaned = target_text.strip()
        if not cleaned:
            return
        full_translation = self._output.toPlainText().strip()
        self.analysis_requested.emit(cleaned, full_translation, self._source_text)

    def start_analysis_loading(self, target_text: str) -> None:
        self._selection_pill.hide()
        self._analysis_drawer.start_loading(target_text)
        self._auto_adjust_height()

    def set_speaking_state(self, state: str) -> None:
        if state == "loading":
            self._speak_btn.setIcon(create_speaker_icon(13, "#94A3B8"))
            self._speak_btn.setText(" 合成中…")
        elif state == "playing":
            self._speak_btn.setIcon(create_stop_icon(11, "#DC2626"))
            self._speak_btn.setText(" 停止")
        else:
            self._speak_btn.setIcon(create_speaker_icon(13, "#2563EB"))
            self._speak_btn.setText(" 朗读")

    def set_analysis_speaking_state(self, state: str) -> None:
        self._analysis_drawer.set_speaking_state(state)

    def _trigger_speak(self) -> None:
        active_en = self._active_english_editor()
        if active_en is None:
            return
        selected = active_en.selected_clean_text()
        target = selected if (selected and is_primarily_english(selected)) else active_en.toPlainText().strip()
        if target:
            self.speak_requested.emit(target)

    def show_analysis_syntax(self, english_text: str, segments: list) -> None:
        self._analysis_drawer.show_syntax_immediate(english_text, segments)
        self._auto_adjust_height()

    def show_analysis_enrichment(
        self, complex_sentences: list, idioms: list, notes: list, error_note: str = ""
    ) -> None:
        self._analysis_drawer.apply_enrichment(complex_sentences, idioms, notes, error_note=error_note)
        self._auto_adjust_height()

    def show_analysis_result(
        self, english_text: str, segments: list, idioms: list, notes: list
    ) -> None:
        self._analysis_drawer.show_structured_result(english_text, segments, idioms, notes)
        self._auto_adjust_height()

    def show_analysis_error(self, message: str) -> None:
        self._analysis_drawer.show_error(message)
        self._auto_adjust_height()

    def _on_analysis_collapsed(self) -> None:
        self.analysis_cancelled.emit()
        self._auto_adjust_height()

    def _auto_adjust_height(self) -> None:
        src_height = int(self._source_view.document().size().height())
        out_height = int(self._output.document().size().height())

        # Respect user's manual resize; only expand if analysis drawer needs room
        if self._user_resized:
            self._source_view.setMaximumHeight(16777215)
            self._output.setMaximumHeight(16777215)
            if self._analysis_drawer.isVisible() and self.height() < 460:
                self.resize(self.width(), 490)
                clamped = clamp_point_to_screen(self.pos(), self.size(), margin=12)
                self.move(clamped)
            return

        src_box_h = max(48, min(130, src_height + 20))
        out_box_h = max(68, min(180, out_height + 20))
        base_height = max(250, min(420, src_box_h + out_box_h + 116))

        if self._lookup_chip.isVisible():
            base_height += 26

        if self._selection_pill.isVisible():
            base_height += 36

        if self._analysis_drawer.isVisible():
            ideal = max(490, min(640, base_height + 240))
            self._source_view.setMaximumHeight(min(110, src_box_h))
            self._output.setMaximumHeight(min(140, out_box_h))
        else:
            ideal = base_height
            self._source_view.setMaximumHeight(max(130, src_box_h))
            self._output.setMaximumHeight(16777215)

        if ideal != self.height():
            self.resize(self.width(), ideal)
            clamped = clamp_point_to_screen(self.pos(), self.size(), margin=12)
            self.move(clamped)

    # ------------------------------------------------------------------
    # 8-direction edge & corner manual resizing + header dragging
    # ------------------------------------------------------------------
    def _hit_test_edges(self, pos: QPoint) -> Qt.Edge:
        """Detect whether pos (in self coordinates) lies on any visible card border or corner."""
        rect = self._container.geometry()
        if not rect.isValid():
            return Qt.Edge(0)

        outer = self._OUTER_RESIZE_MARGIN
        inner = self._INNER_RESIZE_MARGIN
        corner_extra = self._CORNER_EXTRA_MARGIN
        x, y = pos.x(), pos.y()

        # Must be within the card's outer interaction envelope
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

        # Slightly wider grab zone at the four corners for effortless diagonal dragging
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
        self._source_view.setMaximumHeight(16777215)
        self._output.setMaximumHeight(16777215)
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
            min_left = geo.right() - max_w + 1
            max_left = geo.right() - min_w + 1
            geo.setLeft(max(min_left, min(new_left, max_left)))
        elif self._resize_edges & Qt.Edge.RightEdge:
            new_w = max(min_w, min(max_w, geo.width() + delta.x()))
            geo.setWidth(new_w)

        if self._resize_edges & Qt.Edge.TopEdge:
            new_top = geo.top() + delta.y()
            min_top = geo.bottom() - max_h + 1
            max_top = geo.bottom() - min_h + 1
            geo.setTop(max(min_top, min(new_top, max_top)))
        elif self._resize_edges & Qt.Edge.BottomEdge:
            new_h = max(min_h, min(max_h, geo.height() + delta.y()))
            geo.setHeight(new_h)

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
            elif etype == QEvent.Type.MouseMove and isinstance(event, QMouseEvent):
                if self._resize_edges and (event.buttons() & Qt.MouseButton.LeftButton):
                    self._perform_resize(event.globalPosition().toPoint())
                    return True
            elif etype == QEvent.Type.MouseButtonRelease and isinstance(event, QMouseEvent):
                if self._resize_edges:
                    local_pos = self._container.mapToParent(event.position().toPoint())
                    self._end_resize(local_pos)
                    return True
        return super().eventFilter(watched, event)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)

    def _copy_result(self) -> None:
        text = self._output.toPlainText().strip()
        if not text:
            return
        try:
            pyperclip.copy(text)
            self._copy_btn.setText(" 已复制")
            QTimer.singleShot(1400, self._reset_copy_label)
        except Exception:
            pass

    def _reset_copy_label(self) -> None:
        try:
            self._copy_btn.setText(" 复制")
        except RuntimeError:
            pass

    def _on_open_settings(self) -> None:
        self.open_settings_requested.emit()
        self.close()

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
            if pos.y() <= self._container.geometry().top() + 40:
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
