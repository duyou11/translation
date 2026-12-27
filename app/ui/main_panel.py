"""Main frameless vertical input/output translation panel with edge resizing, maximize & AI analysis."""

from __future__ import annotations

from pathlib import Path

import pyperclip
from PySide6.QtCore import QEvent, QMimeData, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QDragEnterEvent,
    QDropEvent,
    QGuiApplication,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QResizeEvent,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.ocr_engine import SUPPORTED_IMAGE_EXTENSIONS, qimage_to_png_bytes
from app.translator import is_clause_or_sentence_selection, is_primarily_english
from app.ui.icons import (
    create_app_icon,
    create_chat_icon,
    create_copy_icon,
    create_image_icon,
    create_maximize_icon,
    create_mic_icon,
    create_restore_icon,
    create_settings_icon,
    create_snip_icon,
    create_speaker_icon,
    create_stop_icon,
    create_waveform_icon,
)
from app.ui.output_edit import AnalysisDrawer, SelectableOutputEdit
from app.ui.styles import FONT_FAMILY, MAIN_PANEL_QSS, apply_drop_shadow, clamp_point_to_screen


class DirectionFlyoutPopup(QWidget):
    """Compact pop-out strip appearing to the right of '>' with 中译英 / 英译中 options."""

    direction_selected = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)

        box = QWidget(self)
        box.setObjectName("PanelDirFlyout")
        box.setStyleSheet(
            f"""
            QWidget#PanelDirFlyout {{
                background-color: #FFFFFF;
                border: 1px solid #CBD5E1;
                border-radius: 9px;
            }}
            QPushButton {{
                background-color: transparent;
                color: #0F172A;
                border: none;
                border-radius: 6px;
                font-family: {FONT_FAMILY};
                font-size: 12px;
                font-weight: 600;
                padding: 5px 11px;
            }}
            QPushButton:hover {{
                background-color: #EFF6FF;
                color: #1D4ED8;
            }}
            QPushButton:pressed {{
                background-color: #DBEAFE;
                color: #1E40AF;
            }}
            """
        )
        apply_drop_shadow(box, blur_radius=16, offset_y=4, alpha=55)
        outer.addWidget(box)

        col = QVBoxLayout(box)
        col.setContentsMargins(4, 4, 4, 4)
        col.setSpacing(2)

        self.zh_to_en_btn = QPushButton("中译英", box)
        self.zh_to_en_btn.setFixedHeight(26)
        self.zh_to_en_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.zh_to_en_btn.clicked.connect(lambda: self._choose("zh_to_en"))
        col.addWidget(self.zh_to_en_btn)

        self.en_to_zh_btn = QPushButton("英译中", box)
        self.en_to_zh_btn.setFixedHeight(26)
        self.en_to_zh_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.en_to_zh_btn.clicked.connect(lambda: self._choose("en_to_zh"))
        col.addWidget(self.en_to_zh_btn)

        self.adjustSize()

    def show_right_of(self, anchor_widget: QWidget) -> None:
        mid_right = anchor_widget.mapToGlobal(QPoint(anchor_widget.width(), anchor_widget.height() // 2))
        desired = QPoint(mid_right.x() + 2, mid_right.y() - self.height() // 2)
        target = clamp_point_to_screen(desired, self.size(), margin=8)
        self.move(target)
        self.show()
        self.raise_()

    def _choose(self, direction: str) -> None:
        self.hide()
        self.direction_selected.emit(direction)


class SourceTextEdit(SelectableOutputEdit):
    """Editable input QTextEdit with bottom-right [翻译 Translate | >], image paste/drop OCR & span lookup."""

    # Emits "auto" | "zh_to_en" | "en_to_zh"
    submit_requested = Signal(str)
    image_pasted = Signal(QImage)
    image_file_dropped = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent, read_only=False)
        self.setObjectName("SourceInput")
        self.setAcceptRichText(False)
        self.setAcceptDrops(True)
        self.setPlaceholderText("输入中文或英文，或直接 Ctrl+V 粘贴截图 / 拖入图片识字翻译（Ctrl+Enter 快速翻译）…")
        self.set_ai_analysis_enabled(False)
        self.set_offline_lookup_enabled(False)
        self.textChanged.connect(self._on_user_text_edited)

        self._btn_container = QWidget(self)
        self._btn_container.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        btn_row = QHBoxLayout(self._btn_container)
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(0)

        self.translate_button = QPushButton("翻译 Translate", self._btn_container)
        self.translate_button.setObjectName("InlineTranslateBtn")
        self.translate_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.translate_button.setFixedHeight(32)
        self.translate_button.setMinimumWidth(98)
        self.translate_button.setEnabled(False)
        self.translate_button.clicked.connect(lambda: self.submit_requested.emit("auto"))
        btn_row.addWidget(self.translate_button)

        self.direction_button = QPushButton(">", self._btn_container)
        self.direction_button.setObjectName("InlineDirectionBtn")
        self.direction_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.direction_button.setToolTip("选择翻译方向（中译英 / 英译中）")
        self.direction_button.setFixedSize(24, 32)
        self.direction_button.setEnabled(False)
        self.direction_button.clicked.connect(self._toggle_direction_flyout)
        btn_row.addWidget(self.direction_button)

        self._direction_flyout = DirectionFlyoutPopup(self)
        self._direction_flyout.direction_selected.connect(self.submit_requested.emit)

        self._btn_container.raise_()
        self.verticalScrollBar().rangeChanged.connect(self._reposition_button)

    def _on_user_text_edited(self) -> None:
        # Clear underline styling immediately as soon as the user edits the input box
        if not self._applying_spans and (self._spans or self._has_applied_formatting):
            self.clear_phrase_spans()

    def set_actions_enabled(self, enabled: bool) -> None:
        self.translate_button.setEnabled(enabled)
        self.direction_button.setEnabled(enabled)
        if not enabled and self._direction_flyout.isVisible():
            self._direction_flyout.hide()

    def _toggle_direction_flyout(self) -> None:
        if self._direction_flyout.isVisible():
            self._direction_flyout.hide()
        else:
            self._direction_flyout.show_right_of(self.direction_button)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._reposition_button()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._reposition_button()

    def _reposition_button(self) -> None:
        t_w = max(self.translate_button.minimumWidth(), self.translate_button.sizeHint().width())
        d_w = self.direction_button.width()
        total_w = t_w + d_w
        total_h = self.translate_button.height()
        self.translate_button.setFixedWidth(t_w)
        self._btn_container.resize(total_w, total_h)

        margin_right = 10
        margin_bottom = 10
        scrollbar = self.verticalScrollBar()
        if scrollbar.isVisible():
            margin_right += scrollbar.width() + 4

        x = max(8, self.width() - total_w - margin_right)
        y = max(8, self.height() - total_h - margin_bottom)
        self._btn_container.move(x, y)
        self._btn_container.raise_()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if (
            event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier)
        ):
            if self.toPlainText().strip():
                self.submit_requested.emit("auto")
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

    @staticmethod
    def _first_image_path_from_mime(source: QMimeData) -> str:
        if not source.hasUrls():
            return ""
        for url in source.urls():
            if url.isLocalFile():
                local = url.toLocalFile()
                if Path(local).suffix.lower() in SUPPORTED_IMAGE_EXTENSIONS:
                    return local
        return ""

    def insertFromMimeData(self, source: QMimeData) -> None:  # noqa: N802
        if source.hasImage():
            raw_img = source.imageData()
            img = raw_img if isinstance(raw_img, QImage) else QImage()
            if not img.isNull():
                self.image_pasted.emit(img)
                return

        img_path = self._first_image_path_from_mime(source)
        if img_path:
            self.image_file_dropped.emit(img_path)
            return

        super().insertFromMimeData(source)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if event.mimeData().hasImage() or self._first_image_path_from_mime(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        mime = event.mimeData()
        if mime.hasImage():
            raw_img = mime.imageData()
            img = raw_img if isinstance(raw_img, QImage) else QImage()
            if not img.isNull():
                event.acceptProposedAction()
                self.image_pasted.emit(img)
                return
        img_path = self._first_image_path_from_mime(mime)
        if img_path:
            event.acceptProposedAction()
            self.image_file_dropped.emit(img_path)
            return
        super().dropEvent(event)


class MainInputPanel(QWidget):
    """Frameless rounded desktop widget with vertical source_input & streaming target_output."""

    # Emits (text, force_direction: "auto" | "zh_to_en" | "en_to_zh")
    translate_requested = Signal(str, str)
    settings_requested = Signal()
    chat_requested = Signal()
    transcription_requested = Signal()
    mic_toggle_requested = Signal()
    ocr_image_requested = Signal(bytes)
    ocr_file_requested = Signal(str)
    screen_snip_requested = Signal()
    # Emits (selected_snippet, full_translation, source_text)
    analysis_requested = Signal(str, str, str)
    analysis_cancelled = Signal()
    # Emits (snippet, kind, full_translation, source_text, global_bottom_right)
    offline_lookup_requested = Signal(str, str, str, str, QPoint)
    speak_requested = Signal(str)
    analysis_speak_requested = Signal(str)
    idiom_speak_requested = Signal(str)

    _SHADOW_MARGIN = 16
    _OUTER_RESIZE_MARGIN = 7
    _INNER_RESIZE_MARGIN = 8
    _CORNER_EXTRA_MARGIN = 6

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._drag_offset: QPoint | None = None
        self._resize_edges: Qt.Edge = Qt.Edge(0)
        self._resize_start_global: QPoint | None = None
        self._resize_start_geo: QRect | None = None
        self._user_resized = False
        self._is_maximized = False
        self._normal_geometry: QRect | None = None

        self._is_translating = False
        self._positioned_once = False
        self._selected_output_snippet = ""
        self._base_height = 460
        self._effective_mode = "ai"
        self._configured_mode = "ai"

        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Window
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMouseTracking(True)
        self.setWindowTitle("地道美语翻译")
        self.setWindowIcon(create_app_icon(64))

        self._build_ui()
        self.setStyleSheet(MAIN_PANEL_QSS)
        self.setMinimumSize(420, 380)
        self.resize(520, self._base_height)

    def _build_ui(self) -> None:
        self._outer_layout = QVBoxLayout(self)
        m = self._SHADOW_MARGIN
        self._outer_layout.setContentsMargins(m, m, m, m)

        self._card = QWidget(self)
        self._card.setObjectName("MainCard")
        self._card.setProperty("maximized", False)
        self._card.setMouseTracking(True)
        self._card.installEventFilter(self)
        self._shadow = apply_drop_shadow(self._card, blur_radius=28, offset_y=8, alpha=45)
        self._outer_layout.addWidget(self._card)

        root = QVBoxLayout(self._card)
        root.setContentsMargins(18, 14, 18, 16)
        root.setSpacing(12)

        # Custom draggable header
        header = QHBoxLayout()
        header.setSpacing(6)

        icon_lbl = QLabel(self._card)
        icon_lbl.setPixmap(create_app_icon(22).pixmap(QSize(22, 22)))
        header.addWidget(icon_lbl)

        title_lbl = QLabel("地道美语翻译", self._card)
        title_lbl.setObjectName("TitleLabel")
        header.addWidget(title_lbl)

        self._badge = QLabel("中英互译", self._card)
        self._badge.setObjectName("BadgeLabel")
        header.addWidget(self._badge)

        self._offline_badge = QLabel("", self._card)
        self._offline_badge.setObjectName("OfflineBadgeLabel")
        self._offline_badge.hide()
        header.addWidget(self._offline_badge)
        header.addStretch(1)

        transcribe_btn = QPushButton(" 音频转写", self._card)
        transcribe_btn.setObjectName("TitleTranscribeBtn")
        transcribe_btn.setFixedHeight(28)
        transcribe_btn.setToolTip("打开独立实时英文音频转写窗口（支持视频/系统音频与麦克风录入）")
        transcribe_btn.setIcon(create_waveform_icon(14, "#047857"))
        transcribe_btn.setIconSize(QSize(14, 14))
        transcribe_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        transcribe_btn.clicked.connect(self.transcription_requested.emit)
        header.addWidget(transcribe_btn)

        chat_btn = QPushButton(" 英语对话", self._card)
        chat_btn.setObjectName("TitleChatBtn")
        chat_btn.setFixedHeight(28)
        chat_btn.setToolTip("打开独立纯英语 AI 对话练习窗口（支持查词、翻译、句段解析与朗读）")
        chat_btn.setIcon(create_chat_icon(14, "#1D4ED8"))
        chat_btn.setIconSize(QSize(14, 14))
        chat_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        chat_btn.clicked.connect(self.chat_requested.emit)
        header.addWidget(chat_btn)

        settings_btn = QPushButton(self._card)
        settings_btn.setObjectName("TitleIconBtn")
        settings_btn.setFixedSize(28, 28)
        settings_btn.setToolTip("设置 (API Key / 模型 / 快捷键)")
        settings_btn.setIcon(create_settings_icon(16))
        settings_btn.setIconSize(QSize(16, 16))
        settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        settings_btn.clicked.connect(self.settings_requested.emit)
        header.addWidget(settings_btn)

        hide_btn = QPushButton("—", self._card)
        hide_btn.setObjectName("TitleIconBtn")
        hide_btn.setFixedSize(28, 28)
        hide_btn.setToolTip("隐藏到托盘")
        hide_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        hide_btn.clicked.connect(self.hide)
        header.addWidget(hide_btn)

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
        close_btn.setToolTip("关闭窗口（保留托盘后台运行）")
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.hide)
        header.addWidget(close_btn)

        root.addLayout(header)

        # Top module: source_input with floating bottom-right Translate button
        top_section = QVBoxLayout()
        top_section.setSpacing(6)

        src_header = QHBoxLayout()
        src_label = QLabel("原文 INPUT", self._card)
        src_label.setObjectName("SectionLabel")
        src_header.addWidget(src_label)
        src_header.addStretch(1)

        self._snip_btn = QPushButton(" 截屏", self._card)
        self._snip_btn.setObjectName("CopyBtn")
        self._snip_btn.setIcon(create_snip_icon(12, "#475569"))
        self._snip_btn.setIconSize(QSize(12, 12))
        self._snip_btn.setToolTip("框选屏幕区域进行本地离线 OCR 识字翻译（也可先用 Win+Shift+S 截图后直接 Ctrl+V 粘贴）")
        self._snip_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._snip_btn.clicked.connect(self.screen_snip_requested.emit)
        src_header.addWidget(self._snip_btn)

        self._ocr_file_btn = QPushButton(" 识图", self._card)
        self._ocr_file_btn.setObjectName("CopyBtn")
        self._ocr_file_btn.setIcon(create_image_icon(12, "#1D4ED8"))
        self._ocr_file_btn.setIconSize(QSize(12, 12))
        self._ocr_file_btn.setToolTip("选择本地图片进行离线 OCR 识字翻译（也支持直接拖入图片或 Ctrl+V 粘贴截图）")
        self._ocr_file_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._ocr_file_btn.clicked.connect(self._pick_image_for_ocr)
        src_header.addWidget(self._ocr_file_btn)

        self._mic_btn = QPushButton(" 语音输入", self._card)
        self._mic_btn.setObjectName("MicBtn")
        self._mic_btn.setProperty("recording", False)
        self._mic_btn.setIcon(create_mic_icon(12, "#1D4ED8"))
        self._mic_btn.setIconSize(QSize(12, 12))
        self._mic_btn.setToolTip("点击开始说英文，说完再次点击离线转写填入原文框")
        self._mic_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mic_btn.clicked.connect(self.mic_toggle_requested.emit)
        src_header.addWidget(self._mic_btn)

        self._clear_btn = QPushButton("清空", self._card)
        self._clear_btn.setObjectName("CopyBtn")
        self._clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._clear_btn.setEnabled(False)
        self._clear_btn.clicked.connect(self._clear_all)
        src_header.addWidget(self._clear_btn)
        top_section.addLayout(src_header)

        # Required attribute name: source_input
        self.source_input = SourceTextEdit(self._card)
        self.source_input.setMinimumHeight(130)
        self.source_input.textChanged.connect(self._on_source_text_changed)
        self.source_input.submit_requested.connect(self._trigger_translate)
        self.source_input.selection_text_changed.connect(self._on_source_selection_changed)
        self.source_input.analyze_requested.connect(self._emit_analysis_request)
        self.source_input.offline_lookup_requested.connect(self._on_editor_offline_lookup)
        self.source_input.image_pasted.connect(self._on_source_image_pasted)
        self.source_input.image_file_dropped.connect(self.ocr_file_requested.emit)
        top_section.addWidget(self.source_input, 1)

        root.addLayout(top_section, 1)

        # Bottom module: read-only target_output for streaming results + AI selection analysis
        bottom_section = QVBoxLayout()
        bottom_section.setSpacing(6)

        out_header = QHBoxLayout()
        out_label = QLabel("地道美语 OUTPUT", self._card)
        out_label.setObjectName("SectionLabel")
        out_header.addWidget(out_label)

        self._lookup_chip = QLabel("📖 单击下划线离线查词", self._card)
        self._lookup_chip.setObjectName("LookupStatusChip")
        self._lookup_chip.setProperty("disabled_state", False)
        self._lookup_chip.hide()
        out_header.addWidget(self._lookup_chip)
        out_header.addStretch(1)

        self._analyze_btn = QPushButton("✨ AI 句段解析", self._card)
        self._analyze_btn.setObjectName("CopyBtn")
        self._analyze_btn.setToolTip("解析当前句子/段落（或划选长句）的语法结构与含义；单个词/词组请单击下划线查词")
        self._analyze_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._analyze_btn.setEnabled(False)
        self._analyze_btn.clicked.connect(self._trigger_output_analysis)
        out_header.addWidget(self._analyze_btn)

        self._speak_btn = QPushButton(" 朗读英文", self._card)
        self._speak_btn.setObjectName("CopyBtn")
        self._speak_btn.setIcon(create_speaker_icon(13, "#2563EB"))
        self._speak_btn.setIconSize(QSize(13, 13))
        self._speak_btn.setToolTip("美语朗读英文内容（中译英读译文，英译中读原文 · Kokoro-82M 离线）")
        self._speak_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._speak_btn.setEnabled(False)
        self._speak_btn.clicked.connect(self._trigger_speak)
        out_header.addWidget(self._speak_btn)

        self._copy_btn = QPushButton(" 复制译文", self._card)
        self._copy_btn.setObjectName("CopyBtn")
        self._copy_btn.setIcon(create_copy_icon(13))
        self._copy_btn.setIconSize(QSize(13, 13))
        self._copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._copy_btn.setEnabled(False)
        self._copy_btn.clicked.connect(self._copy_output)
        out_header.addWidget(self._copy_btn)
        bottom_section.addLayout(out_header)

        # Required attribute name: target_output (subclass of QTextEdit)
        self.target_output = SelectableOutputEdit(self._card)
        self.target_output.setObjectName("TargetOutput")
        self.target_output.setMinimumHeight(130)
        self.target_output.setPlaceholderText("地道、自然的美式英语翻译结果将实时流式输出在这里…")
        self.target_output.selection_text_changed.connect(self._on_output_selection_changed)
        self.target_output.analyze_requested.connect(self._emit_analysis_request)
        self.target_output.offline_lookup_requested.connect(self._on_editor_offline_lookup)
        bottom_section.addWidget(self.target_output, 1)

        # Instant selection pill button
        self._selection_pill = QPushButton(self._card)
        self._selection_pill.setObjectName("AnalyzePillBtn")
        self._selection_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self._selection_pill.clicked.connect(self._on_selection_pill_clicked)
        self._selection_pill.hide()
        bottom_section.addWidget(self._selection_pill)

        # Expandable AI analysis drawer
        self._analysis_drawer = AnalysisDrawer(self._card)
        self._analysis_drawer.collapsed.connect(self._on_analysis_collapsed)
        self._analysis_drawer.speak_requested.connect(self.analysis_speak_requested.emit)
        self._analysis_drawer.idiom_speak_requested.connect(self.idiom_speak_requested.emit)
        bottom_section.addWidget(self._analysis_drawer, 1)

        root.addLayout(bottom_section, 1)

        # Footer status bar
        footer = QHBoxLayout()
        self._status_label = QLabel("就绪 · 支持全局划线翻译与 Alt+Space 快速呼出", self._card)
        self._status_label.setObjectName("StatusHint")
        footer.addWidget(self._status_label)
        footer.addStretch(1)
        root.addLayout(footer)

    def set_hotkey_hint(self, hotkey: str, selection_enabled: bool, translation_mode: str = "ai") -> None:
        self._configured_mode = translation_mode
        sel_text = "划线翻译已开启" if selection_enabled else "划线翻译已暂停"
        hk_text = hotkey.upper() if hotkey else "未设置快捷键"
        mode_labels = {
            "ai": "在线 AI",
            "ollama": "离线 · 方案 B (Ollama)",
            "argos": "离线 · 方案 A (Argos)",
        }
        mode_str = mode_labels.get(translation_mode, "在线 AI")
        self._status_label.setText(f"模式：{mode_str} · {sel_text} · 快捷键 {hk_text}")
        self._refresh_header_mode_badge(translation_mode, is_fallback=False)

    def _refresh_header_mode_badge(self, mode: str, is_fallback: bool = False) -> None:
        if mode == "ollama":
            self._offline_badge.setText("自动降级 · Ollama" if is_fallback else "离线模式 · Ollama")
            self._offline_badge.show()
        elif mode == "argos":
            self._offline_badge.setText("离线机翻 · Argos")
            self._offline_badge.show()
        else:
            self._offline_badge.hide()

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

    def toggle_visibility(self) -> None:
        if self.isVisible() and not self.isMinimized():
            self.hide()
        else:
            self.show_and_focus()

    def show_and_focus(self) -> None:
        if not self._positioned_once:
            screen = QGuiApplication.primaryScreen()
            if screen is not None:
                geo = screen.availableGeometry()
                x = geo.center().x() - self.width() // 2
                y = geo.center().y() - self.height() // 2
                self.move(x, y)
            self._positioned_once = True

        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        self.activateWindow()
        self.source_input.setFocus()

    # ------------------------------------------------------------------
    # Maximize / Restore full-screen area toggle
    # ------------------------------------------------------------------
    @property
    def is_panel_maximized(self) -> bool:
        return self._is_maximized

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

    # ------------------------------------------------------------------
    # Translation streaming hooks & offline mode state
    # ------------------------------------------------------------------
    def apply_effective_mode(self, effective_mode: str, is_fallback: bool = False, reason: str = "") -> None:
        self._effective_mode = effective_mode
        if is_fallback:
            self.target_output.clear()
            self.target_output.reset_stream_scroll()
            self.target_output.clear_phrase_spans()
            self.source_input.clear_phrase_spans()

        # All 3 modes support local spaCy syntax structure annotation + offline word/phrase lookup
        self.target_output.set_ai_analysis_enabled(True)
        self.target_output.set_offline_lookup_enabled(True)
        self.source_input.set_ai_analysis_enabled(True)
        self.source_input.set_offline_lookup_enabled(True)
        self._refresh_header_mode_badge(effective_mode, is_fallback=is_fallback)

        if effective_mode == "ollama":
            self._analyze_btn.setToolTip("本地句法结构标注 + Ollama 习语与语法点评；单词/词组请单击英文下划线查词")
            prefix = "在线 AI 不可用，已自动降级为本地 Ollama 离线大模型" if is_fallback else "正在使用本地 Ollama 离线大模型翻译"
            self._status_label.setText(f"{prefix}（支持句法结构标注与习语点评）")
        elif effective_mode == "argos":
            self._analyze_btn.setToolTip("本地 spaCy 英文句法结构标注（方案 A 模式下仅提供结构标注，不含大模型点评）")
            self._status_label.setText("正在使用方案 A (Argos) 离线机翻（支持本地句法结构标注与离线查词）")
        else:
            self._analyze_btn.setToolTip("本地句法结构标注 + 在线 AI 习语与语法点评；单词/词组请单击英文下划线查词")
            self._status_label.setText("正在请求在线 AI 并流式生成译文…")

    def begin_streaming(self) -> None:
        self._is_translating = True
        self._selected_output_snippet = ""
        self.source_input.clear_phrase_spans()
        self.target_output.clear()
        self.target_output.reset_stream_scroll()
        self.target_output.clear_phrase_spans()
        self._copy_btn.setEnabled(False)
        self._speak_btn.setEnabled(False)
        self.set_speaking_state("idle")
        self._analyze_btn.setEnabled(False)
        self._selection_pill.hide()
        self._lookup_chip.hide()
        if self._analysis_drawer.isVisible():
            self._analysis_drawer.reset()
            self._restore_base_height()
        self.source_input.translate_button.setText("翻译中…")
        self._status_label.setText("正在翻译…")

    def append_output_token(self, token: str) -> None:
        self.target_output.append_stream_token(token)

    def replace_output_text(self, clean_text: str) -> None:
        """Replace output in-place when post-stream CJK leakage is auto-repaired."""
        self.target_output.setPlainText(clean_text)

    def _active_english_editor(self) -> SelectableOutputEdit | None:
        output_text = self.target_output.toPlainText().strip()
        if output_text and is_primarily_english(output_text):
            return self.target_output
        source_text = self.source_input.toPlainText().strip()
        if source_text and is_primarily_english(source_text):
            return self.source_input
        return None

    def finish_streaming(self, full_text: str, effective_mode: str | None = None) -> None:
        self._is_translating = False
        if effective_mode is not None:
            self._effective_mode = effective_mode
        self.source_input.translate_button.setText("翻译 Translate")
        self._sync_button_state()
        if full_text and not self.target_output.toPlainText():
            self.target_output.setPlainText(full_text)
        output_text = self.target_output.toPlainText().strip()
        source_text = self.source_input.toPlainText().strip()
        has_output = bool(output_text)

        output_is_en = bool(output_text and is_primarily_english(output_text))
        source_is_en = bool(source_text and is_primarily_english(source_text))
        has_english = output_is_en or source_is_en

        # Core principle: underlines, click lookup & syntax analysis attach strictly to the English box (all 3 modes)
        self.target_output.set_ai_analysis_enabled(output_is_en)
        self.target_output.set_offline_lookup_enabled(output_is_en)
        self.source_input.set_ai_analysis_enabled((not output_is_en) and source_is_en)
        self.source_input.set_offline_lookup_enabled((not output_is_en) and source_is_en)

        self._copy_btn.setEnabled(has_output)
        self._speak_btn.setEnabled(has_output and has_english)
        self._analyze_btn.setEnabled(has_output and has_english)

        if self._effective_mode == "ai":
            self._status_label.setText("翻译完成 · 划选英文可句段解析，单击英文下划线可离线查词")
        elif self._effective_mode == "ollama":
            self._status_label.setText("本地 Ollama 翻译完成 · 划选英文可句段解析，单击英文下划线可离线查词")
        else:
            self._status_label.setText("离线机翻完成 (Argos) · 支持本地句法结构标注与单击英文下划线离线查词")

        if has_output and has_english:
            self._set_lookup_chip("📖 英文词组标注中…", disabled=False)
        else:
            self._lookup_chip.hide()

    def apply_phrase_spans(self, spans: list, target_side: str = "output") -> None:
        self.source_input.clear_phrase_spans()
        self.target_output.clear_phrase_spans()
        if spans:
            target_editor = self.source_input if target_side == "source" else self.target_output
            target_editor.apply_phrase_spans(spans)
            self._set_lookup_chip(
                "📖 单击英文下划线离线查词",
                disabled=False,
                tooltip="实线为语境词组，虚线为重点单词，单击英文中的下划线即可在右下方弹出离线释义",
            )
        else:
            self._lookup_chip.hide()

    def show_error(self, message: str) -> None:
        self._is_translating = False
        self.source_input.translate_button.setText("翻译 Translate")
        self._sync_button_state()
        self._copy_btn.setEnabled(False)
        self._speak_btn.setEnabled(False)
        self.set_speaking_state("idle")
        self._analyze_btn.setEnabled(False)
        self._lookup_chip.hide()
        self.target_output.setPlainText(message)
        self._status_label.setText("翻译失败，请检查配置或网络")

    # ------------------------------------------------------------------
    # Selection -> AI analysis & Click -> Offline lookup hooks (English-only)
    # ------------------------------------------------------------------
    def _on_source_selection_changed(self, selected: str) -> None:
        self._handle_editor_selection(selected, self.source_input)

    def _on_output_selection_changed(self, selected: str) -> None:
        self._handle_editor_selection(selected, self.target_output)

    def _handle_editor_selection(self, selected: str, editor: SelectableOutputEdit) -> None:
        if self._is_translating:
            self._selection_pill.hide()
            return
        if editor is not self._active_english_editor():
            return
        if selected and is_primarily_english(selected) and is_clause_or_sentence_selection(selected):
            self._selected_output_snippet = selected
            preview = " ".join(selected.split())
            if len(preview) > 28:
                preview = preview[:28] + "…"
            pill_prefix = "✨ 句段结构标注所选" if self._effective_mode == "argos" else "✨ AI 句段解析所选"
            self._selection_pill.setText(f"{pill_prefix}「{preview}」")
            self._selection_pill.show()
        else:
            self._selected_output_snippet = ""
            self._selection_pill.hide()

    def _on_editor_offline_lookup(self, snippet: str, kind: str, anchor: QPoint) -> None:
        if not snippet.strip():
            return
        full_translation = self.target_output.toPlainText().strip()
        source_text = self.source_input.toPlainText().strip()
        self.offline_lookup_requested.emit(snippet, kind, full_translation, source_text, anchor)

    def _on_selection_pill_clicked(self) -> None:
        active_en = self._active_english_editor()
        snippet = self._selected_output_snippet or (active_en.selected_clean_text() if active_en else "")
        if snippet and is_primarily_english(snippet) and is_clause_or_sentence_selection(snippet):
            self._emit_analysis_request(snippet)

    def _trigger_output_analysis(self) -> None:
        active_en = self._active_english_editor()
        if active_en is None:
            return
        selected = self._selected_output_snippet or active_en.selected_clean_text()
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
        full_translation = self.target_output.toPlainText().strip()
        source_text = self.source_input.toPlainText().strip()
        self.analysis_requested.emit(cleaned, full_translation, source_text)

    def set_speaking_state(self, state: str) -> None:
        if state == "loading":
            self._speak_btn.setIcon(create_speaker_icon(13, "#94A3B8"))
            self._speak_btn.setText(" 合成中…")
        elif state == "playing":
            self._speak_btn.setIcon(create_stop_icon(11, "#DC2626"))
            self._speak_btn.setText(" 停止朗读")
        else:
            self._speak_btn.setIcon(create_speaker_icon(13, "#2563EB"))
            self._speak_btn.setText(" 朗读英文")

    def set_analysis_speaking_state(self, state: str) -> None:
        self._analysis_drawer.set_speaking_state(state)

    def show_tts_status(self, message: str) -> None:
        self._status_label.setText(message)

    def set_mic_state(self, state: str) -> None:
        is_rec = state == "recording"
        is_trans = state == "transcribing"
        self._mic_btn.setProperty("recording", is_rec)
        self._mic_btn.setEnabled(not is_trans)
        if is_rec:
            self._mic_btn.setIcon(create_stop_icon(10, "#DC2626"))
            self._mic_btn.setText(" 停止录音")
        elif is_trans:
            self._mic_btn.setIcon(create_mic_icon(12, "#94A3B8"))
            self._mic_btn.setText(" 转写中…")
        else:
            self._mic_btn.setIcon(create_mic_icon(12, "#1D4ED8"))
            self._mic_btn.setText(" 语音输入")
        self._mic_btn.style().unpolish(self._mic_btn)
        self._mic_btn.style().polish(self._mic_btn)

    def insert_transcribed_text(self, english_text: str) -> None:
        cleaned = english_text.strip()
        if not cleaned:
            return
        existing = self.source_input.toPlainText().strip()
        combined = f"{existing} {cleaned}".strip() if existing else cleaned
        self.source_input.setPlainText(combined)
        cursor = self.source_input.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.source_input.setTextCursor(cursor)
        self._sync_button_state()
        self.source_input.setFocus()
        self._status_label.setText("语音转写完成 · 可直接点击「翻译 Translate」或 Ctrl+Enter")

    def _on_source_image_pasted(self, image: QImage) -> None:
        png_bytes = qimage_to_png_bytes(image)
        if png_bytes:
            self.ocr_image_requested.emit(png_bytes)

    def _pick_image_for_ocr(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择要离线识字翻译的图片",
            "",
            "图片文件 (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff);;所有文件 (*.*)",
        )
        if path:
            self.ocr_file_requested.emit(path)

    def set_ocr_busy(self, busy: bool, message: str = "") -> None:
        self._snip_btn.setEnabled(not busy)
        self._ocr_file_btn.setEnabled(not busy)
        self._ocr_file_btn.setText(" 识图中…" if busy else " 识图")
        if message:
            self._status_label.setText(message)

    def apply_ocr_text(self, recognized_text: str, auto_translate: bool = True) -> None:
        cleaned = recognized_text.strip()
        if not cleaned:
            return
        self.source_input.setPlainText(cleaned)
        cursor = self.source_input.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.source_input.setTextCursor(cursor)
        self._sync_button_state()
        self.source_input.setFocus()
        self._status_label.setText("本地 OCR 识图完成 · 正在自动翻译…")
        if auto_translate:
            self._trigger_translate("auto")

    def _trigger_speak(self) -> None:
        active_en = self._active_english_editor()
        if active_en is None:
            return
        selected = active_en.selected_clean_text()
        target = selected if (selected and is_primarily_english(selected)) else active_en.toPlainText().strip()
        if target:
            self.speak_requested.emit(target)

    def start_analysis_loading(self, target_text: str) -> None:
        self._selection_pill.hide()
        was_visible = self._analysis_drawer.isVisible()
        self._analysis_drawer.start_loading(target_text)
        if not was_visible and not self._is_maximized:
            self._base_height = self.height()
            if not self._user_resized or self.height() < 560:
                new_h = max(self._base_height + 220, 640)
                self.resize(self.width(), new_h)
                clamped = clamp_point_to_screen(self.pos(), self.size(), margin=12)
                self.move(clamped)
        self._status_label.setText("正在生成英文句段彩色结构标注…")

    def show_analysis_syntax(self, english_text: str, segments: list) -> None:
        self._analysis_drawer.show_syntax_immediate(english_text, segments)
        self._status_label.setText("句法结构标注完成（本地引擎） · 正在提取地道习语与语法点评…")

    def show_analysis_enrichment(
        self, complex_sentences: list, idioms: list, notes: list, error_note: str = ""
    ) -> None:
        self._analysis_drawer.apply_enrichment(complex_sentences, idioms, notes, error_note=error_note)
        if self._effective_mode == "argos":
            self._status_label.setText("句法结构标注完成（方案 A 本地引擎） · 悬停彩色下划线可看修饰说明")
        else:
            self._status_label.setText("句法标注、长难句拆解与习语点评完成 · 悬停彩色下划线可看修饰说明")

    def show_analysis_result(
        self, english_text: str, segments: list, idioms: list, notes: list
    ) -> None:
        self._analysis_drawer.show_structured_result(english_text, segments, idioms, notes)
        self._status_label.setText("句段结构标注完成 · 悬停彩色下划线可看修饰说明")

    def show_analysis_error(self, message: str) -> None:
        self._analysis_drawer.show_error(message)
        self._status_label.setText("句段结构标注失败")

    def _on_analysis_collapsed(self) -> None:
        self.analysis_cancelled.emit()
        self._restore_base_height()

    def _restore_base_height(self) -> None:
        if not self._is_maximized and not self._user_resized and self.height() > self._base_height:
            self.resize(self.width(), self._base_height)

    def _on_source_text_changed(self) -> None:
        self._sync_button_state()

    def _sync_button_state(self) -> None:
        has_text = bool(self.source_input.toPlainText().strip())
        self.source_input.set_actions_enabled(has_text)
        self._clear_btn.setEnabled(has_text or bool(self.target_output.toPlainText().strip()))

    def _trigger_translate(self, direction: str = "auto") -> None:
        text = self.source_input.toPlainText().strip()
        if not text:
            return
        self.translate_requested.emit(text, direction)

    def _clear_all(self) -> None:
        self.analysis_cancelled.emit()
        self._selected_output_snippet = ""
        self.source_input.clear_phrase_spans()
        self.source_input.clear()
        self.target_output.clear()
        self.target_output.reset_stream_scroll()
        self.target_output.clear_phrase_spans()
        self._copy_btn.setEnabled(False)
        self._speak_btn.setEnabled(False)
        self.set_speaking_state("idle")
        self._analyze_btn.setEnabled(False)
        self._selection_pill.hide()
        self._lookup_chip.hide()
        if self._analysis_drawer.isVisible():
            self._analysis_drawer.reset()
            self._restore_base_height()
        self._sync_button_state()
        self.source_input.setFocus()

    def _copy_output(self) -> None:
        text = self.target_output.toPlainText().strip()
        if not text:
            return
        try:
            pyperclip.copy(text)
            self._copy_btn.setText(" 已复制")
            QTimer.singleShot(1400, self._reset_copy_text)
        except Exception:
            pass

    def _reset_copy_text(self) -> None:
        self._copy_btn.setText(" 复制译文")

    # ------------------------------------------------------------------
    # 8-direction edge & corner manual resizing + header dragging
    # ------------------------------------------------------------------
    def _hit_test_edges(self, pos: QPoint) -> Qt.Edge:
        """Detect whether pos (in self coordinates) lies on any visible border or corner."""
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

    def _is_in_title_bar(self, local_pos: QPoint) -> bool:
        card_top = self._card.geometry().top()
        return card_top <= local_pos.y() <= card_top + 46

    def _drag_window_to(self, global_pos: QPoint) -> None:
        if self._is_maximized:
            # Dragging the title bar while maximized restores to normal size under the cursor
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

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            if self._is_maximized:
                self._restore_from_maximize()
            else:
                self.hide()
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
