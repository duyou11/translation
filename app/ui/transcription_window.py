"""Independent resizable Live Audio Transcription window focused on continuous, coherent text flow.

Design principles:
- Core focus: continuous, uninterrupted English transcription (Video Loopback & Microphone).
- Inline two-stage rendering: muted gray-italic partial draft flows right at the tail of dark
  verified text and locks seamlessly into place without card breaks or mid-sentence splits.
- Smart boundary stitching: deduplicates overlapping boundary words from max-duration splits and
  smoothly bridges mid-sentence continuations; only starts a new paragraph on genuine long pauses.
- Lightweight value-add without clutter: ONLY click-word/phrase offline dictionary lookup is built
  in; drag-selecting any sentence/paragraph naturally works with the app's floating [译 | >] capsule
  for full translation & syntax analysis on demand.
"""

from __future__ import annotations

import re
import time

import pyperclip
from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QGuiApplication,
    QMouseEvent,
    QPainter,
    QPen,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.offline_engine import TextSpan
from app.ui.icons import (
    create_app_icon,
    create_maximize_icon,
    create_mic_icon,
    create_restore_icon,
    create_waveform_icon,
)
from app.ui.output_edit import SelectableOutputEdit
from app.ui.styles import TRANSCRIPTION_WINDOW_QSS, apply_drop_shadow


_WORD_CLEAN_RE = re.compile(r"^[^A-Za-z0-9']+|[^A-Za-z0-9']+$")
_TERMINAL_END_RE = re.compile(r"""[.!?]["')\]]*\s*$""")


def _norm_token(word: str) -> str:
    return _WORD_CLEAN_RE.sub("", word).lower()


def strip_boundary_overlap(existing: str, new_chunk: str, max_words: int = 5) -> str:
    """Remove duplicated boundary words caused by audio overlap across consecutive Whisper chunks."""
    if not existing or not new_chunk:
        return new_chunk

    prev_words = existing.split()
    next_words = new_chunk.split()
    if not prev_words or not next_words:
        return new_chunk

    limit = min(max_words, len(prev_words), len(next_words))
    for k in range(limit, 0, -1):
        prev_tail = [_norm_token(w) for w in prev_words[-k:]]
        next_head = [_norm_token(w) for w in next_words[:k]]
        if any(prev_tail) and prev_tail == next_head:
            return " ".join(next_words[k:]).strip()
    return new_chunk


def merge_transcript_chunk(
    existing: str,
    new_chunk: str,
    start_new_paragraph: bool = False,
) -> tuple[str, int, str]:
    """Seamlessly stitch a finalized Whisper chunk onto the continuous transcript.

    Returns (updated_full_text, insert_start_offset, inserted_text).
    """
    cleaned = " ".join(new_chunk.split()).strip()
    if not cleaned:
        return existing, len(existing), ""

    if not existing:
        return cleaned, 0, cleaned

    # 1. Strip overlapping prefix words from audio-tail overlap (e.g. "...week who" + "who spreads...")
    deduped = strip_boundary_overlap(existing, cleaned)
    if not deduped:
        return existing, len(existing), ""

    base = existing.rstrip()
    first_alpha = next((ch for ch in deduped if ch.isalpha()), "")
    continues_lowercase = bool(first_alpha and first_alpha.islower())

    # 2. Only break into a new paragraph on genuine long pauses after a real completed sentence
    #    (never after unfinished trailing '...' / '…', and never when the next chunk continues lowercase)
    if (
        start_new_paragraph
        and not continues_lowercase
        and not base.endswith(("...", "…"))
        and _TERMINAL_END_RE.search(base)
    ):
        sep = "\n\n"
        insert_start = len(base) + len(sep)
        return base + sep + deduped, insert_start, deduped

    # 3. Clean artificial trailing ellipsis when the next chunk continues mid-sentence in lowercase
    if continues_lowercase:
        if base.endswith("..."):
            base = base[:-3].rstrip()
        elif base.endswith("…"):
            base = base[:-1].rstrip()

    sep = " "
    insert_start = len(base) + len(sep)
    return base + sep + deduped, insert_start, deduped


def extract_surrounding_sentence(full_text: str, pos: int, max_chars: int = 260) -> str:
    """Extract the local English sentence surrounding a clicked word/phrase for fast offline lookup."""
    if not full_text:
        return ""
    pos = max(0, min(pos, len(full_text)))
    # Search backward for paragraph or sentence boundary
    left_bound = max(0, pos - max_chars)
    prefix = full_text[left_bound:pos]
    m_left = None
    for m in re.finditer(r"(?:\n\n|[.!?]\s+)", prefix):
        m_left = m
    start = left_bound + m_left.end() if m_left is not None else left_bound

    # Search forward for sentence or paragraph boundary
    right_bound = min(len(full_text), pos + max_chars)
    suffix = full_text[pos:right_bound]
    m_right = re.search(r"(?:\n\n|[.!?](?:\s|$))", suffix)
    end = pos + m_right.end() if m_right is not None else right_bound

    snippet = full_text[start:end].strip()
    return snippet or full_text[max(0, pos - 120) : min(len(full_text), pos + 120)].strip()


class AudioLevelBar(QWidget):
    """Compact live audio loudness & Silero VAD voice-activity indicator."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._rms = 0.0
        self._vad_prob = 0.0
        self.setFixedSize(78, 14)
        self.setToolTip("实时音频音量与 Silero VAD 人声检测指示")

    def set_level(self, rms: float, vad_prob: float) -> None:
        target_rms = min(1.0, max(0.0, rms * 6.5))
        self._rms = max(target_rms, self._rms * 0.65)
        self._vad_prob = min(1.0, max(0.0, vad_prob))
        self.update()

    def reset(self) -> None:
        self._rms = 0.0
        self._vad_prob = 0.0
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        rect = QRectF(0.5, 2.5, self.width() - 1.0, self.height() - 5.0)
        painter.setPen(QPen(QColor("#CBD5E1"), 1.0))
        painter.setBrush(QColor("#F1F5F9"))
        painter.drawRoundedRect(rect, 4.0, 4.0)

        fill_w = max(0.0, (rect.width() - 2.0) * self._rms)
        if fill_w > 1.0:
            fill_rect = QRectF(rect.left() + 1.0, rect.top() + 1.0, fill_w, rect.height() - 2.0)
            color = QColor("#10B981") if self._vad_prob >= 0.40 else QColor("#93C5FD")
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(fill_rect, 3.0, 3.0)
        painter.end()


class ContinuousTranscriptEdit(SelectableOutputEdit):
    """Single flowing transcript editor: inline gray-italic draft + dark verified text + click lookup."""

    # Emits (snippet, kind, surrounding_sentence, global_anchor)
    word_lookup_requested = Signal(str, str, str, QPoint)

    def __init__(self, parent=None) -> None:
        super().__init__(parent, read_only=True)
        self.setObjectName("ContinuousTranscript")
        self.set_ai_analysis_enabled(False)
        self.set_analysis_menu_visible(False)
        self.set_offline_lookup_enabled(True)
        self.set_span_block_background(None)
        self.setPlaceholderText(
            "选择「视频/系统音频」或「麦克风录入」，点击「▶ 开始转写」后英文将在此连贯流出…\n\n"
            "• 正在识别的初级文本会以浅灰斜体衔接在句尾，确认后自然转为正文\n"
            "• 单击任意带下划线的单词/词组可随时查看离线词典释义\n"
            "• 如需翻译或句段解析，直接鼠标拖选任意句子即可呼出悬浮「译」按钮"
        )
        self._verified_text = ""
        self._verified_spans: list[TextSpan] = []
        self._partial_text = ""
        self._pending_render = False
        self._auto_follow = True

        self.offline_lookup_requested.connect(self._on_internal_lookup)
        self.verticalScrollBar().valueChanged.connect(self._on_scroll_changed)

        # Guard timer flushes deferred live updates as soon as user releases drag/selection
        self._selection_guard = QTimer(self)
        self._selection_guard.setInterval(150)
        self._selection_guard.timeout.connect(self._flush_if_idle)

    def verified_text(self) -> str:
        return self._verified_text

    def is_user_selecting(self) -> bool:
        left_down = bool(QApplication.mouseButtons() & Qt.MouseButton.LeftButton)
        return left_down or self.textCursor().hasSelection()

    def _on_scroll_changed(self, value: int) -> None:
        if self._applying_spans:
            return
        sb = self.verticalScrollBar()
        self._auto_follow = (sb.maximum() - value) <= 45

    def _on_internal_lookup(self, snippet: str, kind: str, anchor: QPoint) -> None:
        if not snippet.strip():
            return
        # Find local sentence around the hovered/clicked span for fast contextual lookup
        pos = 0
        if self._hovered_span is not None:
            pos = self._hovered_span.start
        else:
            idx = self._verified_text.find(snippet)
            if idx >= 0:
                pos = idx
        sentence_ctx = extract_surrounding_sentence(self._verified_text, pos)
        self.word_lookup_requested.emit(snippet.strip(), kind, sentence_ctx, anchor)

    def set_stream_content(
        self,
        verified_text: str,
        verified_spans: list[TextSpan],
        partial_text: str,
    ) -> None:
        self._verified_text = verified_text
        self._verified_spans = list(verified_spans)
        self._partial_text = partial_text

        if self.is_user_selecting():
            self._pending_render = True
            if not self._selection_guard.isActive():
                self._selection_guard.start()
            return

        self._render_document()

    def _flush_if_idle(self) -> None:
        if not self._pending_render:
            self._selection_guard.stop()
            return
        if not self.is_user_selecting():
            self._pending_render = False
            self._selection_guard.stop()
            self._render_document()

    def clear_all(self) -> None:
        self._verified_text = ""
        self._verified_spans = []
        self._partial_text = ""
        self._pending_render = False
        self._selection_guard.stop()
        self._auto_follow = True
        self.clear_phrase_spans()
        self.clear()

    def _render_document(self) -> None:
        verified = self._verified_text
        partial = " ".join(self._partial_text.split()).strip()
        if partial and verified:
            partial = strip_boundary_overlap(verified, partial)

        if verified and partial:
            combined = f"{verified} {partial}"
            partial_start = len(verified) + 1
        elif verified:
            combined = verified
            partial_start = len(verified)
        else:
            combined = partial
            partial_start = 0

        sb = self.verticalScrollBar()
        saved_scroll = sb.value()
        should_follow = self._auto_follow or (sb.maximum() - saved_scroll) <= 45

        prev_blocked = self.blockSignals(True)
        self._applying_spans = True
        try:
            self.setExtraSelections([])
            self._hovered_span = None

            doc = self.document()
            doc.setPlainText(combined)

            # Compact, readable flowing typography for live transcription
            all_cur = QTextCursor(doc)
            all_cur.select(QTextCursor.SelectionType.Document)

            block_fmt = QTextBlockFormat()
            block_fmt.setLineHeight(128, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
            block_fmt.setBottomMargin(5)
            all_cur.mergeBlockFormat(block_fmt)

            verified_fmt = QTextCharFormat()
            verified_fmt.setForeground(QColor("#0F172A"))
            verified_fmt.setFontItalic(False)
            verified_fmt.setFontUnderline(False)
            verified_fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.NoUnderline)
            all_cur.setCharFormat(verified_fmt)

            # Apply verified word/phrase underlines ONLY on confirmed text
            valid_spans: list[TextSpan] = []
            if verified and self._verified_spans:
                phrase_fmt = QTextCharFormat()
                phrase_fmt.setForeground(QColor("#0F172A"))
                phrase_fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.SingleUnderline)
                phrase_fmt.setUnderlineColor(QColor("#2563EB"))

                word_fmt = QTextCharFormat()
                word_fmt.setForeground(QColor("#0F172A"))
                word_fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.DotLine)
                word_fmt.setUnderlineColor(QColor("#94A3B8"))

                v_len = len(verified)
                for sp in self._verified_spans:
                    if 0 <= sp.start < sp.end <= v_len:
                        valid_spans.append(sp)
                        c = QTextCursor(doc)
                        c.setPosition(sp.start)
                        c.setPosition(sp.end, QTextCursor.MoveMode.KeepAnchor)
                        c.setCharFormat(phrase_fmt if sp.kind == "phrase" else word_fmt)

            self._spans = valid_spans
            self._has_applied_formatting = bool(valid_spans)

            # Inline muted gray-italic styling for the live unverified tail draft
            if partial and partial_start < len(combined):
                p_cur = QTextCursor(doc)
                p_cur.setPosition(partial_start)
                p_cur.setPosition(len(combined), QTextCursor.MoveMode.KeepAnchor)
                draft_fmt = QTextCharFormat()
                draft_fmt.setForeground(QColor("#94A3B8"))
                draft_fmt.setFontItalic(True)
                draft_fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.NoUnderline)
                p_cur.setCharFormat(draft_fmt)
        finally:
            self._applying_spans = False
            self.blockSignals(prev_blocked)

        if should_follow:
            sb.setValue(sb.maximum())
        else:
            sb.setValue(min(saved_scroll, sb.maximum()))


class TranscriptionWindow(QWidget):
    """Clean, continuous-flow live English transcription board (Video Loopback & Mic)."""

    start_requested = Signal(str)  # "loopback" | "mic"
    stop_requested = Signal()
    # Emits (snippet, kind, surrounding_sentence, global_anchor)
    word_lookup_requested = Signal(str, str, str, QPoint)
    # Emits (chunk_text, insert_offset, expected_verified_len) for fast incremental spaCy underlining
    chunk_finalized = Signal(str, int, int)

    _SHADOW_MARGIN = 14
    _OUTER_RESIZE_MARGIN = 7
    _INNER_RESIZE_MARGIN = 8
    _CORNER_EXTRA_MARGIN = 6

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._drag_offset: QPoint | None = None
        self._resize_edges: Qt.Edge = Qt.Edge(0)
        self._resize_start_global: QPoint | None = None
        self._resize_start_geo: QRect | None = None
        self._is_maximized = False
        self._normal_geometry: QRect | None = None
        self._positioned_once = False
        self._allow_real_close = False
        self._pinned = True

        self._source_kind = "loopback"  # "loopback" | "mic"
        self._last_chunk_source: str | None = None
        self._last_final_ts: float = 0.0
        self._is_running = False

        self._verified_text = ""
        self._verified_spans: list[TextSpan] = []
        self._partial_text = ""

        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMouseTracking(True)
        self.setWindowTitle("实时英文音频转写 · 地道美语翻译")
        self.setWindowIcon(create_app_icon(64))

        self._build_ui()
        self.setStyleSheet(TRANSCRIPTION_WINDOW_QSS)
        self.setMinimumSize(480, 240)
        self.resize(680, 360)

    def _build_ui(self) -> None:
        self._outer_layout = QVBoxLayout(self)
        m = self._SHADOW_MARGIN
        self._outer_layout.setContentsMargins(m, m, m, m)

        self._card = QWidget(self)
        self._card.setObjectName("TranscribeCard")
        self._card.setProperty("maximized", False)
        self._card.setMouseTracking(True)
        self._card.installEventFilter(self)
        self._shadow = apply_drop_shadow(self._card, blur_radius=24, offset_y=8, alpha=48)
        self._outer_layout.addWidget(self._card)

        root = QVBoxLayout(self._card)
        root.setContentsMargins(15, 11, 15, 11)
        root.setSpacing(8)

        # ---- Header bar ----
        header = QHBoxLayout()
        header.setSpacing(7)

        icon_lbl = QLabel(self._card)
        icon_lbl.setPixmap(create_waveform_icon(19, "#059669").pixmap(QSize(19, 19)))
        header.addWidget(icon_lbl)

        title_lbl = QLabel("实时英文音频转写", self._card)
        title_lbl.setObjectName("TranscribeTitle")
        header.addWidget(title_lbl)

        self._live_badge = QLabel("待机 · 离线 Whisper", self._card)
        self._live_badge.setObjectName("TranscribeBadge")
        self._live_badge.setProperty("live", False)
        header.addWidget(self._live_badge)

        header.addStretch(1)

        self._pin_btn = QPushButton("📌 已置顶", self._card)
        self._pin_btn.setObjectName("ToolPillBtn")
        self._pin_btn.setProperty("active", True)
        self._pin_btn.setToolTip("置顶悬浮在视频窗口上方（点击切换）")
        self._pin_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pin_btn.clicked.connect(self._toggle_pin)
        header.addWidget(self._pin_btn)

        min_btn = QPushButton("—", self._card)
        min_btn.setObjectName("TitleIconBtn")
        min_btn.setFixedSize(28, 28)
        min_btn.setToolTip("最小化窗口（保留当前转写内容）")
        min_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        min_btn.clicked.connect(self.showMinimized)
        header.addWidget(min_btn)

        self._maximize_btn = QPushButton(self._card)
        self._maximize_btn.setObjectName("TitleIconBtn")
        self._maximize_btn.setFixedSize(28, 28)
        self._maximize_btn.setToolTip("全屏 / 最大化")
        self._maximize_btn.setIcon(create_maximize_icon(13))
        self._maximize_btn.setIconSize(QSize(13, 13))
        self._maximize_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._maximize_btn.clicked.connect(self.toggle_maximize)
        header.addWidget(self._maximize_btn)

        close_btn = QPushButton("×", self._card)
        close_btn.setObjectName("TitleCloseBtn")
        close_btn.setFixedSize(28, 28)
        close_btn.setToolTip("停止监听并隐藏窗口（本次运行期间保留转写文本）")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self._on_close_btn_clicked)
        header.addWidget(close_btn)

        root.addLayout(header)

        # ---- Streamlined Control Bar (pure transcription focus) ----
        ctrl_frame = QFrame(self._card)
        ctrl_frame.setObjectName("ControlBarFrame")
        ctrl = QHBoxLayout(ctrl_frame)
        ctrl.setContentsMargins(9, 7, 9, 7)
        ctrl.setSpacing(6)

        self._loopback_btn = QPushButton("🔊 视频/系统音频", ctrl_frame)
        self._loopback_btn.setObjectName("SourceToggleBtn")
        self._loopback_btn.setProperty("selected", True)
        self._loopback_btn.setToolTip("捕获电脑播放的网页视频、播客、网课音频（WASAPI Loopback）")
        self._loopback_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._loopback_btn.clicked.connect(lambda: self._select_source("loopback"))
        ctrl.addWidget(self._loopback_btn)

        self._mic_src_btn = QPushButton(" 麦克风录入", ctrl_frame)
        self._mic_src_btn.setObjectName("SourceToggleBtn")
        self._mic_src_btn.setIcon(create_mic_icon(13, "#475569"))
        self._mic_src_btn.setIconSize(QSize(13, 13))
        self._mic_src_btn.setProperty("selected", False)
        self._mic_src_btn.setToolTip("实时转写麦克风录入的英文语音")
        self._mic_src_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mic_src_btn.clicked.connect(lambda: self._select_source("mic"))
        ctrl.addWidget(self._mic_src_btn)

        self._start_btn = QPushButton("▶ 开始转写", ctrl_frame)
        self._start_btn.setObjectName("StartListenBtn")
        self._start_btn.setProperty("running", False)
        self._start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._start_btn.clicked.connect(self._toggle_listening)
        ctrl.addWidget(self._start_btn)

        self._level_bar = AudioLevelBar(ctrl_frame)
        ctrl.addWidget(self._level_bar)

        ctrl.addStretch(1)

        self._copy_all_btn = QPushButton("复制全文", ctrl_frame)
        self._copy_all_btn.setObjectName("ToolPillBtn")
        self._copy_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._copy_all_btn.clicked.connect(self._copy_all_transcripts)
        ctrl.addWidget(self._copy_all_btn)

        clear_btn = QPushButton("清空", ctrl_frame)
        clear_btn.setObjectName("ToolPillBtn")
        clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_btn.clicked.connect(self._clear_all)
        ctrl.addWidget(clear_btn)

        root.addWidget(ctrl_frame)

        # ---- Single Continuous Flowing Transcript Editor ----
        self.transcript_edit = ContinuousTranscriptEdit(self._card)
        self.transcript_edit.word_lookup_requested.connect(self.word_lookup_requested.emit)
        root.addWidget(self.transcript_edit, 1)

        # ---- Footer status ----
        footer = QHBoxLayout()
        footer.setContentsMargins(2, 0, 2, 0)
        self._status_label = QLabel(
            "就绪 · 单击单词/词组看离线释义 · 拖选句子可用悬浮「译」翻译与句段解析",
            self._card,
        )
        self._status_label.setObjectName("TranscribeStatusHint")
        footer.addWidget(self._status_label)
        footer.addStretch(1)
        root.addLayout(footer)

    # ------------------------------------------------------------------
    # Public API & continuous streaming logic
    # ------------------------------------------------------------------
    def is_point_in_transcript_area(self, global_pos: QPoint) -> bool:
        """Return True when global_pos lies inside the text viewport (eligible for floating '译' selection)."""
        if not self.isVisible():
            return False
        vp = self.transcript_edit.viewport()
        top_left = vp.mapToGlobal(QPoint(0, 0))
        return QRect(top_left, vp.size()).contains(global_pos)

    def show_and_focus(self) -> None:
        if not self._positioned_once:
            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                geo = screen.availableGeometry()
                x = geo.center().x() - self.width() // 2
                y = geo.bottom() - self.height() - 48
                x = max(geo.left() + 12, min(x, geo.right() - self.width() - 12))
                y = max(geo.top() + 12, min(y, geo.bottom() - self.height() - 12))
                self.move(x, y)
            self._positioned_once = True

        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()

    def prepare_for_app_exit(self) -> None:
        self._allow_real_close = True
        self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._allow_real_close:
            super().closeEvent(event)
            return
        event.ignore()
        self._on_close_btn_clicked()

    def _on_close_btn_clicked(self) -> None:
        if self._is_running:
            self.stop_requested.emit()
        self.hide()

    def _select_source(self, source_kind: str) -> None:
        if self._source_kind == source_kind:
            return
        self._source_kind = source_kind
        self._loopback_btn.setProperty("selected", source_kind == "loopback")
        self._mic_src_btn.setProperty("selected", source_kind == "mic")
        for btn in (self._loopback_btn, self._mic_src_btn):
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        self._mic_src_btn.setIcon(
            create_mic_icon(13, "#1D4ED8" if source_kind == "mic" else "#475569")
        )
        if self._is_running:
            self.stop_requested.emit()
            QTimer.singleShot(180, lambda: self.start_requested.emit(self._source_kind))

    def _toggle_listening(self) -> None:
        if self._is_running:
            self.stop_requested.emit()
        else:
            self.start_requested.emit(self._source_kind)

    def set_running_state(self, running: bool) -> None:
        self._is_running = running
        self._start_btn.setProperty("running", running)
        self._start_btn.setText("⏹ 停止转写" if running else "▶ 开始转写")
        self._start_btn.style().unpolish(self._start_btn)
        self._start_btn.style().polish(self._start_btn)

        self._live_badge.setProperty("live", running)
        if running:
            tag = "麦克风实时转写中" if self._source_kind == "mic" else "视频音频实时转写中"
            self._live_badge.setText(f"● {tag}")
        else:
            self._live_badge.setText("待机 · 离线 Whisper")
            self._level_bar.reset()
            if self._partial_text:
                self._partial_text = ""
                self.transcript_edit.set_stream_content(
                    self._verified_text, self._verified_spans, ""
                )
        self._live_badge.style().unpolish(self._live_badge)
        self._live_badge.style().polish(self._live_badge)

    def update_status(self, message: str) -> None:
        self._status_label.setText(message)

    def update_level(self, rms: float, vad_prob: float) -> None:
        self._level_bar.set_level(rms, vad_prob)

    def handle_caption(self, text: str, is_final: bool, meta: dict) -> None:
        if not is_final:
            self._partial_text = "" if meta.get("clear_partial") else text.strip()
            self.transcript_edit.set_stream_content(
                self._verified_text, self._verified_spans, self._partial_text
            )
            return

        # Finalized verified segment -> stitch seamlessly onto existing text
        self._partial_text = ""
        cleaned = " ".join(text.split()).strip()
        if not cleaned:
            self.transcript_edit.set_stream_content(
                self._verified_text, self._verified_spans, ""
            )
            return

        now = time.monotonic()
        src = str(meta.get("source") or self._source_kind)
        gap_sec = (now - self._last_final_ts) if self._last_final_ts > 0 else 0.0
        reason = str(meta.get("reason") or "")

        # Break paragraph ONLY on genuine long pause / video pause / source change (never mid-sentence)
        should_new_para = bool(
            self._verified_text
            and (
                (self._last_chunk_source is not None and src != self._last_chunk_source)
                or reason == "wasapi_idle_pause"
                or gap_sec >= 4.0
            )
        )

        old_len = len(self._verified_text)
        new_full, insert_offset, inserted_text = merge_transcript_chunk(
            self._verified_text, cleaned, start_new_paragraph=should_new_para
        )
        self._last_final_ts = now
        self._last_chunk_source = src

        # Trim any previously stored spans if trailing '...' was stripped before insertion
        if insert_offset < old_len:
            self._verified_spans = [
                sp for sp in self._verified_spans if sp.end <= insert_offset
            ]

        self._verified_text = new_full
        self.transcript_edit.set_stream_content(
            self._verified_text, self._verified_spans, ""
        )

        if inserted_text:
            self.chunk_finalized.emit(inserted_text, insert_offset, len(self._verified_text))

    def append_chunk_spans(
        self, spans: list[TextSpan], insert_offset: int, expected_min_len: int
    ) -> None:
        """Apply incrementally extracted local spaCy word/phrase spans to the newly verified chunk."""
        if not spans or len(self._verified_text) < expected_min_len:
            return
        v_len = len(self._verified_text)
        shifted: list[TextSpan] = []
        for sp in spans:
            s = sp.start + insert_offset
            e = sp.end + insert_offset
            if 0 <= s < e <= v_len and self._verified_text[s:e] == sp.text:
                shifted.append(TextSpan(start=s, end=e, text=sp.text, kind=sp.kind))
        if not shifted:
            return

        # Merge without overlap
        existing_ends = self._verified_spans[-1].end if self._verified_spans else 0
        for sp in shifted:
            if sp.start >= existing_ends:
                self._verified_spans.append(sp)
                existing_ends = sp.end
        self.transcript_edit.set_stream_content(
            self._verified_text, self._verified_spans, self._partial_text
        )

    def _toggle_pin(self) -> None:
        self._pinned = not self._pinned
        was_visible = self.isVisible()
        geo = QRect(self.geometry())
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, self._pinned)
        if was_visible:
            self.setGeometry(geo)
            self.show()
            self.raise_()
        self._pin_btn.setText("📌 已置顶" if self._pinned else "📌 置顶")
        self._pin_btn.setProperty("active", self._pinned)
        self._pin_btn.style().unpolish(self._pin_btn)
        self._pin_btn.style().polish(self._pin_btn)

    def _copy_all_transcripts(self) -> None:
        text = self._verified_text.strip()
        if not text:
            return
        try:
            pyperclip.copy(text)
            self._copy_all_btn.setText("已复制全文")
            QTimer.singleShot(1300, lambda: self._copy_all_btn.setText("复制全文"))
        except Exception:
            pass

    def _clear_all(self) -> None:
        self._verified_text = ""
        self._verified_spans = []
        self._partial_text = ""
        self._last_final_ts = 0.0
        self._last_chunk_source = None
        self.transcript_edit.clear_all()

    # ------------------------------------------------------------------
    # Maximize / Restore & 8-direction manual edge/corner resizing
    # ------------------------------------------------------------------
    def toggle_maximize(self) -> None:
        if self._is_maximized:
            self._restore_from_maximize()
        else:
            self._enter_maximize()

    def _apply_maximized_visuals(self, maximized: bool) -> None:
        if maximized:
            self._outer_layout.setContentsMargins(0, 0, 0, 0)
            self._shadow.setEnabled(False)
            self._maximize_btn.setIcon(create_restore_icon(13))
            self._maximize_btn.setToolTip("还原窗口大小")
        else:
            m = self._SHADOW_MARGIN
            self._outer_layout.setContentsMargins(m, m, m, m)
            self._shadow.setEnabled(True)
            self._maximize_btn.setIcon(create_maximize_icon(13))
            self._maximize_btn.setToolTip("全屏 / 最大化")
        self._card.setProperty("maximized", maximized)
        self._card.style().unpolish(self._card)
        self._card.style().polish(self._card)

    def _enter_maximize(self) -> None:
        self._normal_geometry = QRect(self.geometry())
        self._is_maximized = True
        self._resize_edges = Qt.Edge(0)
        self.unsetCursor()
        self._apply_maximized_visuals(True)
        screen = QGuiApplication.screenAt(self.geometry().center()) or QGuiApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.availableGeometry())

    def _restore_from_maximize(self) -> None:
        self._is_maximized = False
        self._apply_maximized_visuals(False)
        if self._normal_geometry is not None and self._normal_geometry.isValid():
            self.setGeometry(self._normal_geometry)

    def _hit_test_edges(self, pos: QPoint) -> Qt.Edge:
        if self._is_maximized:
            return Qt.Edge(0)
        rect = self._card.geometry()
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
        self._update_resize_cursor(edges)

    def _perform_resize(self, global_pos: QPoint) -> None:
        if not self._resize_edges or self._resize_start_global is None or self._resize_start_geo is None:
            return
        delta = global_pos - self._resize_start_global
        geo = QRect(self._resize_start_geo)
        min_w, min_h = self.minimumWidth(), self.minimumHeight()
        max_w, max_h = self.maximumWidth(), self.maximumHeight()
        if self._resize_edges & Qt.Edge.LeftEdge:
            geo.setLeft(max(geo.right() - max_w + 1, min(geo.left() + delta.x(), geo.right() - min_w + 1)))
        elif self._resize_edges & Qt.Edge.RightEdge:
            geo.setWidth(max(min_w, min(max_w, geo.width() + delta.x())))
        if self._resize_edges & Qt.Edge.TopEdge:
            geo.setTop(max(geo.bottom() - max_h + 1, min(geo.top() + delta.y(), geo.bottom() - min_h + 1)))
        elif self._resize_edges & Qt.Edge.BottomEdge:
            geo.setHeight(max(min_h, min(max_h, geo.height() + delta.y())))
        self.setGeometry(geo)

    def _end_resize(self, local_pos: QPoint) -> None:
        self._resize_edges = Qt.Edge(0)
        self._resize_start_global = None
        self._resize_start_geo = None
        self._update_resize_cursor(self._hit_test_edges(local_pos))

    def _is_in_title_bar(self, local_pos: QPoint) -> bool:
        card_top = self._card.geometry().top()
        return card_top <= local_pos.y() <= card_top + 46

    def _drag_window_to(self, global_pos: QPoint) -> None:
        if self._is_maximized:
            ratio_x = max(0.15, min(0.85, (global_pos.x() - self.x()) / max(1, self.width())))
            self._restore_from_maximize()
            new_x = int(global_pos.x() - self.width() * ratio_x)
            new_y = global_pos.y() - (self._SHADOW_MARGIN + 22)
            self.move(new_x, new_y)
            self._drag_offset = global_pos - self.frameGeometry().topLeft()
            return
        if self._drag_offset is not None:
            self.move(global_pos - self._drag_offset)

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.HoverMove and not self._resize_edges and self._drag_offset is None:
            pos = event.position().toPoint()  # type: ignore[attr-defined]
            self._update_resize_cursor(self._hit_test_edges(pos))
        elif event.type() == QEvent.Type.HoverLeave and not self._resize_edges:
            self.unsetCursor()
        return super().event(event)

    def eventFilter(self, watched, event: QEvent) -> bool:
        if watched is self._card:
            etype = event.type()
            if etype == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent):
                if event.button() == Qt.MouseButton.LeftButton:
                    local_pos = self._card.mapToParent(event.position().toPoint())
                    edges = self._hit_test_edges(local_pos)
                    if edges:
                        self._begin_resize(edges, event.globalPosition().toPoint())
                        return True
                    if self._is_in_title_bar(local_pos):
                        self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                        return True
            elif etype == QEvent.Type.MouseMove and isinstance(event, QMouseEvent):
                if self._resize_edges and (event.buttons() & Qt.MouseButton.LeftButton):
                    self._perform_resize(event.globalPosition().toPoint())
                    return True
                if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
                    self._drag_window_to(event.globalPosition().toPoint())
                    return True
            elif etype == QEvent.Type.MouseButtonRelease and isinstance(event, QMouseEvent):
                if self._resize_edges:
                    local_pos = self._card.mapToParent(event.position().toPoint())
                    self._end_resize(local_pos)
                    return True
                if self._drag_offset is not None:
                    self._drag_offset = None
                    return True
            elif etype == QEvent.Type.MouseButtonDblClick and isinstance(event, QMouseEvent):
                if event.button() == Qt.MouseButton.LeftButton:
                    local_pos = self._card.mapToParent(event.position().toPoint())
                    if not self._hit_test_edges(local_pos) and self._is_in_title_bar(local_pos):
                        self.toggle_maximize()
                        return True
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            edges = self._hit_test_edges(pos)
            if edges:
                self._begin_resize(edges, event.globalPosition().toPoint())
                event.accept()
                return
            if self._is_in_title_bar(pos):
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
            self._drag_window_to(event.globalPosition().toPoint())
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
