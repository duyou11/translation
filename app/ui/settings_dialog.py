"""Compact Settings dialog with unified mode dropdown, dynamic config panel & offline options."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from app.asr_engine import ASR_MODEL_CHOICES, SharedASREngine
from app.config import AppConfig
from app.translator import ConnectionTestWorker, OllamaModelListWorker
from app.tts_engine import KOKORO_SPEEDS, KOKORO_VOICES, TTSPlayer
from app.ui.icons import create_app_icon, create_speaker_icon, create_stop_icon
from app.ui.styles import SETTINGS_QSS

# Currently only qwen2.5:3b is listed by default; future models can be added or fetched via "刷新"
DEFAULT_OLLAMA_MODELS = [
    "qwen2.5:3b",
]

MODE_SUMMARIES: dict[str, str] = {
    "ai": "功能：云端流式中英互译 + AI 句段语法解析 + 词组下划线标注｜强度：★★★★★（最地道）｜推荐：日常联网主力",
    "argos": "功能：纯本地神经机翻（支持离线句法结构标注与单词/词组查词，不含大模型习语点评）｜强度：★★★☆☆｜推荐：低内存/纯 CPU 应急",
    "ollama": "功能：本地大模型全功能离线（中英互译 + 句段语法解析 + 词组下划线与离线查词）｜强度：★★★★☆（自然地道）｜推荐：断网主力 & 自动降级",
}


class SettingsDialog(QDialog):
    """Modal dialog with a compact mode dropdown that reveals only the selected mode's settings."""

    settings_saved = Signal(object)  # Emits AppConfig

    def __init__(self, current_config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self._config = current_config
        self._test_worker: ConnectionTestWorker | None = None
        self._ollama_list_worker: OllamaModelListWorker | None = None
        self._preview_tts = TTSPlayer(self)
        self._preview_tts.playback_loading.connect(self._on_preview_tts_loading)
        self._preview_tts.playback_started.connect(self._on_preview_tts_started)
        self._preview_tts.playback_finished.connect(self._on_preview_tts_finished)
        self._preview_tts.playback_error.connect(self._on_preview_tts_error)

        self.setWindowTitle("设置 - 地道美语翻译")
        self.setWindowIcon(create_app_icon(64))
        self.setWindowFlags(
            self.windowFlags()
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowCloseButtonHint
        )
        self.setSizeGripEnabled(True)
        self.setMinimumSize(460, 440)
        self.resize(580, 560)
        self.setStyleSheet(SETTINGS_QSS)

        self._build_ui()
        self._populate(current_config)

    @staticmethod
    def _configure_light_combobox(combo: QComboBox) -> None:
        """Attach an explicit light QListView so the dropdown popup is never black on Windows 11."""
        view = QListView(combo)
        view.setUniformItemSizes(True)
        view.setSpacing(2)

        pal = QPalette()
        pal.setColor(QPalette.ColorRole.Base, QColor("#FFFFFF"))
        pal.setColor(QPalette.ColorRole.Window, QColor("#FFFFFF"))
        pal.setColor(QPalette.ColorRole.Text, QColor("#0F172A"))
        pal.setColor(QPalette.ColorRole.Highlight, QColor("#EFF6FF"))
        pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#1D4ED8"))
        view.setPalette(pal)
        view.viewport().setPalette(pal)
        view.viewport().setAutoFillBackground(True)

        combo.setView(view)
        combo.setMinimumWidth(0)
        combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 16)
        outer.setSpacing(12)

        header = QLabel("翻译模式与全局设置", self)
        header.setObjectName("SettingsHeader")
        outer.addWidget(header)

        sub = QLabel("主面板与全局划词共用同一套配置，保存至本地 config.json 后立即生效。", self)
        sub.setObjectName("SettingsSub")
        sub.setWordWrap(True)
        outer.addWidget(sub)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; }")

        body = QWidget()
        body.setObjectName("SettingsScrollBody")
        body.setStyleSheet("QWidget#SettingsScrollBody { background: transparent; }")
        root = QVBoxLayout(body)
        root.setContentsMargins(0, 2, 10, 4)
        root.setSpacing(10)

        # ------------------------------------------------------------------
        # Unified Translation Mode Card (1 dropdown + 1 summary + active config)
        # ------------------------------------------------------------------
        mode_card = QFrame(body)
        mode_card.setObjectName("ModeCard")
        mode_card.setProperty("selected", True)
        mode_layout = QVBoxLayout(mode_card)
        mode_layout.setContentsMargins(12, 12, 12, 12)
        mode_layout.setSpacing(8)

        mode_form = QFormLayout()
        mode_form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        mode_form.setHorizontalSpacing(12)

        self._mode_combo = QComboBox(mode_card)
        self._configure_light_combobox(self._mode_combo)
        self._mode_combo.addItem("在线 AI 翻译（云端大模型）", "ai")
        self._mode_combo.addItem("方案 A：离线机翻（Argos Translate）", "argos")
        self._mode_combo.addItem("方案 B：本地小模型（Ollama）", "ollama")
        self._mode_combo.currentIndexChanged.connect(self._sync_mode_panel)
        mode_form.addRow("翻译模式", self._mode_combo)
        mode_layout.addLayout(mode_form)

        self._mode_summary_lbl = QLabel("", mode_card)
        self._mode_summary_lbl.setWordWrap(True)
        self._mode_summary_lbl.setStyleSheet("color: #64748B; font-size: 11.5px; padding: 0px 2px;")
        mode_layout.addWidget(self._mode_summary_lbl)

        # Detail sub-panel 1: Online AI
        self._ai_detail = QWidget(mode_card)
        self._ai_detail.setObjectName("ModeDetailBox")
        self._build_ai_detail_form(self._ai_detail)
        mode_layout.addWidget(self._ai_detail)

        # Detail sub-panel 2: Scheme A (Argos)
        self._argos_detail = QWidget(mode_card)
        self._argos_detail.setObjectName("ModeDetailBox")
        self._build_argos_detail_form(self._argos_detail)
        mode_layout.addWidget(self._argos_detail)

        # Detail sub-panel 3: Scheme B (Ollama)
        self._ollama_detail = QWidget(mode_card)
        self._ollama_detail.setObjectName("ModeDetailBox")
        self._build_ollama_detail_form(self._ollama_detail)
        mode_layout.addWidget(self._ollama_detail)

        root.addWidget(mode_card)

        # ------------------------------------------------------------------
        # Fallback & Offline Word/Phrase Lookup Options
        # ------------------------------------------------------------------
        extra_frame = QFrame(body)
        extra_frame.setObjectName("ModeCard")
        extra_layout = QVBoxLayout(extra_frame)
        extra_layout.setContentsMargins(12, 10, 12, 10)
        extra_layout.setSpacing(8)

        self._fallback_checkbox = QCheckBox(
            "在线 AI 失效（断网 / 超时 / 欠费 / Key 错误）时自动降级为方案 B（本地 Ollama）",
            extra_frame,
        )
        extra_layout.addWidget(self._fallback_checkbox)

        lookup_form = QFormLayout()
        lookup_form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        lookup_form.setHorizontalSpacing(12)
        self._lookup_mode_combo = QComboBox(extra_frame)
        self._configure_light_combobox(self._lookup_mode_combo)
        self._lookup_mode_combo.addItem("方案 B：本地 Ollama 模型（默认，语境词组释义）", "ollama")
        self._lookup_mode_combo.addItem("方案 A：Argos 离线机翻（仅基础直译）", "argos")
        lookup_form.addRow("单词/词组离线释义", self._lookup_mode_combo)
        extra_layout.addLayout(lookup_form)

        root.addWidget(extra_frame)

        # ------------------------------------------------------------------
        # Offline English Pronunciation (Kokoro-82M ONNX)
        # ------------------------------------------------------------------
        tts_frame = QFrame(body)
        tts_frame.setObjectName("ModeCard")
        tts_layout = QVBoxLayout(tts_frame)
        tts_layout.setContentsMargins(12, 10, 12, 10)
        tts_layout.setSpacing(8)

        tts_header = QHBoxLayout()
        tts_title = QLabel("美语离线语音朗读（Kokoro-82M · 纯本地）", tts_frame)
        tts_title.setStyleSheet("color: #0F172A; font-size: 13px; font-weight: 600;")
        tts_header.addWidget(tts_title)
        tts_header.addStretch(1)

        self._preview_tts_btn = QPushButton(" 试听美语", tts_frame)
        self._preview_tts_btn.setObjectName("SecondaryBtn")
        self._preview_tts_btn.setIcon(create_speaker_icon(14, "#2563EB"))
        self._preview_tts_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._preview_tts_btn.setFixedHeight(28)
        self._preview_tts_btn.setStyleSheet("padding: 2px 10px; font-size: 12px;")
        self._preview_tts_btn.clicked.connect(self._toggle_tts_preview)
        tts_header.addWidget(self._preview_tts_btn)
        tts_layout.addLayout(tts_header)

        tts_form = QFormLayout()
        tts_form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        tts_form.setHorizontalSpacing(12)
        tts_form.setVerticalSpacing(8)

        self._tts_voice_combo = QComboBox(tts_frame)
        self._configure_light_combobox(self._tts_voice_combo)
        for voice_id, voice_label in KOKORO_VOICES:
            self._tts_voice_combo.addItem(voice_label, voice_id)
        tts_form.addRow("美语声线", self._tts_voice_combo)

        self._tts_speed_combo = QComboBox(tts_frame)
        self._configure_light_combobox(self._tts_speed_combo)
        for spd, spd_label in KOKORO_SPEEDS:
            self._tts_speed_combo.addItem(spd_label, spd)
        tts_form.addRow("朗读语速", self._tts_speed_combo)

        tts_layout.addLayout(tts_form)
        root.addWidget(tts_frame)

        # ------------------------------------------------------------------
        # Offline ASR Settings (faster-whisper + Silero VAD, shared by Video & Mic)
        # ------------------------------------------------------------------
        asr_frame = QFrame(body)
        asr_frame.setObjectName("ModeCard")
        asr_layout = QVBoxLayout(asr_frame)
        asr_layout.setContentsMargins(12, 10, 12, 10)
        asr_layout.setSpacing(8)

        asr_header = QHBoxLayout()
        asr_title = QLabel("离线音频转写（视频音频 & 麦克风 · faster-whisper）", asr_frame)
        asr_title.setStyleSheet("font-weight: 600; color: #0F172A;")
        asr_header.addWidget(asr_title)
        asr_header.addStretch(1)

        asr_check_btn = QPushButton("检测转写环境", asr_frame)
        asr_check_btn.setObjectName("SecondaryBtn")
        asr_check_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        asr_check_btn.clicked.connect(self._check_asr_status)
        asr_header.addWidget(asr_check_btn)
        asr_layout.addLayout(asr_header)

        asr_form = QFormLayout()
        asr_form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        asr_form.setHorizontalSpacing(12)
        asr_form.setVerticalSpacing(8)

        self._asr_model_combo = QComboBox(asr_frame)
        self._configure_light_combobox(self._asr_model_combo)
        for model_id, model_label in ASR_MODEL_CHOICES:
            self._asr_model_combo.addItem(model_label, model_id)
        asr_form.addRow("转写模型", self._asr_model_combo)

        self._asr_device_combo = QComboBox(asr_frame)
        self._configure_light_combobox(self._asr_device_combo)
        self._asr_device_combo.addItem("自动选择（有独显用 CUDA，否则 CPU INT8）", "auto")
        self._asr_device_combo.addItem("强制 CPU (INT8 量化，兼容所有电脑)", "cpu")
        self._asr_device_combo.addItem("优先 NVIDIA CUDA (FP16 独显加速)", "cuda")
        asr_form.addRow("推理设备", self._asr_device_combo)

        asr_layout.addLayout(asr_form)
        root.addWidget(asr_frame)

        # ------------------------------------------------------------------
        # Global Interaction Settings
        # ------------------------------------------------------------------
        global_frame = QFrame(body)
        global_frame.setObjectName("ModeCard")
        global_layout = QVBoxLayout(global_frame)
        global_layout.setContentsMargins(12, 10, 12, 10)
        global_layout.setSpacing(8)

        g_form = QFormLayout()
        g_form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        g_form.setHorizontalSpacing(12)
        g_form.setVerticalSpacing(8)

        self._hotkey_edit = QLineEdit(global_frame)
        self._hotkey_edit.setPlaceholderText("alt+space")
        g_form.addRow("呼出快捷键", self._hotkey_edit)

        self._threshold_spin = QSpinBox(global_frame)
        self._threshold_spin.setRange(3, 150)
        self._threshold_spin.setSuffix(" px")
        g_form.addRow("划线位移阈值", self._threshold_spin)

        global_layout.addLayout(g_form)

        self._selection_checkbox = QCheckBox("启用跨软件全局鼠标划线翻译", global_frame)
        global_layout.addWidget(self._selection_checkbox)

        root.addWidget(global_frame)
        root.addStretch(1)

        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        # Connection test / refresh feedback
        self._test_status = QLabel("", self)
        self._test_status.setWordWrap(True)
        self._test_status.setStyleSheet("font-size: 12px; color: #64748B;")
        outer.addWidget(self._test_status)

        # Bottom action buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self._test_btn = QPushButton("测试当前模式", self)
        self._test_btn.setObjectName("SecondaryBtn")
        self._test_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._test_btn.clicked.connect(self._run_connection_test)
        btn_row.addWidget(self._test_btn)

        btn_row.addStretch(1)

        cancel_btn = QPushButton("取消", self)
        cancel_btn.setObjectName("SecondaryBtn")
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)

        save_btn = QPushButton("保存配置", self)
        save_btn.setObjectName("PrimaryBtn")
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.clicked.connect(self._save_and_close)
        btn_row.addWidget(save_btn)

        outer.addLayout(btn_row)

    def _build_ai_detail_form(self, container: QWidget) -> None:
        form = QFormLayout(container)
        form.setContentsMargins(10, 10, 10, 10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)

        key_row = QHBoxLayout()
        key_row.setSpacing(6)
        self._api_key_edit = QLineEdit(container)
        self._api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self._api_key_edit.setPlaceholderText("sk-...")
        key_row.addWidget(self._api_key_edit, 1)

        self._toggle_key_btn = QPushButton("显示", container)
        self._toggle_key_btn.setObjectName("SecondaryBtn")
        self._toggle_key_btn.setFixedWidth(56)
        self._toggle_key_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle_key_btn.clicked.connect(self._toggle_api_key_visibility)
        key_row.addWidget(self._toggle_key_btn)
        form.addRow("API Key", key_row)

        self._base_url_edit = QLineEdit(container)
        self._base_url_edit.setPlaceholderText("https://api.openai.com/v1 或自定义接口地址")
        form.addRow("Base URL", self._base_url_edit)

        self._model_edit = QLineEdit(container)
        self._model_edit.setPlaceholderText("手动输入服务商模型名称（如 deepseek-chat、gpt-4o 等）")
        form.addRow("模型名称", self._model_edit)

    def _build_argos_detail_form(self, container: QWidget) -> None:
        form = QFormLayout(container)
        form.setContentsMargins(10, 10, 10, 10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(6)

        self._argos_dir_edit = QLineEdit(container)
        self._argos_dir_edit.setPlaceholderText("models/argos")
        form.addRow("语言包目录", self._argos_dir_edit)

        hint = QLabel("将 .argosmodel 简中↔英文语言包放入该目录即可懒加载使用（约 80~120MB）。", container)
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #64748B; font-size: 11px;")
        form.addRow("", hint)

    def _build_ollama_detail_form(self, container: QWidget) -> None:
        form = QFormLayout(container)
        form.setContentsMargins(10, 10, 10, 10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(8)

        self._ollama_url_edit = QLineEdit(container)
        self._ollama_url_edit.setPlaceholderText("http://localhost:11434/v1")
        form.addRow("Ollama 地址", self._ollama_url_edit)

        model_row = QHBoxLayout()
        model_row.setSpacing(6)
        self._ollama_model_combo = QComboBox(container)
        self._ollama_model_combo.setEditable(True)
        self._configure_light_combobox(self._ollama_model_combo)
        self._ollama_model_combo.addItems(DEFAULT_OLLAMA_MODELS)
        if self._ollama_model_combo.lineEdit():
            self._ollama_model_combo.lineEdit().setPlaceholderText("选择或输入本地 Ollama 模型名")
        model_row.addWidget(self._ollama_model_combo, 1)

        self._refresh_ollama_btn = QPushButton("刷新", container)
        self._refresh_ollama_btn.setObjectName("SecondaryBtn")
        self._refresh_ollama_btn.setFixedWidth(56)
        self._refresh_ollama_btn.setToolTip("从本地 Ollama 读取当前已安装的全部模型")
        self._refresh_ollama_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._refresh_ollama_btn.clicked.connect(self._refresh_ollama_models)
        model_row.addWidget(self._refresh_ollama_btn)
        form.addRow("本地模型", model_row)

        hint = QLabel("后续在 Ollama 中拉取新模型后，点击「刷新」即可在下拉框中自由切换。", container)
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #64748B; font-size: 11px;")
        form.addRow("", hint)

    def _selected_translation_mode(self) -> str:
        return str(self._mode_combo.currentData() or "ai")

    def _sync_mode_panel(self) -> None:
        mode = self._selected_translation_mode()
        self._mode_summary_lbl.setText(MODE_SUMMARIES.get(mode, MODE_SUMMARIES["ai"]))

        self._ai_detail.setVisible(mode == "ai")
        self._argos_detail.setVisible(mode == "argos")
        self._ollama_detail.setVisible(mode == "ollama")

        btn_labels = {
            "ai": "测试在线 AI 连接",
            "argos": "检测 Argos 语言包",
            "ollama": "测试本地 Ollama 连接",
        }
        self._test_btn.setText(btn_labels.get(mode, "测试当前模式"))

    def _populate(self, cfg: AppConfig) -> None:
        self._api_key_edit.setText(cfg.api_key)
        self._base_url_edit.setText(cfg.base_url)
        self._model_edit.setText(cfg.model)

        self._ollama_url_edit.setText(cfg.ollama_base_url)
        self._ollama_model_combo.clear()
        ollama_items = list(DEFAULT_OLLAMA_MODELS)
        if cfg.ollama_model and cfg.ollama_model not in ollama_items:
            ollama_items.insert(0, cfg.ollama_model)
        self._ollama_model_combo.addItems(ollama_items)
        self._ollama_model_combo.setCurrentText(cfg.ollama_model)

        self._argos_dir_edit.setText(cfg.argos_model_dir)

        self._fallback_checkbox.setChecked(cfg.auto_fallback_enabled)
        lookup_idx = self._lookup_mode_combo.findData(cfg.offline_lookup_mode)
        self._lookup_mode_combo.setCurrentIndex(max(0, lookup_idx))

        voice_idx = self._tts_voice_combo.findData(cfg.tts_voice)
        self._tts_voice_combo.setCurrentIndex(max(0, voice_idx))
        speed_idx = self._tts_speed_combo.findData(round(cfg.tts_speed, 2))
        if speed_idx < 0:
            speed_idx = self._tts_speed_combo.findData(1.0)
        self._tts_speed_combo.setCurrentIndex(max(0, speed_idx))

        asr_model_idx = self._asr_model_combo.findData(cfg.asr_model_size)
        self._asr_model_combo.setCurrentIndex(max(0, asr_model_idx))
        asr_dev_idx = self._asr_device_combo.findData(cfg.asr_device)
        self._asr_device_combo.setCurrentIndex(max(0, asr_dev_idx))

        self._hotkey_edit.setText(cfg.hotkey)
        self._threshold_spin.setValue(cfg.drag_threshold)
        self._selection_checkbox.setChecked(cfg.selection_enabled)

        mode_idx = self._mode_combo.findData(cfg.translation_mode)
        self._mode_combo.setCurrentIndex(max(0, mode_idx))
        self._sync_mode_panel()

    def _collect_config(self) -> AppConfig:
        lookup_mode = str(self._lookup_mode_combo.currentData() or "ollama")
        tts_voice = str(self._tts_voice_combo.currentData() or "af_heart")
        tts_speed = float(self._tts_speed_combo.currentData() or 1.0)
        return AppConfig(
            api_key=self._api_key_edit.text().strip(),
            base_url=self._base_url_edit.text().strip() or "https://api.openai.com/v1",
            model=self._model_edit.text().strip() or "gpt-4o-mini",
            translation_mode=self._selected_translation_mode(),
            auto_fallback_enabled=self._fallback_checkbox.isChecked(),
            offline_lookup_mode=lookup_mode,
            ollama_base_url=self._ollama_url_edit.text().strip() or "http://localhost:11434/v1",
            ollama_model=self._ollama_model_combo.currentText().strip() or "qwen2.5:3b",
            argos_model_dir=self._argos_dir_edit.text().strip() or "models/argos",
            tts_model_dir=self._config.tts_model_dir or "models/tts",
            tts_voice=tts_voice,
            tts_speed=tts_speed,
            asr_model_dir=self._config.asr_model_dir or "models/asr",
            asr_model_size=str(self._asr_model_combo.currentData() or "auto"),
            asr_device=str(self._asr_device_combo.currentData() or "auto"),
            asr_vad_threshold=self._config.asr_vad_threshold,
            asr_silence_ms=self._config.asr_silence_ms,
            asr_auto_translate=self._config.asr_auto_translate,
            hotkey=self._hotkey_edit.text().strip().lower() or "alt+space",
            selection_enabled=self._selection_checkbox.isChecked(),
            drag_threshold=self._threshold_spin.value(),
        )

    def _toggle_api_key_visibility(self) -> None:
        if self._api_key_edit.echoMode() == QLineEdit.EchoMode.Password:
            self._api_key_edit.setEchoMode(QLineEdit.EchoMode.Normal)
            self._toggle_key_btn.setText("隐藏")
        else:
            self._api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
            self._toggle_key_btn.setText("显示")

    def _refresh_ollama_models(self) -> None:
        if self._ollama_list_worker and self._ollama_list_worker.isRunning():
            return
        cfg = self._collect_config()
        self._refresh_ollama_btn.setEnabled(False)
        self._test_status.setStyleSheet("font-size: 12px; color: #2563EB;")
        self._test_status.setText("正在读取本地 Ollama 已安装模型…")

        self._ollama_list_worker = OllamaModelListWorker(cfg, self)
        self._ollama_list_worker.models_loaded.connect(self._on_ollama_models_loaded)
        self._ollama_list_worker.failed.connect(self._on_test_failed)
        self._ollama_list_worker.finished.connect(lambda: self._refresh_ollama_btn.setEnabled(True))
        self._ollama_list_worker.start()

    def _on_ollama_models_loaded(self, models: list) -> None:
        current = self._ollama_model_combo.currentText().strip()
        if models:
            self._ollama_model_combo.clear()
            self._ollama_model_combo.addItems(models)
            if current in models:
                self._ollama_model_combo.setCurrentText(current)
            else:
                self._ollama_model_combo.setCurrentIndex(0)
            self._test_status.setStyleSheet("font-size: 12px; color: #16A34A;")
            self._test_status.setText(f"已同步本地 Ollama 模型（共 {len(models)} 个）：{', '.join(models)}")
        else:
            self._test_status.setStyleSheet("font-size: 12px; color: #D97706;")
            self._test_status.setText("已连接 Ollama，但本机模型列表为空，请先运行 ollama pull 拉取模型。")

    def _run_connection_test(self) -> None:
        if self._test_worker and self._test_worker.isRunning():
            return
        cfg = self._collect_config()
        target_mode = cfg.translation_mode
        self._test_btn.setEnabled(False)
        self._test_status.setStyleSheet("font-size: 12px; color: #2563EB;")
        self._test_status.setText("正在检测当前模式可用性…")

        self._test_worker = ConnectionTestWorker(cfg, target_mode=target_mode, parent=self)
        self._test_worker.succeeded.connect(self._on_test_success)
        self._test_worker.failed.connect(self._on_test_failed)
        self._test_worker.finished.connect(self._on_test_finished)
        self._test_worker.start()

    def _on_test_success(self, message: str) -> None:
        self._test_status.setStyleSheet("font-size: 12px; color: #16A34A;")
        self._test_status.setText(message)

    def _on_test_failed(self, message: str) -> None:
        self._test_status.setStyleSheet("font-size: 12px; color: #DC2626;")
        self._test_status.setText(message)

    def _on_test_finished(self) -> None:
        self._test_btn.setEnabled(True)

    def _check_asr_status(self) -> None:
        cfg = self._collect_config()
        ok, msg = SharedASREngine.check_status(cfg)
        self._test_status.setStyleSheet(
            f"font-size: 12px; color: {'#16A34A' if ok else '#DC2626'};"
        )
        self._test_status.setText(msg)

    def _toggle_tts_preview(self) -> None:
        cfg = self._collect_config()
        sample = "Welcome! Your offline American English voice is ready to go."
        self._preview_tts.toggle_speak(
            "settings_preview",
            sample,
            cfg,
            voice_override=cfg.tts_voice,
            speed_override=cfg.tts_speed,
        )

    def _on_preview_tts_loading(self, _owner: str) -> None:
        self._preview_tts_btn.setText(" 合成中…")
        self._test_status.setStyleSheet("font-size: 12px; color: #2563EB;")
        self._test_status.setText("正在加载 Kokoro-82M 离线美语声线…")

    def _on_preview_tts_started(self, _owner: str) -> None:
        self._preview_tts_btn.setIcon(create_stop_icon(12, "#DC2626"))
        self._preview_tts_btn.setText(" 停止试听")
        self._test_status.setStyleSheet("font-size: 12px; color: #16A34A;")
        self._test_status.setText("正在播放 Kokoro-82M 纯离线美语试听…")

    def _on_preview_tts_finished(self, _owner: str) -> None:
        self._preview_tts_btn.setIcon(create_speaker_icon(14, "#2563EB"))
        self._preview_tts_btn.setText(" 试听美语")

    def _on_preview_tts_error(self, _owner: str, message: str) -> None:
        self._preview_tts_btn.setIcon(create_speaker_icon(14, "#2563EB"))
        self._preview_tts_btn.setText(" 试听美语")
        self._test_status.setStyleSheet("font-size: 12px; color: #DC2626;")
        self._test_status.setText(message)

    def _save_and_close(self) -> None:
        self._preview_tts.stop()
        new_cfg = self._collect_config()
        self.settings_saved.emit(new_cfg)
        self.accept()

    def closeEvent(self, event) -> None:
        self._preview_tts.shutdown()
        for w in (self._test_worker, self._ollama_list_worker):
            if w and w.isRunning():
                w.quit()
                w.wait(500)
        super().closeEvent(event)
