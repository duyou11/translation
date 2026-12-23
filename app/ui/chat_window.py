"""Independent resizable Pure-English AI Chat window reusing lookup, translation, syntax analysis & TTS."""

from __future__ import annotations

import pyperclip
from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QGuiApplication,
    QKeyEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QResizeEvent,
    QTextCursor,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.translator import is_clause_or_sentence_selection, is_primarily_english
from app.ui.icons import (
    create_app_icon,
    create_chat_icon,
    create_copy_icon,
    create_maximize_icon,
    create_mic_icon,
    create_restore_icon,
    create_speaker_icon,
    create_stop_icon,
)
from app.ui.output_edit import AnalysisDrawer, SelectableOutputEdit
from app.ui.styles import CHAT_WINDOW_QSS, apply_drop_shadow


class AutoHeightSelectableEdit(SelectableOutputEdit):
    """SelectableOutputEdit that auto-expands vertically with wrapped text (no nested scrollbar)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent, read_only=True)
        self.setObjectName("BubbleTextEdit")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.set_span_block_background(None)
        self.document().setDocumentMargin(2)
        self.document().documentLayout().documentSizeChanged.connect(self._sync_height)
        self.setMinimumHeight(24)
        self.setFixedHeight(26)

    def _sync_height(self, _size=None) -> None:
        doc_w = max(80, self.viewport().width())
        self.document().setTextWidth(doc_w)
        doc_h = int(self.document().size().height())
        target = max(26, doc_h + 6)
        if self.height() != target:
            self.setFixedHeight(target)
            self.updateGeometry()

    def setPlainText(self, text: str) -> None:  # noqa: N802
        super().setPlainText(text)
        self._sync_height()

    def append_stream_token(self, token: str) -> None:
        super().append_stream_token(token)
        self._sync_height()

    def apply_phrase_spans(self, spans: list) -> None:
        super().apply_phrase_spans(spans)
        self._sync_height()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._sync_height()

    def wheelEvent(self, event: QWheelEvent) -> None:
        # Delegate wheel scrolling to the enclosing chat QScrollArea
        event.ignore()


class ChatInputEdit(QTextEdit):
    """Multi-line English chat composer: Enter sends, Shift+Enter inserts a newline."""

    send_triggered = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("ChatInputEdit")
        self.setAcceptRichText(False)
        self.setPlaceholderText("Type in English… (Enter 发送 · Shift+Enter 换行；不确定怎么说可写中文点「中→英」)")
        self.setMinimumHeight(56)
        self.setMaximumHeight(110)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            mods = event.modifiers()
            if mods & Qt.KeyboardModifier.ShiftModifier:
                super().keyPressEvent(event)
                return
            if self.toPlainText().strip():
                self.send_triggered.emit()
            return

        # When cursor is on the last visual line, pressing Down jumps straight to the very end
        if (
            event.key() == Qt.Key.Key_Down
            and not (event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier))
        ):
            before_pos = self.textCursor().position()
            super().keyPressEvent(event)
            cur = self.textCursor()
            doc_end = max(0, self.document().characterCount() - 1)
            if cur.position() == before_pos and before_pos < doc_end:
                move_mode = (
                    QTextCursor.MoveMode.KeepAnchor
                    if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                    else QTextCursor.MoveMode.MoveAnchor
                )
                cur.movePosition(QTextCursor.MoveOperation.End, move_mode)
                self.setTextCursor(cur)
            return

        super().keyPressEvent(event)


class ChatMessageBubble(QFrame):
    """Single message bubble with word/phrase underlines, inline Chinese translation, analysis & TTS."""

    # (bubble_id, english_text)
    translate_requested = Signal(int, str)
    # (selected_or_full_en, full_en, zh_translation)
    analyze_requested = Signal(str, str, str)
    # (snippet, kind, full_en, zh_translation, global_anchor)
    offline_lookup_requested = Signal(str, str, str, str, QPoint)
    # (bubble_id, english_text)
    speak_requested = Signal(int, str)
    # (bubble_id, selected_english_text)
    selection_changed = Signal(int, str)

    def __init__(self, bubble_id: int, role: str, text: str = "", parent=None) -> None:
        super().__init__(parent)
        self.bubble_id = bubble_id
        self.role = role  # "assistant" | "user"
        self._translation_text = ""
        self._translation_loading = False
        self._is_streaming = False

        self.setObjectName("AiBubbleFrame" if role == "assistant" else "UserBubbleFrame")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.setAutoFillBackground(False)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(9)

        # Header caption with dedicated crisp white pill badge
        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(6)

        role_lbl = QLabel("AI Partner · 纯美语" if role == "assistant" else "You", self)
        role_lbl.setObjectName("BubbleRoleAi" if role == "assistant" else "BubbleRoleUser")
        top_row.addWidget(role_lbl)

        self._status_chip = QLabel("", self)
        self._status_chip.setStyleSheet(
            "color: #334155; font-size: 10.5px; background-color: rgba(255, 255, 255, 210); "
            "border-radius: 6px; padding: 1px 7px;"
        )
        self._status_chip.hide()
        top_row.addWidget(self._status_chip)
        top_row.addStretch(1)
        root.addLayout(top_row)

        # Borderless white reading area whose edges softly melt into the deeper outer gradient
        self._inner_box = QFrame(self)
        self._inner_box.setObjectName("AiBubbleInnerBox" if role == "assistant" else "UserBubbleInnerBox")
        inner_layout = QVBoxLayout(self._inner_box)
        inner_layout.setContentsMargins(10, 7, 10, 7)
        inner_layout.setSpacing(6)

        # English text body (supports word/phrase underlines, click lookup & right-click analysis)
        self.editor = AutoHeightSelectableEdit(self._inner_box)
        self.editor.set_ai_analysis_enabled(True)
        self.editor.set_offline_lookup_enabled(True)
        if text:
            self.editor.setPlainText(text)
        self.editor.selection_text_changed.connect(
            lambda sel: self.selection_changed.emit(self.bubble_id, sel)
        )
        self.editor.analyze_requested.connect(self._on_editor_analyze)
        self.editor.offline_lookup_requested.connect(self._on_editor_lookup)
        inner_layout.addWidget(self.editor)

        # Collapsible inline Chinese translation box inside the white inner reading zone
        self._translation_box = QFrame(self._inner_box)
        self._translation_box.setObjectName("BubbleTranslationBox")
        trans_layout = QVBoxLayout(self._translation_box)
        trans_layout.setContentsMargins(6, 6, 6, 4)
        trans_layout.setSpacing(2)

        trans_caption = QLabel("中文参考译文", self._translation_box)
        trans_caption.setStyleSheet(
            "color: #64748B; font-size: 10.5px; font-weight: 600; background: transparent;"
        )
        trans_layout.addWidget(trans_caption)

        self._translation_label = QLabel("", self._translation_box)
        self._translation_label.setObjectName("BubbleTranslationLabel")
        self._translation_label.setWordWrap(True)
        self._translation_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        trans_layout.addWidget(self._translation_label)
        self._translation_box.hide()
        inner_layout.addWidget(self._translation_box)

        root.addWidget(self._inner_box)

        # Compact action row
        actions = QHBoxLayout()
        actions.setContentsMargins(0, 2, 0, 0)
        actions.setSpacing(5)

        self._translate_btn = QPushButton("译 翻译", self)
        self._translate_btn.setObjectName("BubbleActionBtn")
        self._translate_btn.setToolTip("展开或收起本条英文消息的中文翻译")
        self._translate_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._translate_btn.clicked.connect(self._on_translate_clicked)
        actions.addWidget(self._translate_btn)

        self._analyze_btn = QPushButton("✨ 句段解析", self)
        self._analyze_btn.setObjectName("BubbleActionBtn")
        self._analyze_btn.setToolTip("本地句法彩色标注 + 长难句深度拆解与地道习语")
        self._analyze_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._analyze_btn.clicked.connect(self._on_analyze_clicked)
        actions.addWidget(self._analyze_btn)

        self._speak_btn = QPushButton(" 朗读", self)
        self._speak_btn.setObjectName("BubbleActionBtn")
        self._speak_btn.setIcon(create_speaker_icon(12, "#2563EB"))
        self._speak_btn.setIconSize(QSize(12, 12))
        self._speak_btn.setToolTip("美语朗读本条消息（Kokoro-82M 离线）")
        self._speak_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._speak_btn.clicked.connect(self._on_speak_clicked)
        actions.addWidget(self._speak_btn)

        self._copy_btn = QPushButton(" 复制", self)
        self._copy_btn.setObjectName("BubbleActionBtn")
        self._copy_btn.setIcon(create_copy_icon(11))
        self._copy_btn.setIconSize(QSize(11, 11))
        self._copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._copy_btn.clicked.connect(self._copy_text)
        actions.addWidget(self._copy_btn)

        actions.addStretch(1)
        root.addLayout(actions)

        self._sync_action_availability()

    def english_text(self) -> str:
        return self.editor.toPlainText().strip()

    def paintEvent(self, event) -> None:
        """Paint a rich outer gradient that smoothly melts inward into a borderless white reading zone."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        outer_rect = QRectF(self.rect()).adjusted(0.75, 0.75, -0.75, -0.75)
        clip_path = QPainterPath()
        clip_path.addRoundedRect(outer_rect, 13.0, 13.0)
        painter.save()
        painter.setClipPath(clip_path)

        # 1. Rich outer gradient base (distinct blue-indigo for AI vs fresh emerald-mint for User)
        grad = QLinearGradient(outer_rect.topLeft(), outer_rect.bottomRight())
        if self.role == "assistant":
            grad.setColorAt(0.0, QColor("#C7D7FE"))
            grad.setColorAt(0.5, QColor("#B4D0FE"))
            grad.setColorAt(1.0, QColor("#9EC5FD"))
            border_color = QColor("#6096F8")
        else:
            grad.setColorAt(0.0, QColor("#A7F3D0"))
            grad.setColorAt(0.5, QColor("#86E8BE"))
            grad.setColorAt(1.0, QColor("#6CDCAE"))
            border_color = QColor("#34C98E")

        painter.fillRect(outer_rect, grad)

        # 2. Soft feathered white glow centered on the inner text box (smooth center-white -> edge-deep transition)
        inner_geo = self._inner_box.geometry()
        if inner_geo.isValid():
            inner_rect = QRectF(inner_geo)
            painter.setPen(Qt.PenStyle.NoPen)
            # Layered translucent white halos dissolve the inner edge naturally into the colored frame
            feather_steps = (
                (14.0, 22, 16.0),
                (11.0, 34, 15.0),
                (8.5, 48, 14.0),
                (6.0, 72, 13.0),
                (3.5, 112, 12.0),
                (1.5, 175, 11.0),
            )
            for expand, alpha, radius in feather_steps:
                halo = inner_rect.adjusted(-expand, -expand, expand, expand)
                painter.setBrush(QColor(255, 255, 255, alpha))
                painter.drawRoundedRect(halo, radius, radius)

            # Pure bright white core for effortless English reading & clear phrase underlines
            painter.setBrush(QColor("#FFFFFF"))
            painter.drawRoundedRect(inner_rect, 10.0, 10.0)

        painter.restore()

        # 3. Crisp rounded outer bubble border
        painter.setPen(QPen(border_color, 1.4))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(outer_rect, 13.0, 13.0)
        painter.end()

    def translation_text(self) -> str:
        return self._translation_text.strip()

    def set_streaming(self, streaming: bool) -> None:
        self._is_streaming = streaming
        if streaming:
            self._status_chip.setText("正在思考回复…")
            self._status_chip.show()
        else:
            self._status_chip.hide()
        self._sync_action_availability()

    def append_token(self, token: str) -> None:
        if self._status_chip.isVisible() and self._status_chip.text() == "正在思考回复…":
            self._status_chip.setText("输入中…")
        self.editor.append_stream_token(token)

    def replace_text(self, text: str) -> None:
        self.editor.clear_phrase_spans()
        self.editor.setPlainText(text)
        self._sync_action_availability()

    def show_error(self, message: str) -> None:
        self._is_streaming = False
        self._status_chip.setText("请求失败")
        self._status_chip.show()
        self.editor.set_ai_analysis_enabled(False)
        self.editor.set_offline_lookup_enabled(False)
        self.editor.setPlainText(message)
        self._translate_btn.setEnabled(False)
        self._analyze_btn.setEnabled(False)
        self._speak_btn.setEnabled(False)
        self._copy_btn.setEnabled(bool(message.strip()))

    def apply_phrase_spans(self, spans: list) -> None:
        if spans and is_primarily_english(self.english_text()):
            self.editor.apply_phrase_spans(spans)

    def _sync_action_availability(self) -> None:
        txt = self.english_text()
        has_en = bool(txt and is_primarily_english(txt))
        ready = (not self._is_streaming) and bool(txt)
        self._translate_btn.setEnabled(ready and has_en)
        self._analyze_btn.setEnabled(ready and has_en)
        self._speak_btn.setEnabled(ready and has_en)
        self._copy_btn.setEnabled(ready)
        self.editor.set_ai_analysis_enabled(ready and has_en)
        self.editor.set_offline_lookup_enabled(ready and has_en)

    # Inline translation hooks
    def _on_translate_clicked(self) -> None:
        if self._translation_loading:
            return
        if self._translation_text:
            will_show = not self._translation_box.isVisible()
            self._translation_box.setVisible(will_show)
            self._set_translate_btn_active(will_show)
            return
        text = self.english_text()
        if not text:
            return
        self.start_translation_loading()
        self.translate_requested.emit(self.bubble_id, text)

    def start_translation_loading(self) -> None:
        self._translation_loading = True
        self._translation_text = ""
        self._translation_label.setText("正在翻译为中文…")
        self._translation_box.show()
        self._translate_btn.setText("翻译中…")
        self._set_translate_btn_active(True)

    def append_translation_token(self, token: str) -> None:
        if self._translation_label.text() == "正在翻译为中文…":
            self._translation_label.setText(token)
        else:
            self._translation_label.setText(self._translation_label.text() + token)

    def finish_translation(self, full_text: str) -> None:
        self._translation_loading = False
        self._translation_text = (full_text or self._translation_label.text()).strip()
        if self._translation_text:
            self._translation_label.setText(self._translation_text)
            self._translation_box.show()
            self._set_translate_btn_active(True)
        else:
            self._translation_box.hide()
            self._set_translate_btn_active(False)

    def show_translation_error(self, message: str) -> None:
        self._translation_loading = False
        self._translation_text = ""
        self._translation_label.setText(f"翻译失败：{message}")
        self._translation_box.show()
        self._translate_btn.setText("译 重试")
        self._set_translate_btn_active(False)

    def _set_translate_btn_active(self, active: bool) -> None:
        if not self._translation_loading:
            self._translate_btn.setText("收起译文" if active and self._translation_text else "译 翻译")
        self._translate_btn.setProperty("active", active)
        self._translate_btn.style().unpolish(self._translate_btn)
        self._translate_btn.style().polish(self._translate_btn)

    # Analysis / lookup / TTS / copy hooks
    def _on_analyze_clicked(self) -> None:
        full_en = self.english_text()
        if not full_en:
            return
        sel = self.editor.selected_clean_text()
        target = sel if (sel and is_primarily_english(sel) and is_clause_or_sentence_selection(sel)) else full_en
        self.analyze_requested.emit(target, full_en, self._translation_text)

    def _on_editor_analyze(self, snippet: str) -> None:
        full_en = self.english_text()
        if snippet.strip():
            self.analyze_requested.emit(snippet.strip(), full_en, self._translation_text)

    def _on_editor_lookup(self, snippet: str, kind: str, anchor: QPoint) -> None:
        if snippet.strip():
            self.offline_lookup_requested.emit(
                snippet.strip(), kind, self.english_text(), self._translation_text, anchor
            )

    def _on_speak_clicked(self) -> None:
        sel = self.editor.selected_clean_text()
        target = sel if (sel and is_primarily_english(sel)) else self.english_text()
        if target:
            self.speak_requested.emit(self.bubble_id, target)

    def set_speaking_state(self, state: str) -> None:
        if state == "loading":
            self._speak_btn.setIcon(create_speaker_icon(12, "#94A3B8"))
            self._speak_btn.setText(" 合成中…")
        elif state == "playing":
            self._speak_btn.setIcon(create_stop_icon(10, "#DC2626"))
            self._speak_btn.setText(" 停止")
        else:
            self._speak_btn.setIcon(create_speaker_icon(12, "#2563EB"))
            self._speak_btn.setText(" 朗读")

    def _copy_text(self) -> None:
        text = self.english_text()
        if not text:
            return
        try:
            pyperclip.copy(text)
            self._copy_btn.setText(" 已复制")
            QTimer.singleShot(1300, lambda: self._copy_btn.setText(" 复制"))
        except Exception:
            pass


class EnglishChatWindow(QWidget):
    """Independent manually-resizable pure-English AI chat window.

    Behavior guarantees:
    - Never auto-dismisses when clicking outside or pressing Escape.
    - Clicking top-right Close hides the window while preserving in-memory conversation history.
    - Clicking Minimize minimizes to the Windows taskbar while preserving history.
    - History lives strictly in memory and is discarded only when the entire translator app exits.
    """

    # User chose Option 1: AI picks a topic & opens conversation
    topic_start_requested = Signal()
    # User sent a new message; emits full OpenAI-format history list
    message_send_requested = Signal(list)
    stop_generation_requested = Signal()
    # Translate a bubble's English content to Chinese: (bubble_id, english_text)
    bubble_translate_requested = Signal(int, str)
    # Translate user's Chinese draft in the input box into English
    draft_translate_requested = Signal(str)
    # Path B: Push-to-talk microphone utterance input
    mic_toggle_requested = Signal()
    # Reuse app's 2-phase syntax analysis & offline word/phrase lookup & Kokoro TTS
    analysis_requested = Signal(str, str, str)
    analysis_cancelled = Signal()
    offline_lookup_requested = Signal(str, str, str, str, QPoint)
    bubble_speak_requested = Signal(int, str)
    analysis_speak_requested = Signal(str)
    idiom_speak_requested = Signal(str)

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

        # In-memory session state (never persisted to disk; cleared only when the app exits)
        self._history: list[dict[str, str]] = []
        self._bubbles: dict[int, ChatMessageBubble] = {}
        self._next_bubble_id = 1
        self._active_ai_bubble_id: int | None = None
        self._is_generating = False
        self._is_translating_draft = False
        self._effective_mode = "ai"
        self._selected_bubble_id: int | None = None
        self._selected_snippet = ""

        # Independent top-level window (never auto-closes on focus loss)
        self.setWindowFlags(
            Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMouseTracking(True)
        self.setWindowTitle("纯英语 AI 对话练习 · 地道美语翻译")
        self.setWindowIcon(create_app_icon(64))

        self._build_ui()
        self.setStyleSheet(CHAT_WINDOW_QSS)
        self.setMinimumSize(460, 460)
        self.resize(620, 660)

    def _build_ui(self) -> None:
        self._outer_layout = QVBoxLayout(self)
        m = self._SHADOW_MARGIN
        self._outer_layout.setContentsMargins(m, m, m, m)

        self._card = QWidget(self)
        self._card.setObjectName("ChatCard")
        self._card.setProperty("maximized", False)
        self._card.setMouseTracking(True)
        self._card.installEventFilter(self)
        self._shadow = apply_drop_shadow(self._card, blur_radius=26, offset_y=8, alpha=48)
        self._outer_layout.addWidget(self._card)

        root = QVBoxLayout(self._card)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        # ---- Header bar (draggable, double-click to maximize) ----
        header = QHBoxLayout()
        header.setSpacing(7)

        icon_lbl = QLabel(self._card)
        icon_lbl.setPixmap(create_chat_icon(20, "#2563EB").pixmap(QSize(20, 20)))
        header.addWidget(icon_lbl)

        title_lbl = QLabel("纯英语 AI 对话练习", self._card)
        title_lbl.setObjectName("ChatTitleLabel")
        header.addWidget(title_lbl)

        self._model_badge = QLabel("在线 AI", self._card)
        self._model_badge.setObjectName("ChatModelBadge")
        self._model_badge.setProperty("fallback", False)
        header.addWidget(self._model_badge)

        header.addStretch(1)

        self._back_welcome_btn = QPushButton("← 重选方式", self._card)
        self._back_welcome_btn.setObjectName("BubbleActionBtn")
        self._back_welcome_btn.setToolTip("返回选择由模型开话题或自行开启对话")
        self._back_welcome_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._back_welcome_btn.clicked.connect(self._return_to_welcome_if_empty)
        self._back_welcome_btn.hide()
        header.addWidget(self._back_welcome_btn)

        min_btn = QPushButton("—", self._card)
        min_btn.setObjectName("TitleIconBtn")
        min_btn.setFixedSize(28, 28)
        min_btn.setToolTip("最小化窗口（保留对话记录）")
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
        close_btn.setToolTip("隐藏对话窗口（本次运行期间保留聊天内容，退出程序后清空）")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.hide)
        header.addWidget(close_btn)

        root.addLayout(header)

        # ---- Stacked content: Page 0 (2-Option Entry) | Page 1 (Chat Workspace) ----
        self._stack = QStackedWidget(self._card)
        self._stack.addWidget(self._build_welcome_page())
        self._stack.addWidget(self._build_chat_page())
        self._stack.setCurrentIndex(0)
        root.addWidget(self._stack, 1)

        # ---- Footer hint ----
        footer = QHBoxLayout()
        footer.setContentsMargins(2, 0, 2, 0)
        self._status_label = QLabel(
            "纯英语对话 · 支持单击下划线查词、一键中文翻译、句段解析与美语朗读 · 拖拽边框可自由调整大小",
            self._card,
        )
        self._status_label.setObjectName("ChatStatusHint")
        footer.addWidget(self._status_label)
        footer.addStretch(1)
        root.addLayout(footer)

    def _build_welcome_page(self) -> QWidget:
        page = QWidget(self._card)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(22, 24, 22, 20)
        layout.setSpacing(16)

        layout.addStretch(1)

        heading = QLabel("开始一场纯英语对话练习", page)
        heading.setObjectName("WelcomeHeading")
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(heading)

        self._welcome_sub = QLabel(
            "全程使用地道美式英语交流，对话中可随时一键翻译、单击下划线离线查词、拆解长难句与离线朗读。",
            page,
        )
        self._welcome_sub.setObjectName("WelcomeSub")
        self._welcome_sub.setWordWrap(True)
        self._welcome_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._welcome_sub)

        # Option 1 Card: Model initiates topic & info
        opt1_card = QFrame(page)
        opt1_card.setObjectName("WelcomeOptionCard")
        opt1_layout = QVBoxLayout(opt1_card)
        opt1_layout.setContentsMargins(18, 16, 18, 16)
        opt1_layout.setSpacing(8)

        opt1_title = QLabel("🎲 选项一 · 由模型选择话题并开聊", opt1_card)
        opt1_title.setObjectName("OptionCardTitle")
        opt1_layout.addWidget(opt1_title)

        opt1_desc = QLabel(
            "由当前在线大模型或本地 Ollama 自动挑选一个有趣的话题，提供背景信息并用纯英语向你抛出开场问题，轻松破冰。",
            opt1_card,
        )
        opt1_desc.setObjectName("OptionCardDesc")
        opt1_desc.setWordWrap(True)
        opt1_layout.addWidget(opt1_desc)

        opt1_btn_row = QHBoxLayout()
        opt1_btn_row.addStretch(1)
        self._opt1_btn = QPushButton("让模型发起话题 →", opt1_card)
        self._opt1_btn.setObjectName("OptionStartBtn")
        self._opt1_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._opt1_btn.clicked.connect(self._on_choose_model_topic)
        opt1_btn_row.addWidget(self._opt1_btn)
        opt1_layout.addLayout(opt1_btn_row)
        layout.addWidget(opt1_card)

        # Option 2 Card: User starts directly
        opt2_card = QFrame(page)
        opt2_card.setObjectName("WelcomeOptionCard")
        opt2_layout = QVBoxLayout(opt2_card)
        opt2_layout.setContentsMargins(18, 16, 18, 16)
        opt2_layout.setSpacing(8)

        opt2_title = QLabel("✍️ 选项二 · 直接进入，由我开始对话", opt2_card)
        opt2_title.setObjectName("OptionCardTitle")
        opt2_layout.addWidget(opt2_title)

        opt2_desc = QLabel(
            "直接进入对话界面，由你自由输入想聊的英文主题或日常想法（卡壳时也可在输入框写中文点「中→英」辅助转换）。",
            opt2_card,
        )
        opt2_desc.setObjectName("OptionCardDesc")
        opt2_desc.setWordWrap(True)
        opt2_layout.addWidget(opt2_desc)

        opt2_btn_row = QHBoxLayout()
        opt2_btn_row.addStretch(1)
        self._opt2_btn = QPushButton("直接进入对话 →", opt2_card)
        self._opt2_btn.setObjectName("OptionSecondaryBtn")
        self._opt2_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._opt2_btn.clicked.connect(self._on_choose_user_start)
        opt2_btn_row.addWidget(self._opt2_btn)
        opt2_layout.addLayout(opt2_btn_row)
        layout.addWidget(opt2_card)

        layout.addStretch(2)
        return page

    def _build_chat_page(self) -> QWidget:
        page = QWidget(self._card)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # Vertical splitter: Top = scrollable chat history, Bottom = collapsible AnalysisDrawer
        self._splitter = QSplitter(Qt.Orientation.Vertical, page)
        self._splitter.setChildrenCollapsible(False)

        self._scroll = QScrollArea(self._splitter)
        self._scroll.setObjectName("ChatScrollArea")
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._messages_container = QWidget()
        self._messages_container.setObjectName("ChatScrollBody")
        self._messages_layout = QVBoxLayout(self._messages_container)
        self._messages_layout.setContentsMargins(12, 12, 12, 12)
        self._messages_layout.setSpacing(10)

        self._empty_chat_hint = QLabel(
            "💬 已进入纯英语自由对话模式 — 在下方输入你的第一句英文即可开始交流。",
            self._messages_container,
        )
        self._empty_chat_hint.setWordWrap(True)
        self._empty_chat_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_chat_hint.setStyleSheet("color: #64748B; font-size: 12.5px; padding: 28px 14px;")
        self._messages_layout.addWidget(self._empty_chat_hint)
        self._messages_layout.addStretch(1)

        self._scroll.setWidget(self._messages_container)
        self._splitter.addWidget(self._scroll)

        self._analysis_drawer = AnalysisDrawer(self._splitter)
        self._analysis_drawer.collapsed.connect(self._on_analysis_collapsed)
        self._analysis_drawer.speak_requested.connect(self.analysis_speak_requested.emit)
        self._analysis_drawer.idiom_speak_requested.connect(self.idiom_speak_requested.emit)
        self._splitter.addWidget(self._analysis_drawer)
        self._splitter.setStretchFactor(0, 3)
        self._splitter.setStretchFactor(1, 2)

        layout.addWidget(self._splitter, 1)

        # Instant selection pill for clause/sentence drag-selection inside any bubble
        self._selection_pill = QPushButton(page)
        self._selection_pill.setObjectName("AnalyzePillBtn")
        self._selection_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self._selection_pill.clicked.connect(self._on_selection_pill_clicked)
        self._selection_pill.hide()
        layout.addWidget(self._selection_pill)

        # Bottom input bar wrapped in a subtle gradient shell framing the crisp white input box
        composer_frame = QFrame(page)
        composer_frame.setObjectName("ChatComposerFrame")
        composer_frame.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        composer_row = QHBoxLayout(composer_frame)
        composer_row.setContentsMargins(10, 9, 10, 9)
        composer_row.setSpacing(9)

        self._input_edit = ChatInputEdit(composer_frame)
        self._input_edit.textChanged.connect(self._sync_composer_buttons)
        self._input_edit.send_triggered.connect(self._on_send_clicked)
        composer_row.addWidget(self._input_edit, 1)

        btn_col = QVBoxLayout()
        btn_col.setSpacing(6)

        self._send_btn = QPushButton("发送 Send", composer_frame)
        self._send_btn.setObjectName("ChatSendBtn")
        self._send_btn.setProperty("stop_mode", False)
        self._send_btn.setFixedHeight(32)
        self._send_btn.setMinimumWidth(118)
        self._send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._send_btn.setEnabled(False)
        self._send_btn.clicked.connect(self._on_send_or_stop_clicked)
        btn_col.addWidget(self._send_btn)

        sub_btn_row = QHBoxLayout()
        sub_btn_row.setContentsMargins(0, 0, 0, 0)
        sub_btn_row.setSpacing(5)

        self._mic_btn = QPushButton(" 语音", composer_frame)
        self._mic_btn.setObjectName("ChatMicBtn")
        self._mic_btn.setProperty("recording", False)
        self._mic_btn.setFixedHeight(28)
        self._mic_btn.setIcon(create_mic_icon(13, "#047857"))
        self._mic_btn.setIconSize(QSize(13, 13))
        self._mic_btn.setToolTip("点击开始说英文，说完再次点击离线转写并填入输入框（自动暂停朗读防回声）")
        self._mic_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mic_btn.clicked.connect(self.mic_toggle_requested.emit)
        sub_btn_row.addWidget(self._mic_btn)

        self._draft_translate_btn = QPushButton("中→英", composer_frame)
        self._draft_translate_btn.setObjectName("DraftTranslateBtn")
        self._draft_translate_btn.setFixedHeight(28)
        self._draft_translate_btn.setToolTip("把输入框里的中文草稿翻译为地道美式英语，确认后再发送")
        self._draft_translate_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._draft_translate_btn.setEnabled(False)
        self._draft_translate_btn.clicked.connect(self._on_draft_translate_clicked)
        sub_btn_row.addWidget(self._draft_translate_btn)

        btn_col.addLayout(sub_btn_row)
        btn_col.addStretch(1)
        composer_row.addLayout(btn_col)
        layout.addWidget(composer_frame)

        return page

    # ------------------------------------------------------------------
    # Public window lifecycle & model badge sync
    # ------------------------------------------------------------------
    def sync_configured_model(self, translation_mode: str, online_model: str, ollama_model: str) -> None:
        if translation_mode == "ollama":
            self._effective_mode = "ollama"
            self._set_model_badge(f"本地 Ollama · {ollama_model or 'qwen2.5'}", fallback=False)
        elif translation_mode == "argos":
            self._effective_mode = "ollama"
            self._set_model_badge("自动使用可用大模型（对话）", fallback=True)
        else:
            self._effective_mode = "ai"
            self._set_model_badge(f"在线 AI · {online_model or 'AI'}", fallback=False)

    def apply_effective_mode(self, effective_mode: str, is_fallback: bool, label: str) -> None:
        self._effective_mode = effective_mode
        self._set_model_badge(label, fallback=is_fallback)
        if is_fallback:
            self._status_label.setText(f"{label} · 纯英语对话进行中")

    def _set_model_badge(self, text: str, fallback: bool = False) -> None:
        self._model_badge.setText(text)
        self._model_badge.setProperty("fallback", fallback)
        self._model_badge.style().unpolish(self._model_badge)
        self._model_badge.style().polish(self._model_badge)

    @property
    def effective_mode(self) -> str:
        return self._effective_mode

    def show_and_focus(self) -> None:
        if not self._positioned_once:
            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                geo = screen.availableGeometry()
                x = geo.center().x() - self.width() // 2 + 40
                y = geo.center().y() - self.height() // 2 + 20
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
        if self._stack.currentIndex() == 1:
            self._input_edit.setFocus()

    def prepare_for_app_exit(self) -> None:
        """Called ONLY when the entire translator application exits."""
        self._allow_real_close = True
        self._history.clear()
        self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._allow_real_close:
            super().closeEvent(event)
            return
        # Manual close hides the window WITHOUT discarding in-memory chat history
        event.ignore()
        self.hide()

    # ------------------------------------------------------------------
    # Welcome mode choices
    # ------------------------------------------------------------------
    def _on_choose_model_topic(self) -> None:
        self._stack.setCurrentIndex(1)
        self._empty_chat_hint.hide()
        self._back_welcome_btn.hide()
        self.topic_start_requested.emit()

    def _on_choose_user_start(self) -> None:
        self._stack.setCurrentIndex(1)
        self._empty_chat_hint.setVisible(not self._history)
        self._back_welcome_btn.setVisible(not self._history and not self._is_generating)
        self._input_edit.setFocus()

    def _return_to_welcome_if_empty(self) -> None:
        if not self._history and not self._is_generating:
            self._back_welcome_btn.hide()
            self._stack.setCurrentIndex(0)

    # ------------------------------------------------------------------
    # Chat messaging, streaming & bubble management
    # ------------------------------------------------------------------
    def _append_bubble(self, role: str, text: str = "") -> ChatMessageBubble:
        self._empty_chat_hint.hide()
        self._back_welcome_btn.hide()

        bubble_id = self._next_bubble_id
        self._next_bubble_id += 1

        bubble = ChatMessageBubble(bubble_id, role, text, self._messages_container)
        bubble.translate_requested.connect(self.bubble_translate_requested.emit)
        bubble.analyze_requested.connect(self.analysis_requested.emit)
        bubble.offline_lookup_requested.connect(self.offline_lookup_requested.emit)
        bubble.speak_requested.connect(self.bubble_speak_requested.emit)
        bubble.selection_changed.connect(self._on_bubble_selection_changed)
        self._bubbles[bubble_id] = bubble

        row_wrap = QWidget(self._messages_container)
        row_wrap.setObjectName("ChatRowWrap")
        row_wrap.setStyleSheet("QWidget#ChatRowWrap { background: transparent; }")
        row_layout = QHBoxLayout(row_wrap)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(0)

        if role == "assistant":
            row_layout.addWidget(bubble, 9)
            row_layout.addStretch(1)
        else:
            row_layout.addStretch(2)
            row_layout.addWidget(bubble, 8)

        # Insert right before the trailing stretch
        insert_idx = max(0, self._messages_layout.count() - 1)
        self._messages_layout.insertWidget(insert_idx, row_wrap)
        self._scroll_to_bottom()
        return bubble

    def _scroll_to_bottom(self) -> None:
        QTimer.singleShot(
            0,
            lambda: self._scroll.verticalScrollBar().setValue(self._scroll.verticalScrollBar().maximum()),
        )

    def _on_send_or_stop_clicked(self) -> None:
        if self._is_generating:
            self.stop_generation_requested.emit()
            return
        self._on_send_clicked()

    def _on_send_clicked(self) -> None:
        if self._is_generating or self._is_translating_draft:
            return
        text = self._input_edit.toPlainText().strip()
        if not text:
            return

        self._input_edit.clear()
        self._selection_pill.hide()
        user_bubble = self._append_bubble("user", text)
        self._history.append({"role": "user", "content": text})
        self._sync_composer_buttons()
        self.message_send_requested.emit(list(self._history))
        return user_bubble

    def last_user_bubble_id(self) -> int | None:
        for bid in reversed(list(self._bubbles.keys())):
            if self._bubbles[bid].role == "user":
                return bid
        return None

    def begin_assistant_reply(self) -> int:
        self._is_generating = True
        self._selection_pill.hide()
        bubble = self._append_bubble("assistant", "")
        bubble.set_streaming(True)
        self._active_ai_bubble_id = bubble.bubble_id
        self._set_send_btn_stop_mode(True)
        self._status_label.setText("正在生成纯英语回复…")
        return bubble.bubble_id

    def append_assistant_token(self, token: str) -> None:
        if self._active_ai_bubble_id is None:
            return
        bubble = self._bubbles.get(self._active_ai_bubble_id)
        if bubble is not None:
            bubble.append_token(token)
            self._scroll_to_bottom()

    def replace_assistant_text(self, clean_text: str) -> None:
        if self._active_ai_bubble_id is None:
            return
        bubble = self._bubbles.get(self._active_ai_bubble_id)
        if bubble is not None:
            bubble.replace_text(clean_text)

    def finish_assistant_reply(self, full_text: str, effective_mode: str) -> int | None:
        self._is_generating = False
        self._effective_mode = effective_mode
        self._set_send_btn_stop_mode(False)

        bid = self._active_ai_bubble_id
        self._active_ai_bubble_id = None
        if bid is not None and bid in self._bubbles:
            bubble = self._bubbles[bid]
            if full_text and not bubble.english_text():
                bubble.replace_text(full_text)
            bubble.set_streaming(False)
            final_text = bubble.english_text()
            if final_text:
                self._history.append({"role": "assistant", "content": final_text})

        self._status_label.setText("回复完成 · 单击英文下划线可离线查词，点「译 翻译」或「✨ 句段解析」随时辅助理解")
        self._sync_composer_buttons()
        self._input_edit.setFocus()
        self._scroll_to_bottom()
        return bid

    def handle_generation_stopped(self) -> int | None:
        self._is_generating = False
        self._set_send_btn_stop_mode(False)
        bid = self._active_ai_bubble_id
        self._active_ai_bubble_id = None
        if bid is not None and bid in self._bubbles:
            bubble = self._bubbles[bid]
            bubble.set_streaming(False)
            partial = bubble.english_text()
            if partial:
                self._history.append({"role": "assistant", "content": partial})
            else:
                bubble.show_error("（已手动停止生成）")
        self._status_label.setText("已停止生成 · 可继续输入对话")
        self._sync_composer_buttons()
        return bid

    def show_assistant_error(self, message: str) -> None:
        self._is_generating = False
        self._set_send_btn_stop_mode(False)
        bid = self._active_ai_bubble_id
        self._active_ai_bubble_id = None
        if bid is not None and bid in self._bubbles:
            self._bubbles[bid].show_error(message)
        self._status_label.setText("对话请求失败，请检查模型连接或 API 配置")
        self._sync_composer_buttons()

    def apply_bubble_phrase_spans(self, bubble_id: int, spans: list) -> None:
        bubble = self._bubbles.get(bubble_id)
        if bubble is not None and spans:
            bubble.apply_phrase_spans(spans)

    # Inline bubble Chinese translation hooks
    def append_bubble_translation_token(self, bubble_id: int, token: str) -> None:
        bubble = self._bubbles.get(bubble_id)
        if bubble is not None:
            bubble.append_translation_token(token)

    def finish_bubble_translation(self, bubble_id: int, full_text: str) -> None:
        bubble = self._bubbles.get(bubble_id)
        if bubble is not None:
            bubble.finish_translation(full_text)

    def show_bubble_translation_error(self, bubble_id: int, message: str) -> None:
        bubble = self._bubbles.get(bubble_id)
        if bubble is not None:
            bubble.show_translation_error(message)

    # Draft Chinese -> English helper hooks
    def _on_draft_translate_clicked(self) -> None:
        if self._is_generating or self._is_translating_draft:
            return
        draft = self._input_edit.toPlainText().strip()
        if not draft:
            return
        self._is_translating_draft = True
        self._draft_translate_btn.setText("翻译中…")
        self._draft_translate_btn.setEnabled(False)
        self._send_btn.setEnabled(False)
        self._status_label.setText("正在将输入框内容转换为地道美式英语…")
        self.draft_translate_requested.emit(draft)

    def finish_draft_translation(self, english_text: str) -> None:
        self._is_translating_draft = False
        self._draft_translate_btn.setText("中→英")
        if english_text.strip():
            self._input_edit.setPlainText(english_text.strip())
            cursor = self._input_edit.textCursor()
            cursor.movePosition(cursor.MoveOperation.End)
            self._input_edit.setTextCursor(cursor)
            self._status_label.setText("已转换为地道美语 · 按 Enter 直接发送，或微调后再发送")
        self._sync_composer_buttons()
        self._input_edit.setFocus()

    def show_draft_translation_error(self, message: str) -> None:
        self._is_translating_draft = False
        self._draft_translate_btn.setText("中→英")
        self._status_label.setText(f"输入框翻译失败：{message.splitlines()[0]}")
        self._sync_composer_buttons()

    def _set_send_btn_stop_mode(self, stop_mode: bool) -> None:
        self._send_btn.setProperty("stop_mode", stop_mode)
        if stop_mode:
            self._send_btn.setText("停止 Stop")
            self._send_btn.setEnabled(True)
            self._draft_translate_btn.setEnabled(False)
        else:
            self._send_btn.setText("发送 Send")
        self._send_btn.style().unpolish(self._send_btn)
        self._send_btn.style().polish(self._send_btn)

    def _sync_composer_buttons(self) -> None:
        if self._is_generating or self._is_translating_draft:
            return
        has_text = bool(self._input_edit.toPlainText().strip())
        self._send_btn.setEnabled(has_text)
        self._draft_translate_btn.setEnabled(has_text)

    # ------------------------------------------------------------------
    # Selection pill, AnalysisDrawer & TTS state hooks
    # ------------------------------------------------------------------
    def _on_bubble_selection_changed(self, bubble_id: int, selected: str) -> None:
        if selected and is_primarily_english(selected) and is_clause_or_sentence_selection(selected):
            self._selected_bubble_id = bubble_id
            self._selected_snippet = selected
            preview = " ".join(selected.split())
            if len(preview) > 30:
                preview = preview[:30] + "…"
            self._selection_pill.setText(f"✨ AI 句段解析所选「{preview}」")
            self._selection_pill.show()
        elif bubble_id == self._selected_bubble_id:
            self._selected_bubble_id = None
            self._selected_snippet = ""
            self._selection_pill.hide()

    def _on_selection_pill_clicked(self) -> None:
        if not self._selected_snippet:
            return
        bubble = self._bubbles.get(self._selected_bubble_id or -1)
        full_en = bubble.english_text() if bubble is not None else self._selected_snippet
        zh_ctx = bubble.translation_text() if bubble is not None else ""
        self.analysis_requested.emit(self._selected_snippet, full_en, zh_ctx)

    def start_analysis_loading(self, target_text: str) -> None:
        self._selection_pill.hide()
        was_visible = self._analysis_drawer.isVisible()
        self._analysis_drawer.start_loading(target_text)
        if not was_visible:
            total_h = max(320, self._splitter.height())
            self._splitter.setSizes([int(total_h * 0.56), int(total_h * 0.44)])
        self._status_label.setText("正在生成英文句段彩色结构标注…")

    def show_analysis_syntax(self, english_text: str, segments: list) -> None:
        self._analysis_drawer.show_syntax_immediate(english_text, segments)
        self._status_label.setText("句法结构标注完成（本地引擎） · 正在生成长难句拆解与地道习语…")

    def show_analysis_enrichment(
        self, complex_sentences: list, idioms: list, notes: list, error_note: str = ""
    ) -> None:
        self._analysis_drawer.apply_enrichment(complex_sentences, idioms, notes, error_note=error_note)
        self._status_label.setText("句法标注、长难句拆解与习语点评完成 · 悬停彩色下划线可看修饰说明")

    def show_analysis_result(self, english_text: str, segments: list, idioms: list, notes: list) -> None:
        self._analysis_drawer.show_structured_result(english_text, segments, idioms, notes)
        self._status_label.setText("句段结构标注完成")

    def show_analysis_error(self, message: str) -> None:
        self._analysis_drawer.show_error(message)
        self._status_label.setText("句段结构标注失败")

    def _on_analysis_collapsed(self) -> None:
        self.analysis_cancelled.emit()

    def set_bubble_speaking_state(self, bubble_id: int, state: str) -> None:
        bubble = self._bubbles.get(bubble_id)
        if bubble is not None:
            bubble.set_speaking_state(state)

    def set_analysis_speaking_state(self, state: str) -> None:
        self._analysis_drawer.set_speaking_state(state)

    def show_status_message(self, message: str) -> None:
        self._status_label.setText(message)

    def set_mic_state(self, state: str) -> None:
        is_rec = state == "recording"
        is_trans = state == "transcribing"
        self._mic_btn.setProperty("recording", is_rec)
        self._mic_btn.setEnabled(not is_trans)
        if is_rec:
            self._mic_btn.setIcon(create_stop_icon(10, "#DC2626"))
            self._mic_btn.setText(" 停止")
        elif is_trans:
            self._mic_btn.setIcon(create_mic_icon(13, "#94A3B8"))
            self._mic_btn.setText(" 转写中")
        else:
            self._mic_btn.setIcon(create_mic_icon(13, "#047857"))
            self._mic_btn.setText(" 语音")
        self._mic_btn.style().unpolish(self._mic_btn)
        self._mic_btn.style().polish(self._mic_btn)

    def insert_transcribed_text(self, english_text: str) -> None:
        cleaned = english_text.strip()
        if not cleaned:
            return
        if self._stack.currentIndex() == 0:
            self._stack.setCurrentIndex(1)
            self._empty_chat_hint.setVisible(not self._history)
        existing = self._input_edit.toPlainText().strip()
        combined = f"{existing} {cleaned}".strip() if existing else cleaned
        self._input_edit.setPlainText(combined)
        cursor = self._input_edit.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self._input_edit.setTextCursor(cursor)
        self._sync_composer_buttons()
        self._input_edit.setFocus()
        self._status_label.setText("语音转写完成 · 确认后按 Enter 发送")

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
            new_left = geo.left() + delta.x()
            min_left = geo.right() - max_w + 1
            max_left = geo.right() - min_w + 1
            geo.setLeft(max(min_left, min(new_left, max_left)))
        elif self._resize_edges & Qt.Edge.RightEdge:
            geo.setWidth(max(min_w, min(max_w, geo.width() + delta.x())))

        if self._resize_edges & Qt.Edge.TopEdge:
            new_top = geo.top() + delta.y()
            min_top = geo.bottom() - max_h + 1
            max_top = geo.bottom() - min_h + 1
            geo.setTop(max(min_top, min(new_top, max_top)))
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
