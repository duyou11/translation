"""Central application controller coordinating OS hooks, UI windows, offline engines & QThread workers."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QObject, QPoint, QThread, QTimer
from PySide6.QtGui import QAction, QActionGroup, QCursor, QImage
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from app.asr_engine import LiveTranscriptionSession, MicUtteranceRecorder
from app.config import AppConfig, ConfigManager
from app.ocr_engine import OCRWorker, qimage_to_png_bytes
from app.os_monitor import (
    ClipboardExtractor,
    GlobalHotkeyManager,
    GlobalMouseMonitor,
    SelectionCaptureWorker,
    get_foreground_window_rect,
    is_excluded_foreground_window,
    is_modifier_key_pressed,
)
from app.translator import (
    AnalysisWorker,
    ChatWorker,
    OfflineLookupWorker,
    PhraseSegmentationWorker,
    TranslationWorker,
    is_primarily_english,
)
from app.tts_engine import TTSPlayer
from app.ui.chat_window import EnglishChatWindow
from app.ui.float_button import FloatTranslateButton
from app.ui.icons import create_app_icon
from app.ui.lookup_popup import OfflineLookupPopup
from app.ui.main_panel import MainInputPanel
from app.ui.result_card import FloatingResultCard
from app.ui.settings_dialog import SettingsDialog
from app.ui.snip_overlay import ScreenSnipOverlay
from app.ui.transcription_window import TranscriptionWindow


class AppController(QObject):
    """Coordinates global selection translation, main panel, offline engines, tray icon & settings."""

    def __init__(self, app: QApplication, parent=None) -> None:
        super().__init__(parent)
        self._app = app
        self.config_manager = ConfigManager()
        cfg = self.config_manager.config

        # Core UI components
        self.main_panel = MainInputPanel()
        self.main_panel.set_hotkey_hint(cfg.hotkey, cfg.selection_enabled, cfg.translation_mode)
        self.float_button = FloatTranslateButton()
        self._result_card: Optional[FloatingResultCard] = None
        self._lookup_popup: Optional[OfflineLookupPopup] = None
        self._settings_dialog: Optional[SettingsDialog] = None
        self._chat_window: Optional[EnglishChatWindow] = None
        self._transcription_window: Optional[TranscriptionWindow] = None
        self._snip_overlay: Optional[ScreenSnipOverlay] = None

        # OS monitors (settle_delay=0.02s since capture now runs ONLY on explicit click of the float button)
        self.clipboard_extractor = ClipboardExtractor(settle_delay=0.02, copy_wait=0.09)
        self.mouse_monitor = GlobalMouseMonitor(
            drag_threshold=cfg.drag_threshold,
            enabled=cfg.selection_enabled,
            parent=self,
        )
        self.hotkey_manager = GlobalHotkeyManager(parent=self)

        # Selection state
        self._capture_seq = 0
        self._drag_started_inside_app = False
        self._drag_started_in_transcript = False
        self._drag_started_in_excluded_app = False
        self._drag_started_modifier = False
        self._drag_started_hwnd = 0
        self._drag_started_rect: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._drag_started_raw_pos: tuple[int, int] = (0, 0)
        self._pending_direction = "auto"
        self._pending_anchor = QPoint()
        self._pending_direct_selection = ""

        # Track active QThreads to avoid premature GC while running
        self._panel_worker: Optional[TranslationWorker] = None
        self._panel_ocr_worker: Optional[OCRWorker] = None
        self._panel_analysis_worker: Optional[AnalysisWorker] = None
        self._panel_seg_worker: Optional[PhraseSegmentationWorker] = None
        self._card_worker: Optional[TranslationWorker] = None
        self._card_analysis_worker: Optional[AnalysisWorker] = None
        self._card_seg_worker: Optional[PhraseSegmentationWorker] = None
        self._lookup_worker: Optional[OfflineLookupWorker] = None
        self._chat_worker: Optional[ChatWorker] = None
        self._chat_analysis_worker: Optional[AnalysisWorker] = None
        self._chat_draft_worker: Optional[TranslationWorker] = None
        self._chat_bubble_trans_workers: dict[int, TranslationWorker] = {}
        self._chat_seg_workers: dict[int, PhraseSegmentationWorker] = {}
        self._transcribe_seg_workers: set[PhraseSegmentationWorker] = set()
        self._retired_threads: set[QThread] = set()

        # Offline Kokoro-82M TTS playback manager & shared faster-whisper ASR managers
        self.tts_player = TTSPlayer(self)
        self.live_asr = LiveTranscriptionSession(self)
        self.mic_recorder = MicUtteranceRecorder(self)

        # System tray
        self._mode_actions: dict[str, QAction] = {}
        self.tray_icon = self._create_tray_icon()

        self._connect_signals()

    def start(self, show_panel_on_start: bool = True) -> None:
        """Start background OS hooks, register global hotkey, and display tray icon."""
        cfg = self.config_manager.config
        self.tray_icon.show()
        self.mouse_monitor.start()

        ok, err_msg = self.hotkey_manager.register(cfg.hotkey)
        if not ok and err_msg:
            self.tray_icon.showMessage(
                "地道美语翻译",
                f"{err_msg}\n您仍可通过系统托盘图标打开主面板。",
                QSystemTrayIcon.MessageIcon.Warning,
                4000,
            )

        if show_panel_on_start:
            self.main_panel.show_and_focus()
        else:
            self.tray_icon.showMessage(
                "地道美语翻译已启动",
                f"划词即可翻译，按 {cfg.hotkey.upper()} 打开主输入面板。",
                QSystemTrayIcon.MessageIcon.Information,
                3000,
            )

    def _create_tray_icon(self) -> QSystemTrayIcon:
        cfg = self.config_manager.config
        tray = QSystemTrayIcon(create_app_icon(64), self)
        tray.setToolTip(f"地道美语翻译 ({cfg.hotkey.upper()} 呼出)")

        menu = QMenu()

        open_action = QAction("打开 / 隐藏翻译面板", menu)
        open_action.triggered.connect(self.main_panel.toggle_visibility)
        menu.addAction(open_action)

        self._selection_toggle_action = QAction("启用全局划线翻译", menu)
        self._selection_toggle_action.setCheckable(True)
        self._selection_toggle_action.setChecked(cfg.selection_enabled)
        self._selection_toggle_action.toggled.connect(self._on_selection_toggled)
        menu.addAction(self._selection_toggle_action)

        # Quick translation mode submenu (Online AI / Scheme A Argos / Scheme B Ollama)
        mode_menu = menu.addMenu("切换翻译模式")
        mode_group = QActionGroup(mode_menu)
        mode_group.setExclusive(True)
        mode_items = [
            ("ai", "在线 AI 翻译（默认）"),
            ("ollama", "方案 B：离线本地模型 (Ollama)"),
            ("argos", "方案 A：离线机翻 (Argos)"),
        ]
        for key, label in mode_items:
            act = QAction(label, mode_menu)
            act.setCheckable(True)
            act.setChecked(cfg.translation_mode == key)
            act.triggered.connect(lambda _c=False, m=key: self._on_tray_mode_selected(m))
            mode_group.addAction(act)
            mode_menu.addAction(act)
            self._mode_actions[key] = act

        settings_action = QAction("设置…", menu)
        settings_action.triggered.connect(self.open_settings)
        menu.addAction(settings_action)

        menu.addSeparator()

        quit_action = QAction("退出程序", menu)
        quit_action.triggered.connect(self.quit_app)
        menu.addAction(quit_action)

        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        return tray

    def _connect_signals(self) -> None:
        self.mouse_monitor.mouse_pressed.connect(self._on_global_mouse_pressed)
        self.mouse_monitor.selection_drag_released.connect(self._on_selection_drag_released)
        self.hotkey_manager.hotkey_triggered.connect(self.main_panel.toggle_visibility)

        self.float_button.translate_requested.connect(self._on_float_button_clicked)

        self.main_panel.translate_requested.connect(self._start_panel_translation)
        self.main_panel.analysis_requested.connect(self._start_panel_analysis)
        self.main_panel.analysis_cancelled.connect(self._cancel_panel_analysis_worker)
        self.main_panel.offline_lookup_requested.connect(self._start_offline_lookup)
        self.main_panel.speak_requested.connect(lambda txt: self._toggle_tts("panel", txt))
        self.main_panel.analysis_speak_requested.connect(lambda txt: self._toggle_tts("panel_analysis", txt))
        self.main_panel.idiom_speak_requested.connect(lambda txt: self._speak_tts_once("idiom", txt))
        self.main_panel.settings_requested.connect(self.open_settings)
        self.main_panel.chat_requested.connect(self.open_chat_window)
        self.main_panel.transcription_requested.connect(self.open_transcription_window)
        self.main_panel.mic_toggle_requested.connect(lambda: self._toggle_mic_recording("panel"))
        self.main_panel.ocr_image_requested.connect(self._start_panel_ocr_bytes)
        self.main_panel.ocr_file_requested.connect(self._start_panel_ocr_file)
        self.main_panel.screen_snip_requested.connect(self._start_panel_screen_snip)

        self.tts_player.playback_loading.connect(lambda oid: self._sync_tts_state(oid, "loading"))
        self.tts_player.playback_started.connect(lambda oid: self._sync_tts_state(oid, "playing"))
        self.tts_player.playback_finished.connect(lambda oid: self._sync_tts_state(oid, "idle"))
        self.tts_player.playback_error.connect(self._on_tts_error)

        self.live_asr.caption_received.connect(self._on_live_asr_caption)
        self.live_asr.status_changed.connect(self._on_live_asr_status)
        self.live_asr.level_changed.connect(self._on_live_asr_level)
        self.live_asr.running_changed.connect(self._on_live_asr_running)
        self.live_asr.error_occurred.connect(self._on_live_asr_error)

        self.mic_recorder.state_changed.connect(self._on_mic_state_changed)
        self.mic_recorder.status_changed.connect(self._on_mic_status_changed)
        self.mic_recorder.transcription_ready.connect(self._on_mic_transcription_ready)
        self.mic_recorder.error_occurred.connect(self._on_mic_error)

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.main_panel.toggle_visibility()

    def _on_tray_mode_selected(self, mode: str) -> None:
        cfg = self.config_manager.update(translation_mode=mode)
        self.main_panel.set_hotkey_hint(cfg.hotkey, cfg.selection_enabled, cfg.translation_mode)
        if self._chat_window is not None:
            self._chat_window.sync_configured_model(cfg.translation_mode, cfg.model, cfg.ollama_model)

    def _on_selection_toggled(self, checked: bool) -> None:
        self.mouse_monitor.set_enabled(checked)
        cfg = self.config_manager.update(selection_enabled=checked)
        self.main_panel.set_hotkey_hint(cfg.hotkey, cfg.selection_enabled, cfg.translation_mode)
        if not checked:
            self.float_button.dismiss()

    def _is_point_in_own_window(self, point: QPoint) -> bool:
        own_windows = [
            self.main_panel,
            self.float_button,
            self._result_card,
            self._lookup_popup,
            self._settings_dialog,
            self._chat_window,
            self._transcription_window,
            self._snip_overlay,
            self._app.activePopupWidget(),
        ]
        for win in own_windows:
            if win is not None and win.isVisible() and win.frameGeometry().contains(point):
                return True
        return False

    # ------------------------------------------------------------------
    # Path 1: Zero-interference global selection -> float button -> on-click capture -> card
    # ------------------------------------------------------------------
    @staticmethod
    def _is_window_chrome_drag(
        press_pos: tuple[int, int],
        rect: tuple[int, int, int, int],
    ) -> bool:
        """Ignore drags starting on a window's titlebar, thin borders, or rightmost scrollbar."""
        left, top, right, bottom = rect
        if right <= left or bottom <= top:
            return False
        px, py = press_pos
        if not (left <= px <= right and top <= py <= bottom):
            return False
        if (py - top) <= 34:
            return True  # Window titlebar / tab bar drag
        if (right - px) <= 22 or (px - left) <= 8 or (bottom - py) <= 12:
            return True  # Right vertical scrollbar or window resize border
        return False

    def _on_global_mouse_pressed(self, raw_x: int, raw_y: int) -> None:
        cursor_pos = QCursor.pos()
        self._drag_started_in_transcript = (
            self._transcription_window is not None
            and self._transcription_window.is_point_in_transcript_area(cursor_pos)
        )
        self._drag_started_inside_app = self._is_point_in_own_window(cursor_pos)
        self._drag_started_modifier = is_modifier_key_pressed()
        self._drag_started_raw_pos = (raw_x, raw_y)
        self._drag_started_hwnd, self._drag_started_rect = get_foreground_window_rect()
        # Check screenshot tools / terminals / IDEs AT mouse press (snipping overlays close on release)
        self._drag_started_in_excluded_app = (
            False if self._drag_started_inside_app else is_excluded_foreground_window()
        )

        popup = self._app.activePopupWidget()
        clicked_in_menu = popup is not None and popup.isVisible() and popup.frameGeometry().contains(cursor_pos)
        clicked_in_lookup = (
            self._lookup_popup is not None
            and self._lookup_popup.isVisible()
            and self._lookup_popup.frameGeometry().contains(cursor_pos)
        )

        # Clicking outside the offline word/phrase lookup popup closes it
        if self._lookup_popup is not None and self._lookup_popup.isVisible() and not clicked_in_lookup:
            self._close_lookup_popup()

        # Clicking outside the float button dismisses it immediately
        if self.float_button.isVisible() and not self.float_button.frameGeometry().contains(cursor_pos):
            self.float_button.dismiss()
            self._pending_direct_selection = ""
            self._capture_seq += 1

        # Clicking outside the result card (and not inside its lookup popup or context menu) destroys it
        if (
            self._result_card is not None
            and self._result_card.isVisible()
            and not self._result_card.frameGeometry().contains(cursor_pos)
            and not clicked_in_menu
            and not clicked_in_lookup
        ):
            self._close_result_card()

    def _on_selection_drag_released(self, _raw_x: int, _raw_y: int) -> None:
        """Show the non-focus-stealing capsule WITHOUT sending Ctrl+C or touching the clipboard!"""
        cursor_pos = QCursor.pos()
        started_inside = self._drag_started_inside_app
        started_in_transcript = self._drag_started_in_transcript
        started_excluded = self._drag_started_in_excluded_app
        started_modifier = self._drag_started_modifier
        started_hwnd = self._drag_started_hwnd
        started_rect = self._drag_started_rect
        started_pos = self._drag_started_raw_pos

        self._drag_started_inside_app = False
        self._drag_started_in_transcript = False
        self._drag_started_in_excluded_app = False
        self._drag_started_modifier = False

        # Direct selection inside TranscriptionWindow's continuous text -> pop up floating [译 | >]
        if started_in_transcript and self._transcription_window is not None:
            if not started_modifier and not is_modifier_key_pressed():
                selected = self._transcription_window.transcript_edit.selected_clean_text()
                if selected:
                    self._pending_direct_selection = selected
                    self._pending_anchor = cursor_pos
                    self.float_button.show_near_cursor(cursor_pos)
            return

        if (
            started_inside
            or started_excluded
            or started_modifier
            or is_modifier_key_pressed()
            or self._is_point_in_own_window(cursor_pos)
            or is_excluded_foreground_window()
        ):
            return

        # Skip if the foreground window moved or resized during the drag (titlebar/border drag)
        now_hwnd, now_rect = get_foreground_window_rect()
        if started_hwnd and now_hwnd == started_hwnd and started_rect != (0, 0, 0, 0) and now_rect != started_rect:
            return
        if self._is_window_chrome_drag(started_pos, now_rect if now_rect != (0, 0, 0, 0) else started_rect):
            return

        # Zero keyboard/clipboard side effects on drag release: user's native Ctrl+C & selection stay 100% intact!
        self._pending_direct_selection = ""
        self._pending_anchor = cursor_pos
        self.float_button.show_near_cursor(cursor_pos)

    def _on_float_button_clicked(self, direction: str = "auto") -> None:
        """Only NOW (on explicit click of '译') capture selection (directly for transcript, Ctrl+C for external apps)."""
        direct_text = self._pending_direct_selection.strip()
        self._pending_direct_selection = ""
        if direct_text:
            self._open_card_and_translate(direct_text, direction, self._pending_anchor)
            return

        self._capture_seq += 1
        req_id = self._capture_seq
        self._pending_direction = direction

        worker = SelectionCaptureWorker(req_id, self.clipboard_extractor, self)
        worker.text_captured.connect(self._on_selection_captured)
        worker.capture_blocked.connect(self._on_selection_capture_blocked)
        self._track_thread(worker)
        worker.start()

    def _on_selection_captured(self, req_id: int, text: str) -> None:
        if req_id != self._capture_seq:
            return
        cleaned = text.strip()
        if not cleaned:
            return

        self._open_card_and_translate(cleaned, self._pending_direction, self._pending_anchor)

    def _on_selection_capture_blocked(self, req_id: int, message: str) -> None:
        if req_id != self._capture_seq:
            return
        self._close_lookup_popup()
        self._close_result_card()

        card = FloatingResultCard("管理员权限窗口取词受限")
        card.closed.connect(self._on_result_card_closed)
        card.open_settings_requested.connect(self.open_settings)
        self._result_card = card
        card.show_near_point(self._pending_anchor)
        card.show_error(message)

    def _open_card_and_translate(self, text: str, direction: str, anchor: QPoint) -> None:
        self._close_lookup_popup()
        self._close_result_card()

        card = FloatingResultCard(text)
        card.closed.connect(self._on_result_card_closed)
        card.open_settings_requested.connect(self.open_settings)
        card.analysis_requested.connect(self._start_card_analysis)
        card.analysis_cancelled.connect(self._cancel_card_analysis_worker)
        card.offline_lookup_requested.connect(self._start_offline_lookup)
        card.speak_requested.connect(lambda txt: self._toggle_tts("card", txt))
        card.analysis_speak_requested.connect(lambda txt: self._toggle_tts("card_analysis", txt))
        card.idiom_speak_requested.connect(lambda txt: self._speak_tts_once("idiom", txt))
        self._result_card = card

        card.show_near_point(anchor)
        card.start_streaming()

        worker = TranslationWorker(
            text,
            self.config_manager.config,
            stream=True,
            force_direction=direction,
            parent=self,
        )
        self._card_worker = worker
        worker.mode_resolved.connect(
            lambda mode, fb, reason, w=worker: self._on_card_mode_resolved(w, mode, fb, reason)
        )
        worker.token_received.connect(lambda tok, w=worker: self._on_card_token(w, tok))
        worker.translation_corrected.connect(lambda fixed, w=worker: self._on_card_corrected(w, fixed))
        worker.finished_translation.connect(
            lambda full, mode, w=worker: self._on_card_finished(w, full, mode)
        )
        worker.error_occurred.connect(lambda err, w=worker: self._on_card_error(w, err))
        self._track_thread(worker)
        worker.start()

    def _on_card_mode_resolved(
        self, worker: TranslationWorker, effective_mode: str, is_fallback: bool, reason: str
    ) -> None:
        if worker is self._card_worker and self._result_card is not None:
            self._result_card.apply_effective_mode(effective_mode, is_fallback, reason)

    def _on_card_token(self, worker: TranslationWorker, token: str) -> None:
        if worker is self._card_worker and self._result_card is not None:
            self._result_card.append_token(token)

    def _on_card_corrected(self, worker: TranslationWorker, fixed_text: str) -> None:
        if worker is self._card_worker and self._result_card is not None:
            self._result_card.replace_output_text(fixed_text)

    @staticmethod
    def _resolve_english_segmentation_target(source_text: str, output_text: str) -> tuple[str, str]:
        """Core principle: always run English word/phrase segmentation on whichever side is English."""
        if output_text.strip() and is_primarily_english(output_text):
            return output_text, "output"
        if source_text.strip() and is_primarily_english(source_text):
            return source_text, "source"
        return "", ""

    def _on_card_finished(self, worker: TranslationWorker, full_text: str, effective_mode: str) -> None:
        if worker is self._card_worker and self._result_card is not None:
            self._result_card.finish_streaming(full_text, effective_mode)
            self._card_worker = None
            src_text = self._result_card._source_view.toPlainText()
            out_text = self._result_card._output.toPlainText()
            en_text, target_side = self._resolve_english_segmentation_target(src_text, out_text)
            if en_text:
                self._start_card_segmentation(en_text, target_side, effective_mode)

    def _on_card_error(self, worker: TranslationWorker, message: str) -> None:
        if worker is self._card_worker and self._result_card is not None:
            self._result_card.show_error(message)
            self._card_worker = None

    def _start_card_segmentation(self, english_text: str, target_side: str, effective_mode: str) -> None:
        self._cancel_card_seg_worker()
        seg_worker = PhraseSegmentationWorker(
            translated_text=english_text,
            effective_mode=effective_mode,
            config=self.config_manager.config,
            parent=self,
        )
        self._card_seg_worker = seg_worker
        seg_worker.spans_ready.connect(
            lambda spans, w=seg_worker, side=target_side: self._on_card_spans_ready(w, spans, side)
        )
        self._track_thread(seg_worker)
        seg_worker.start()

    def _on_card_spans_ready(
        self, worker: PhraseSegmentationWorker, spans: list, target_side: str
    ) -> None:
        if worker is self._card_seg_worker and self._result_card is not None:
            self._result_card.apply_phrase_spans(spans, target_side)
            self._card_seg_worker = None

    def _close_result_card(self) -> None:
        self._cancel_card_worker()
        self._cancel_card_analysis_worker()
        self._cancel_card_seg_worker()
        self._close_lookup_popup()
        self.tts_player.stop_if_owner("card")
        self.tts_player.stop_if_owner("card_analysis")
        if self._result_card is not None:
            card = self._result_card
            self._result_card = None
            try:
                card.close()
            except RuntimeError:
                pass

    def _on_result_card_closed(self) -> None:
        self._cancel_card_worker()
        self._cancel_card_analysis_worker()
        self._cancel_card_seg_worker()
        self._close_lookup_popup()
        self.tts_player.stop_if_owner("card")
        self.tts_player.stop_if_owner("card_analysis")
        self._result_card = None

    def _cancel_card_worker(self) -> None:
        if self._card_worker is not None:
            self._card_worker.cancel()
            self._card_worker = None

    def _cancel_card_analysis_worker(self) -> None:
        if self._card_analysis_worker is not None:
            self._card_analysis_worker.cancel()
            self._card_analysis_worker = None

    def _cancel_card_seg_worker(self) -> None:
        if self._card_seg_worker is not None:
            self._card_seg_worker.cancel()
            self._card_seg_worker = None

    def _start_card_analysis(self, selected: str, full_translation: str, source_text: str) -> None:
        if self._result_card is None:
            return
        self._cancel_card_analysis_worker()
        self._result_card.start_analysis_loading(selected)

        worker = AnalysisWorker(
            selected_text=selected,
            full_translation=full_translation,
            source_text=source_text,
            config=self.config_manager.config,
            effective_mode=self._result_card._effective_mode,
            parent=self,
        )
        self._card_analysis_worker = worker
        worker.syntax_ready.connect(
            lambda eng, segs, w=worker: self._on_card_syntax_ready(w, eng, segs)
        )
        worker.enrichment_ready.connect(
            lambda complex_sents, idioms, notes, w=worker: self._on_card_enrichment_ready(
                w, complex_sents, idioms, notes
            )
        )
        worker.enrichment_failed.connect(
            lambda err, w=worker: self._on_card_enrichment_failed(w, err)
        )
        worker.structured_analysis_ready.connect(
            lambda eng, segs, idioms, notes, w=worker: self._on_card_analysis_ready(w, eng, segs, idioms, notes)
        )
        worker.error_occurred.connect(lambda err, w=worker: self._on_card_analysis_error(w, err))
        self._track_thread(worker)
        worker.start()

    def _on_card_syntax_ready(self, worker: AnalysisWorker, english_text: str, segments: list) -> None:
        if worker is self._card_analysis_worker and self._result_card is not None:
            self._result_card.show_analysis_syntax(english_text, segments)

    def _on_card_enrichment_ready(
        self, worker: AnalysisWorker, complex_sentences: list, idioms: list, notes: list
    ) -> None:
        if worker is self._card_analysis_worker and self._result_card is not None:
            self._result_card.show_analysis_enrichment(complex_sentences, idioms, notes)
            self._card_analysis_worker = None

    def _on_card_enrichment_failed(self, worker: AnalysisWorker, error_msg: str) -> None:
        if worker is self._card_analysis_worker and self._result_card is not None:
            self._result_card.show_analysis_enrichment([], [], [], error_note=error_msg)
            self._card_analysis_worker = None

    def _on_card_analysis_ready(
        self, worker: AnalysisWorker, english_text: str, segments: list, idioms: list, notes: list
    ) -> None:
        if worker is self._card_analysis_worker and self._result_card is not None:
            self._result_card.show_analysis_result(english_text, segments, idioms, notes)
            self._card_analysis_worker = None

    def _on_card_analysis_error(self, worker: AnalysisWorker, message: str) -> None:
        if worker is self._card_analysis_worker and self._result_card is not None:
            self._result_card.show_analysis_error(message)
            self._card_analysis_worker = None

    # ------------------------------------------------------------------
    # Path 2: Main Input Panel streaming translation & analysis
    # ------------------------------------------------------------------
    def _start_panel_translation(self, text: str, direction: str = "auto") -> None:
        self._cancel_panel_ocr_worker()
        if self._snip_overlay is not None:
            try:
                self._snip_overlay.close()
            except RuntimeError:
                pass
            self._snip_overlay = None
        if self._panel_worker is not None:
            self._panel_worker.cancel()
            self._panel_worker = None
        self._cancel_panel_analysis_worker()
        self._cancel_panel_seg_worker()
        self._close_lookup_popup()

        self.main_panel.begin_streaming()

        worker = TranslationWorker(
            text,
            self.config_manager.config,
            stream=True,
            force_direction=direction,
            parent=self,
        )
        self._panel_worker = worker
        worker.mode_resolved.connect(
            lambda mode, fb, reason, w=worker: self._on_panel_mode_resolved(w, mode, fb, reason)
        )
        worker.token_received.connect(lambda tok, w=worker: self._on_panel_token(w, tok))
        worker.translation_corrected.connect(lambda fixed, w=worker: self._on_panel_corrected(w, fixed))
        worker.finished_translation.connect(
            lambda full, mode, w=worker: self._on_panel_finished(w, full, mode)
        )
        worker.error_occurred.connect(lambda err, w=worker: self._on_panel_error(w, err))
        self._track_thread(worker)
        worker.start()

    def _on_panel_mode_resolved(
        self, worker: TranslationWorker, effective_mode: str, is_fallback: bool, reason: str
    ) -> None:
        if worker is self._panel_worker:
            self.main_panel.apply_effective_mode(effective_mode, is_fallback, reason)

    def _on_panel_token(self, worker: TranslationWorker, token: str) -> None:
        if worker is self._panel_worker:
            self.main_panel.append_output_token(token)

    def _on_panel_corrected(self, worker: TranslationWorker, fixed_text: str) -> None:
        if worker is self._panel_worker:
            self.main_panel.replace_output_text(fixed_text)

    def _on_panel_finished(self, worker: TranslationWorker, full_text: str, effective_mode: str) -> None:
        if worker is self._panel_worker:
            self.main_panel.finish_streaming(full_text, effective_mode)
            self._panel_worker = None
            src_text = self.main_panel.source_input.toPlainText()
            out_text = self.main_panel.target_output.toPlainText()
            en_text, target_side = self._resolve_english_segmentation_target(src_text, out_text)
            if en_text:
                self._start_panel_segmentation(en_text, target_side, effective_mode)

    def _on_panel_error(self, worker: TranslationWorker, message: str) -> None:
        if worker is self._panel_worker:
            self.main_panel.show_error(message)
            self._panel_worker = None

    # ---- Offline Local OCR (RapidOCR ONNX: Paste / Drop / Pick / Screen Snip) ----
    def _cancel_panel_ocr_worker(self) -> None:
        if self._panel_ocr_worker is not None:
            self._panel_ocr_worker.cancel()
            self._panel_ocr_worker = None

    def _start_panel_screen_snip(self) -> None:
        self.float_button.dismiss()
        self._close_lookup_popup()
        self._close_result_card()
        if self._snip_overlay is not None:
            try:
                self._snip_overlay.close()
            except RuntimeError:
                pass
            self._snip_overlay = None

        self.main_panel.hide()
        QTimer.singleShot(140, self._launch_snip_overlay)

    def _launch_snip_overlay(self) -> None:
        overlay = ScreenSnipOverlay()
        overlay.region_captured.connect(self._on_snip_region_captured)
        overlay.cancelled.connect(self._on_snip_cancelled)
        self._snip_overlay = overlay
        overlay.start_snip()

    def _on_snip_region_captured(self, image: QImage) -> None:
        self._snip_overlay = None
        self.main_panel.show_and_focus()
        png_bytes = qimage_to_png_bytes(image)
        if png_bytes:
            self._start_panel_ocr_bytes(png_bytes)

    def _on_snip_cancelled(self) -> None:
        self._snip_overlay = None
        self.main_panel.show_and_focus()

    def _start_panel_ocr_bytes(self, png_bytes: bytes) -> None:
        if not png_bytes:
            return
        self._cancel_panel_ocr_worker()
        self.main_panel.set_ocr_busy(True, "正在进行本地离线 OCR 识图…")

        worker = OCRWorker(image_bytes=png_bytes, parent=self)
        self._panel_ocr_worker = worker
        worker.finished_text.connect(lambda txt, w=worker: self._on_panel_ocr_finished(w, txt))
        worker.error_occurred.connect(lambda err, w=worker: self._on_panel_ocr_error(w, err))
        self._track_thread(worker)
        worker.start()

    def _start_panel_ocr_file(self, file_path: str) -> None:
        if not file_path:
            return
        self._cancel_panel_ocr_worker()
        self.main_panel.set_ocr_busy(True, "正在读取图片并进行本地离线 OCR 识图…")

        worker = OCRWorker(image_path=file_path, parent=self)
        self._panel_ocr_worker = worker
        worker.finished_text.connect(lambda txt, w=worker: self._on_panel_ocr_finished(w, txt))
        worker.error_occurred.connect(lambda err, w=worker: self._on_panel_ocr_error(w, err))
        self._track_thread(worker)
        worker.start()

    def _on_panel_ocr_finished(self, worker: OCRWorker, text: str) -> None:
        if worker is self._panel_ocr_worker:
            self._panel_ocr_worker = None
            self.main_panel.set_ocr_busy(False)
            self.main_panel.apply_ocr_text(text, auto_translate=True)

    def _on_panel_ocr_error(self, worker: OCRWorker, message: str) -> None:
        if worker is self._panel_ocr_worker:
            self._panel_ocr_worker = None
            self.main_panel.set_ocr_busy(False, message.splitlines()[0])

    def _start_panel_segmentation(self, english_text: str, target_side: str, effective_mode: str) -> None:
        self._cancel_panel_seg_worker()
        seg_worker = PhraseSegmentationWorker(
            translated_text=english_text,
            effective_mode=effective_mode,
            config=self.config_manager.config,
            parent=self,
        )
        self._panel_seg_worker = seg_worker
        seg_worker.spans_ready.connect(
            lambda spans, w=seg_worker, side=target_side, txt=english_text: self._on_panel_spans_ready(
                w, spans, side, txt
            )
        )
        self._track_thread(seg_worker)
        seg_worker.start()

    def _on_panel_spans_ready(
        self, worker: PhraseSegmentationWorker, spans: list, target_side: str, expected_text: str
    ) -> None:
        if worker is self._panel_seg_worker:
            # Guard against user already editing source_input while segmentation ran
            if target_side == "source" and self.main_panel.source_input.toPlainText() != expected_text:
                self._panel_seg_worker = None
                return
            self.main_panel.apply_phrase_spans(spans, target_side)
            self._panel_seg_worker = None

    def _cancel_panel_seg_worker(self) -> None:
        if self._panel_seg_worker is not None:
            self._panel_seg_worker.cancel()
            self._panel_seg_worker = None

    def _cancel_panel_analysis_worker(self) -> None:
        if self._panel_analysis_worker is not None:
            self._panel_analysis_worker.cancel()
            self._panel_analysis_worker = None

    def _start_panel_analysis(self, selected: str, full_translation: str, source_text: str) -> None:
        self._cancel_panel_analysis_worker()
        self.main_panel.start_analysis_loading(selected)

        worker = AnalysisWorker(
            selected_text=selected,
            full_translation=full_translation,
            source_text=source_text,
            config=self.config_manager.config,
            effective_mode=self.main_panel._effective_mode,
            parent=self,
        )
        self._panel_analysis_worker = worker
        worker.syntax_ready.connect(
            lambda eng, segs, w=worker: self._on_panel_syntax_ready(w, eng, segs)
        )
        worker.enrichment_ready.connect(
            lambda complex_sents, idioms, notes, w=worker: self._on_panel_enrichment_ready(
                w, complex_sents, idioms, notes
            )
        )
        worker.enrichment_failed.connect(
            lambda err, w=worker: self._on_panel_enrichment_failed(w, err)
        )
        worker.structured_analysis_ready.connect(
            lambda eng, segs, idioms, notes, w=worker: self._on_panel_analysis_ready(w, eng, segs, idioms, notes)
        )
        worker.error_occurred.connect(lambda err, w=worker: self._on_panel_analysis_error(w, err))
        self._track_thread(worker)
        worker.start()

    def _on_panel_syntax_ready(self, worker: AnalysisWorker, english_text: str, segments: list) -> None:
        if worker is self._panel_analysis_worker:
            self.main_panel.show_analysis_syntax(english_text, segments)

    def _on_panel_enrichment_ready(
        self, worker: AnalysisWorker, complex_sentences: list, idioms: list, notes: list
    ) -> None:
        if worker is self._panel_analysis_worker:
            self.main_panel.show_analysis_enrichment(complex_sentences, idioms, notes)
            self._panel_analysis_worker = None

    def _on_panel_enrichment_failed(self, worker: AnalysisWorker, error_msg: str) -> None:
        if worker is self._panel_analysis_worker:
            self.main_panel.show_analysis_enrichment([], [], [], error_note=error_msg)
            self._panel_analysis_worker = None

    def _on_panel_analysis_ready(
        self, worker: AnalysisWorker, english_text: str, segments: list, idioms: list, notes: list
    ) -> None:
        if worker is self._panel_analysis_worker:
            self.main_panel.show_analysis_result(english_text, segments, idioms, notes)
            self._panel_analysis_worker = None

    def _on_panel_analysis_error(self, worker: AnalysisWorker, message: str) -> None:
        if worker is self._panel_analysis_worker:
            self.main_panel.show_analysis_error(message)
            self._panel_analysis_worker = None

    # ------------------------------------------------------------------
    # Offline Word / Phrase Click Lookup Popup (bottom-right of clicked span)
    # ------------------------------------------------------------------
    def _start_offline_lookup(
        self,
        snippet: str,
        kind: str,
        full_translation: str,
        source_text: str,
        anchor: QPoint,
    ) -> None:
        self._close_lookup_popup()

        cfg = self.config_manager.config
        popup = OfflineLookupPopup(snippet, kind, cfg.offline_lookup_mode)
        popup.closed.connect(self._on_lookup_popup_closed)
        popup.speak_requested.connect(lambda txt: self._toggle_tts("lookup", txt))
        self._lookup_popup = popup
        popup.show_at_bottom_right(anchor)
        popup.start_streaming()

        worker = OfflineLookupWorker(
            snippet=snippet,
            kind=kind,
            full_translation=full_translation,
            source_text=source_text,
            config=cfg,
            parent=self,
        )
        self._lookup_worker = worker
        worker.token_received.connect(lambda tok, w=worker: self._on_lookup_token(w, tok))
        worker.finished_lookup.connect(lambda full, w=worker: self._on_lookup_finished(w, full))
        worker.error_occurred.connect(lambda err, w=worker: self._on_lookup_error(w, err))
        self._track_thread(worker)
        worker.start()

    def _on_lookup_token(self, worker: OfflineLookupWorker, token: str) -> None:
        if worker is self._lookup_worker and self._lookup_popup is not None:
            self._lookup_popup.append_token(token)

    def _on_lookup_finished(self, worker: OfflineLookupWorker, full_text: str) -> None:
        if worker is self._lookup_worker and self._lookup_popup is not None:
            self._lookup_popup.finish_streaming(full_text)
            self._lookup_worker = None

    def _on_lookup_error(self, worker: OfflineLookupWorker, message: str) -> None:
        if worker is self._lookup_worker and self._lookup_popup is not None:
            self._lookup_popup.show_error(message)
            self._lookup_worker = None

    def _close_lookup_popup(self) -> None:
        self.tts_player.stop_if_owner("lookup")
        if self._lookup_worker is not None:
            self._lookup_worker.cancel()
            self._lookup_worker = None
        if self._lookup_popup is not None:
            popup = self._lookup_popup
            self._lookup_popup = None
            try:
                popup.close()
            except RuntimeError:
                pass

    def _on_lookup_popup_closed(self) -> None:
        self.tts_player.stop_if_owner("lookup")
        if self._lookup_worker is not None:
            self._lookup_worker.cancel()
            self._lookup_worker = None
        self._lookup_popup = None

    # ------------------------------------------------------------------
    # Offline Kokoro-82M English TTS coordination
    # ------------------------------------------------------------------
    def _toggle_tts(self, owner_id: str, text: str) -> None:
        self.tts_player.toggle_speak(owner_id, text, self.config_manager.config)

    def _speak_tts_once(self, owner_id: str, text: str) -> None:
        self.tts_player.speak(owner_id, text, self.config_manager.config)

    def _sync_tts_state(self, owner_id: str, state: str) -> None:
        if owner_id == "lookup" and self._lookup_popup is not None:
            self._lookup_popup.set_speaking_state(state)
        elif owner_id == "card" and self._result_card is not None:
            self._result_card.set_speaking_state(state)
        elif owner_id == "card_analysis" and self._result_card is not None:
            self._result_card.set_analysis_speaking_state(state)
        elif owner_id == "panel":
            self.main_panel.set_speaking_state(state)
        elif owner_id == "panel_analysis":
            self.main_panel.set_analysis_speaking_state(state)
        elif owner_id == "chat_analysis" and self._chat_window is not None:
            self._chat_window.set_analysis_speaking_state(state)
        elif owner_id.startswith("chat_bubble_") and self._chat_window is not None:
            try:
                bid = int(owner_id.removeprefix("chat_bubble_"))
                self._chat_window.set_bubble_speaking_state(bid, state)
            except ValueError:
                pass

    def _on_tts_error(self, owner_id: str, message: str) -> None:
        self._sync_tts_state(owner_id, "idle")
        if owner_id in ("panel", "panel_analysis", "idiom"):
            self.main_panel.show_tts_status(f"语音朗读失败：{message.splitlines()[0]}")
        elif (owner_id == "chat_analysis" or owner_id.startswith("chat_bubble_")) and self._chat_window is not None:
            self._chat_window.show_status_message(f"语音朗读失败：{message.splitlines()[0]}")
        else:
            self.tray_icon.showMessage(
                "语音朗读提示",
                message,
                QSystemTrayIcon.MessageIcon.Warning,
                3500,
            )

    # ------------------------------------------------------------------
    # Path 3: Settings Dialog
    # ------------------------------------------------------------------
    def open_settings(self) -> None:
        self.float_button.dismiss()
        self._close_lookup_popup()
        self._close_result_card()

        if self._settings_dialog is not None and self._settings_dialog.isVisible():
            self._settings_dialog.raise_()
            self._settings_dialog.activateWindow()
            return

        dialog = SettingsDialog(
            self.config_manager.config,
            parent=self.main_panel if self.main_panel.isVisible() else None,
        )
        dialog.settings_saved.connect(self._apply_settings)
        self._settings_dialog = dialog
        dialog.exec()
        self._settings_dialog = None

    def _apply_settings(self, new_config: AppConfig) -> None:
        old_hotkey = self.config_manager.config.hotkey
        self.config_manager.save(new_config)

        self.mouse_monitor.set_enabled(new_config.selection_enabled)
        self.mouse_monitor.set_drag_threshold(new_config.drag_threshold)

        self._selection_toggle_action.blockSignals(True)
        self._selection_toggle_action.setChecked(new_config.selection_enabled)
        self._selection_toggle_action.blockSignals(False)

        for key, act in self._mode_actions.items():
            act.blockSignals(True)
            act.setChecked(key == new_config.translation_mode)
            act.blockSignals(False)

        if not new_config.selection_enabled:
            self.float_button.dismiss()

        if new_config.hotkey != old_hotkey or not self.hotkey_manager.current_hotkey:
            ok, err_msg = self.hotkey_manager.register(new_config.hotkey)
            if not ok and err_msg:
                self.tray_icon.showMessage(
                    "快捷键设置提示",
                    err_msg,
                    QSystemTrayIcon.MessageIcon.Warning,
                    3500,
                )

        self.tray_icon.setToolTip(f"地道美语翻译 ({new_config.hotkey.upper()} 呼出)")
        self.main_panel.set_hotkey_hint(
            new_config.hotkey,
            new_config.selection_enabled,
            new_config.translation_mode,
        )
        if self._chat_window is not None:
            self._chat_window.sync_configured_model(
                new_config.translation_mode,
                new_config.model,
                new_config.ollama_model,
            )

    # ------------------------------------------------------------------
    # Path 4: Independent Pure-English AI Chat Window
    # ------------------------------------------------------------------
    def open_chat_window(self) -> None:
        cfg = self.config_manager.config
        if self._chat_window is None:
            win = EnglishChatWindow()
            win.topic_start_requested.connect(self._on_chat_topic_start)
            win.message_send_requested.connect(self._on_chat_message_send)
            win.stop_generation_requested.connect(self._stop_chat_generation)
            win.bubble_translate_requested.connect(self._start_chat_bubble_translation)
            win.draft_translate_requested.connect(self._start_chat_draft_translation)
            win.mic_toggle_requested.connect(lambda: self._toggle_mic_recording("chat"))
            win.analysis_requested.connect(self._start_chat_analysis)
            win.analysis_cancelled.connect(self._cancel_chat_analysis_worker)
            win.offline_lookup_requested.connect(self._start_offline_lookup)
            win.bubble_speak_requested.connect(
                lambda bid, txt: self._toggle_tts(f"chat_bubble_{bid}", txt)
            )
            win.analysis_speak_requested.connect(lambda txt: self._toggle_tts("chat_analysis", txt))
            win.idiom_speak_requested.connect(lambda txt: self._speak_tts_once("idiom", txt))
            self._chat_window = win

        self._chat_window.sync_configured_model(cfg.translation_mode, cfg.model, cfg.ollama_model)
        self._chat_window.show_and_focus()

    def _on_chat_topic_start(self) -> None:
        self._start_chat_turn([], initiate_topic=True)

    def _on_chat_message_send(self, history: list) -> None:
        if self._chat_window is not None and history:
            user_bid = self._chat_window.last_user_bubble_id()
            last_text = str(history[-1].get("content", ""))
            if user_bid is not None and last_text and is_primarily_english(last_text):
                self._start_chat_bubble_segmentation(
                    user_bid, last_text, self._chat_window.effective_mode
                )
        self._start_chat_turn(history, initiate_topic=False)

    def _start_chat_turn(self, history: list, initiate_topic: bool = False) -> None:
        if self._chat_window is None:
            return
        self._cancel_chat_worker()
        self._chat_window.begin_assistant_reply()

        worker = ChatWorker(
            history=history,
            config=self.config_manager.config,
            initiate_topic=initiate_topic,
            parent=self,
        )
        self._chat_worker = worker
        worker.mode_resolved.connect(
            lambda mode, fb, label, w=worker: self._on_chat_mode_resolved(w, mode, fb, label)
        )
        worker.token_received.connect(lambda tok, w=worker: self._on_chat_token(w, tok))
        worker.reply_corrected.connect(lambda fixed, w=worker: self._on_chat_corrected(w, fixed))
        worker.finished_reply.connect(
            lambda full, mode, w=worker: self._on_chat_finished(w, full, mode)
        )
        worker.error_occurred.connect(lambda err, w=worker: self._on_chat_error(w, err))
        self._track_thread(worker)
        worker.start()

    def _stop_chat_generation(self) -> None:
        self._cancel_chat_worker()
        if self._chat_window is not None:
            bid = self._chat_window.handle_generation_stopped()
            if bid is not None:
                bubble = self._chat_window._bubbles.get(bid)
                if bubble is not None and is_primarily_english(bubble.english_text()):
                    self._start_chat_bubble_segmentation(
                        bid, bubble.english_text(), self._chat_window.effective_mode
                    )

    def _on_chat_mode_resolved(
        self, worker: ChatWorker, effective_mode: str, is_fallback: bool, label: str
    ) -> None:
        if worker is self._chat_worker and self._chat_window is not None:
            self._chat_window.apply_effective_mode(effective_mode, is_fallback, label)

    def _on_chat_token(self, worker: ChatWorker, token: str) -> None:
        if worker is self._chat_worker and self._chat_window is not None:
            self._chat_window.append_assistant_token(token)

    def _on_chat_corrected(self, worker: ChatWorker, fixed_text: str) -> None:
        if worker is self._chat_worker and self._chat_window is not None:
            self._chat_window.replace_assistant_text(fixed_text)

    def _on_chat_finished(self, worker: ChatWorker, full_text: str, effective_mode: str) -> None:
        if worker is self._chat_worker and self._chat_window is not None:
            bid = self._chat_window.finish_assistant_reply(full_text, effective_mode)
            self._chat_worker = None
            if bid is not None:
                bubble = self._chat_window._bubbles.get(bid)
                en_text = bubble.english_text() if bubble is not None else full_text
                if en_text and is_primarily_english(en_text):
                    self._start_chat_bubble_segmentation(bid, en_text, effective_mode)

    def _on_chat_error(self, worker: ChatWorker, message: str) -> None:
        if worker is self._chat_worker and self._chat_window is not None:
            self._chat_window.show_assistant_error(message)
            self._chat_worker = None

    def _start_chat_bubble_segmentation(
        self, bubble_id: int, english_text: str, effective_mode: str
    ) -> None:
        prev = self._chat_seg_workers.pop(bubble_id, None)
        if prev is not None:
            prev.cancel()

        seg_worker = PhraseSegmentationWorker(
            translated_text=english_text,
            effective_mode=effective_mode,
            config=self.config_manager.config,
            parent=self,
        )
        self._chat_seg_workers[bubble_id] = seg_worker
        seg_worker.spans_ready.connect(
            lambda spans, w=seg_worker, bid=bubble_id: self._on_chat_spans_ready(w, bid, spans)
        )
        self._track_thread(seg_worker)
        seg_worker.start()

    def _on_chat_spans_ready(
        self, worker: PhraseSegmentationWorker, bubble_id: int, spans: list
    ) -> None:
        if self._chat_seg_workers.get(bubble_id) is worker:
            self._chat_seg_workers.pop(bubble_id, None)
            if self._chat_window is not None:
                self._chat_window.apply_bubble_phrase_spans(bubble_id, spans)

    def _start_chat_bubble_translation(self, bubble_id: int, english_text: str) -> None:
        if self._chat_window is None:
            return
        prev = self._chat_bubble_trans_workers.pop(bubble_id, None)
        if prev is not None:
            prev.cancel()

        worker = TranslationWorker(
            english_text,
            self.config_manager.config,
            stream=True,
            force_direction="en_to_zh",
            parent=self,
        )
        self._chat_bubble_trans_workers[bubble_id] = worker
        worker.token_received.connect(
            lambda tok, w=worker, bid=bubble_id: self._on_chat_bubble_trans_token(w, bid, tok)
        )
        worker.finished_translation.connect(
            lambda full, _mode, w=worker, bid=bubble_id: self._on_chat_bubble_trans_finished(w, bid, full)
        )
        worker.error_occurred.connect(
            lambda err, w=worker, bid=bubble_id: self._on_chat_bubble_trans_error(w, bid, err)
        )
        self._track_thread(worker)
        worker.start()

    def _on_chat_bubble_trans_token(
        self, worker: TranslationWorker, bubble_id: int, token: str
    ) -> None:
        if self._chat_bubble_trans_workers.get(bubble_id) is worker and self._chat_window is not None:
            self._chat_window.append_bubble_translation_token(bubble_id, token)

    def _on_chat_bubble_trans_finished(
        self, worker: TranslationWorker, bubble_id: int, full_text: str
    ) -> None:
        if self._chat_bubble_trans_workers.get(bubble_id) is worker:
            self._chat_bubble_trans_workers.pop(bubble_id, None)
            if self._chat_window is not None:
                self._chat_window.finish_bubble_translation(bubble_id, full_text)

    def _on_chat_bubble_trans_error(
        self, worker: TranslationWorker, bubble_id: int, message: str
    ) -> None:
        if self._chat_bubble_trans_workers.get(bubble_id) is worker:
            self._chat_bubble_trans_workers.pop(bubble_id, None)
            if self._chat_window is not None:
                self._chat_window.show_bubble_translation_error(bubble_id, message)

    def _start_chat_draft_translation(self, draft_text: str) -> None:
        if self._chat_window is None:
            return
        if self._chat_draft_worker is not None:
            self._chat_draft_worker.cancel()
            self._chat_draft_worker = None

        worker = TranslationWorker(
            draft_text,
            self.config_manager.config,
            stream=False,
            force_direction="zh_to_en",
            parent=self,
        )
        self._chat_draft_worker = worker
        worker.finished_translation.connect(
            lambda full, _mode, w=worker: self._on_chat_draft_finished(w, full)
        )
        worker.error_occurred.connect(
            lambda err, w=worker: self._on_chat_draft_error(w, err)
        )
        self._track_thread(worker)
        worker.start()

    def _on_chat_draft_finished(self, worker: TranslationWorker, full_text: str) -> None:
        if worker is self._chat_draft_worker:
            self._chat_draft_worker = None
            if self._chat_window is not None:
                self._chat_window.finish_draft_translation(full_text)

    def _on_chat_draft_error(self, worker: TranslationWorker, message: str) -> None:
        if worker is self._chat_draft_worker:
            self._chat_draft_worker = None
            if self._chat_window is not None:
                self._chat_window.show_draft_translation_error(message)

    def _start_chat_analysis(self, selected: str, full_english: str, zh_context: str) -> None:
        if self._chat_window is None:
            return
        self._cancel_chat_analysis_worker()
        self._chat_window.start_analysis_loading(selected)

        worker = AnalysisWorker(
            selected_text=selected,
            full_translation=full_english,
            source_text=zh_context,
            config=self.config_manager.config,
            effective_mode=self._chat_window.effective_mode,
            parent=self,
        )
        self._chat_analysis_worker = worker
        worker.syntax_ready.connect(
            lambda eng, segs, w=worker: self._on_chat_syntax_ready(w, eng, segs)
        )
        worker.enrichment_ready.connect(
            lambda complex_sents, idioms, notes, w=worker: self._on_chat_enrichment_ready(
                w, complex_sents, idioms, notes
            )
        )
        worker.enrichment_failed.connect(
            lambda err, w=worker: self._on_chat_enrichment_failed(w, err)
        )
        worker.structured_analysis_ready.connect(
            lambda eng, segs, idioms, notes, w=worker: self._on_chat_analysis_ready(
                w, eng, segs, idioms, notes
            )
        )
        worker.error_occurred.connect(
            lambda err, w=worker: self._on_chat_analysis_error(w, err)
        )
        self._track_thread(worker)
        worker.start()

    def _on_chat_syntax_ready(self, worker: AnalysisWorker, english_text: str, segments: list) -> None:
        if worker is self._chat_analysis_worker and self._chat_window is not None:
            self._chat_window.show_analysis_syntax(english_text, segments)

    def _on_chat_enrichment_ready(
        self, worker: AnalysisWorker, complex_sentences: list, idioms: list, notes: list
    ) -> None:
        if worker is self._chat_analysis_worker and self._chat_window is not None:
            self._chat_window.show_analysis_enrichment(complex_sentences, idioms, notes)
            self._chat_analysis_worker = None

    def _on_chat_enrichment_failed(self, worker: AnalysisWorker, error_msg: str) -> None:
        if worker is self._chat_analysis_worker and self._chat_window is not None:
            self._chat_window.show_analysis_enrichment([], [], [], error_note=error_msg)
            self._chat_analysis_worker = None

    def _on_chat_analysis_ready(
        self, worker: AnalysisWorker, english_text: str, segments: list, idioms: list, notes: list
    ) -> None:
        if worker is self._chat_analysis_worker and self._chat_window is not None:
            self._chat_window.show_analysis_result(english_text, segments, idioms, notes)
            self._chat_analysis_worker = None

    def _on_chat_analysis_error(self, worker: AnalysisWorker, message: str) -> None:
        if worker is self._chat_analysis_worker and self._chat_window is not None:
            self._chat_window.show_analysis_error(message)
            self._chat_analysis_worker = None

    def _cancel_chat_worker(self) -> None:
        if self._chat_worker is not None:
            self._chat_worker.cancel()
            self._chat_worker = None

    def _cancel_chat_analysis_worker(self) -> None:
        if self._chat_analysis_worker is not None:
            self._chat_analysis_worker.cancel()
            self._chat_analysis_worker = None

    def _shutdown_chat_window(self) -> None:
        self._cancel_chat_worker()
        self._cancel_chat_analysis_worker()
        if self._chat_draft_worker is not None:
            self._chat_draft_worker.cancel()
            self._chat_draft_worker = None
        for w in list(self._chat_bubble_trans_workers.values()):
            w.cancel()
        self._chat_bubble_trans_workers.clear()
        for w in list(self._chat_seg_workers.values()):
            w.cancel()
        self._chat_seg_workers.clear()
        if self._chat_window is not None:
            win = self._chat_window
            self._chat_window = None
            try:
                win.prepare_for_app_exit()
            except RuntimeError:
                pass

    # ------------------------------------------------------------------
    # Path 5: Shared Offline ASR (Continuous Live Transcription + Push-to-Talk Mic Input)
    # ------------------------------------------------------------------
    def open_transcription_window(self) -> None:
        if self._transcription_window is None:
            win = TranscriptionWindow()
            win.start_requested.connect(self._start_live_transcription)
            win.stop_requested.connect(self._stop_live_transcription)
            win.chunk_finalized.connect(self._start_transcribe_chunk_segmentation)
            win.word_lookup_requested.connect(
                lambda snippet, kind, sent_ctx, anchor: self._start_offline_lookup(
                    snippet, kind, sent_ctx, "", anchor
                )
            )
            self._transcription_window = win

        self._transcription_window.show_and_focus()

    def _start_live_transcription(self, source_kind: str) -> None:
        # Avoid two microphone streams fighting over PortAudio simultaneously
        if source_kind == "mic":
            self.tts_player.stop()
            if self.mic_recorder.is_recording:
                self.mic_recorder.cancel()
        self.live_asr.start(self.config_manager.config, source_kind=source_kind)

    def _stop_live_transcription(self) -> None:
        self.live_asr.stop()

    def _on_live_asr_caption(self, text: str, is_final: bool, meta: dict) -> None:
        if self._transcription_window is not None:
            self._transcription_window.handle_caption(text, is_final, meta)

    def _on_live_asr_status(self, message: str) -> None:
        if self._transcription_window is not None:
            self._transcription_window.update_status(message)

    def _on_live_asr_level(self, rms: float, vad_prob: float) -> None:
        if self._transcription_window is not None:
            self._transcription_window.update_level(rms, vad_prob)

    def _on_live_asr_running(self, running: bool) -> None:
        if self._transcription_window is not None:
            self._transcription_window.set_running_state(running)

    def _on_live_asr_error(self, message: str) -> None:
        if self._transcription_window is not None:
            self._transcription_window.update_status(f"转写异常：{message.splitlines()[0]}")

    def _start_transcribe_chunk_segmentation(
        self, chunk_text: str, insert_offset: int, expected_min_len: int
    ) -> None:
        if not chunk_text.strip() or not is_primarily_english(chunk_text):
            return
        # Pure-offline millisecond spaCy underlining: keep only phrases & less-common vocabulary
        seg_worker = PhraseSegmentationWorker(
            translated_text=chunk_text,
            effective_mode="argos",
            config=self.config_manager.config,
            rare_words_only=True,
            parent=self,
        )
        self._transcribe_seg_workers.add(seg_worker)
        seg_worker.spans_ready.connect(
            lambda spans, w=seg_worker, off=insert_offset, mlen=expected_min_len: self._on_transcribe_spans_ready(
                w, spans, off, mlen
            )
        )
        self._track_thread(seg_worker)
        seg_worker.start()

    def _on_transcribe_spans_ready(
        self,
        worker: PhraseSegmentationWorker,
        spans: list,
        insert_offset: int,
        expected_min_len: int,
    ) -> None:
        self._transcribe_seg_workers.discard(worker)
        if self._transcription_window is not None and spans:
            self._transcription_window.append_chunk_spans(spans, insert_offset, expected_min_len)

    # ---- Path B: Push-to-Talk Microphone Voice Input (Chat & Main Panel) ----
    def _toggle_mic_recording(self, owner_id: str) -> None:
        # Stop active TTS playback immediately to avoid speaker echo bleeding into the mic
        self.tts_player.stop()
        # Pause live mic stream in TranscriptionWindow if active
        if self.live_asr.is_running and self.live_asr.source_kind == "mic":
            self.live_asr.stop()
        self.mic_recorder.toggle_recording(owner_id, self.config_manager.config)

    def _on_mic_state_changed(self, owner_id: str, state: str) -> None:
        if owner_id == "panel":
            self.main_panel.set_mic_state(state)
        elif owner_id == "chat" and self._chat_window is not None:
            self._chat_window.set_mic_state(state)

    def _on_mic_status_changed(self, owner_id: str, message: str) -> None:
        if owner_id == "panel":
            self.main_panel.show_tts_status(message)
        elif owner_id == "chat" and self._chat_window is not None:
            self._chat_window.show_status_message(message)

    def _on_mic_transcription_ready(self, owner_id: str, english_text: str) -> None:
        if owner_id == "panel":
            self.main_panel.insert_transcribed_text(english_text)
        elif owner_id == "chat" and self._chat_window is not None:
            self._chat_window.insert_transcribed_text(english_text)

    def _on_mic_error(self, owner_id: str, message: str) -> None:
        first_line = message.splitlines()[0] if message else "语音录入失败"
        if owner_id == "panel":
            self.main_panel.show_tts_status(first_line)
        elif owner_id == "chat" and self._chat_window is not None:
            self._chat_window.show_status_message(first_line)

    def _shutdown_transcription_window(self) -> None:
        self.live_asr.stop()
        self.mic_recorder.shutdown()
        for w in list(self._transcribe_seg_workers):
            w.cancel()
        self._transcribe_seg_workers.clear()
        if self._transcription_window is not None:
            win = self._transcription_window
            self._transcription_window = None
            try:
                win.prepare_for_app_exit()
            except RuntimeError:
                pass

    # ------------------------------------------------------------------
    # Thread lifecycle & shutdown
    # ------------------------------------------------------------------
    def _track_thread(self, thread: QThread) -> None:
        self._retired_threads.add(thread)
        thread.finished.connect(lambda t=thread: self._release_thread(t))

    def _release_thread(self, thread: QThread) -> None:
        self._retired_threads.discard(thread)
        thread.deleteLater()

    def quit_app(self) -> None:
        self.tts_player.shutdown()
        self.mouse_monitor.stop()
        self.hotkey_manager.unregister()
        self.float_button.dismiss()
        self._close_lookup_popup()
        self._close_result_card()
        self._shutdown_chat_window()
        self._shutdown_transcription_window()

        self._cancel_panel_ocr_worker()
        if self._snip_overlay is not None:
            try:
                self._snip_overlay.close()
            except RuntimeError:
                pass
            self._snip_overlay = None
        if self._panel_worker is not None:
            self._panel_worker.cancel()
            self._panel_worker = None
        self._cancel_panel_analysis_worker()
        self._cancel_panel_seg_worker()

        for thread in list(self._retired_threads):
            if thread.isRunning():
                if hasattr(thread, "cancel"):
                    thread.cancel()
                thread.quit()
                thread.wait(800)

        self.tray_icon.hide()
        self._app.quit()
