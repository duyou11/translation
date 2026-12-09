"""Entry point for the Cross-Application Global Selection & Input Translator."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

SINGLE_INSTANCE_KEY = "IdiomaticAmericanEnglishTranslator_SingleInstance_v1"
APP_ROOT = Path(__file__).resolve().parent


def _ensure_conda_dll_paths() -> None:
    """Ensure conda DLL directories are searchable when launched directly via pythonw.exe."""
    if sys.platform != "win32":
        return
    env_dir = Path(sys.executable).resolve().parent
    dll_dirs = [
        env_dir / "Library" / "bin",
        env_dir / "Library" / "usr" / "bin",
        env_dir / "Library" / "mingw-w64" / "bin",
        env_dir / "Scripts",
        env_dir / "DLLs",
    ]
    current_path = os.environ.get("PATH", "")
    prepend: list[str] = []
    for folder in dll_dirs:
        if folder.is_dir():
            folder_str = str(folder)
            if folder_str not in current_path:
                prepend.append(folder_str)
            add_dll_dir = getattr(os, "add_dll_directory", None)
            if callable(add_dll_dir):
                try:
                    add_dll_dir(folder_str)
                except OSError:
                    pass
    if prepend:
        os.environ["PATH"] = os.pathsep.join(prepend) + os.pathsep + current_path


_ensure_conda_dll_paths()

from PySide6.QtCore import Qt
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication


def _install_exception_logger() -> None:
    """Write unhandled exceptions to app_error.log when running without a console (pythonw)."""
    log_path = APP_ROOT / "app_error.log"

    def _handle_exception(exc_type, exc_value, exc_tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        details = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        try:
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(details + "\n" + ("-" * 60) + "\n")
        except OSError:
            pass
        sys.__excepthook__(exc_type, exc_value, exc_tb)

    sys.excepthook = _handle_exception


def _notify_running_instance() -> bool:
    """If an instance is already running, ask it to show its main panel and return True."""
    socket = QLocalSocket()
    socket.connectToServer(SINGLE_INSTANCE_KEY)
    if socket.waitForConnected(250):
        socket.write(b"SHOW")
        socket.flush()
        socket.waitForBytesWritten(250)
        socket.disconnectFromServer()
        return True
    return False


def _create_instance_server(on_show_requested) -> QLocalServer:
    QLocalServer.removeServer(SINGLE_INSTANCE_KEY)
    server = QLocalServer()

    def _on_new_connection() -> None:
        while server.hasPendingConnections():
            conn = server.nextPendingConnection()
            if conn is None:
                continue
            conn.waitForReadyRead(200)
            payload = bytes(conn.readAll()).strip()
            conn.disconnectFromServer()
            conn.deleteLater()
            if payload == b"SHOW":
                on_show_requested()

    server.newConnection.connect(_on_new_connection)
    server.listen(SINGLE_INSTANCE_KEY)
    return server


def _ensure_windows_shortcut(shortcut_path: Path | None = None) -> bool:
    """Auto-create '地道美语翻译.lnk' pointing to the current env's pythonw.exe on first run (Windows)."""
    if sys.platform != "win32":
        return False

    lnk_path = shortcut_path or (APP_ROOT / "地道美语翻译.lnk")
    if lnk_path.exists():
        return True

    exe_path = Path(sys.executable).resolve()
    pythonw = exe_path.parent / "pythonw.exe"
    target_exe = pythonw if pythonw.is_file() else exe_path
    main_script = (APP_ROOT / "main.py").resolve()
    icon_file = (APP_ROOT / "app_icon.ico").resolve()

    def _vbs_escape(value: str) -> str:
        return value.replace('"', '""')

    lines = [
        'Set sh = CreateObject("WScript.Shell")',
        f'Set lnk = sh.CreateShortcut("{_vbs_escape(str(lnk_path))}")',
        f'lnk.TargetPath = "{_vbs_escape(str(target_exe))}"',
        f'lnk.Arguments = """{_vbs_escape(str(main_script))}"""',
        f'lnk.WorkingDirectory = "{_vbs_escape(str(APP_ROOT))}"',
        'lnk.Description = "地道美语翻译 - 跨软件全局划词与离线美语学习工具"',
    ]
    if icon_file.is_file():
        lines.append(f'lnk.IconLocation = "{_vbs_escape(str(icon_file))}, 0"')
    lines.append("lnk.Save")

    vbs_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            suffix=".vbs",
            prefix="agy_mklnk_",
            delete=False,
        ) as tmp:
            vbs_path = Path(tmp.name)
            # UTF-16LE with BOM ensures WScript natively handles Chinese shortcut filenames & descriptions
            tmp.write(("\r\n".join(lines) + "\r\n").encode("utf-16"))

        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        subprocess.run(
            ["wscript.exe", "//B", "//NoLogo", str(vbs_path)],
            timeout=6,
            check=False,
            creationflags=creation_flags,
        )
        return lnk_path.is_file()
    except Exception:
        return False
    finally:
        if vbs_path is not None:
            try:
                vbs_path.unlink(missing_ok=True)
            except OSError:
                pass


def main() -> int:
    _ensure_conda_dll_paths()
    _install_exception_logger()
    _ensure_windows_shortcut()

    # Deferred imports so conda DLL paths are active before importing OpenAI / SSL
    from app.controller import AppController
    from app.ui.icons import create_app_icon
    from app.ui.styles import apply_light_app_theme

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    apply_light_app_theme(app)
    app.setApplicationName("IdiomaticTranslator")
    app.setApplicationDisplayName("地道美语翻译")
    app.setWindowIcon(create_app_icon(64))
    app.setQuitOnLastWindowClosed(False)

    if _notify_running_instance():
        return 0

    controller = AppController(app)
    instance_server = _create_instance_server(controller.main_panel.show_and_focus)

    def _cleanup() -> None:
        controller.mouse_monitor.stop()
        controller.hotkey_manager.unregister()
        instance_server.close()

    app.aboutToQuit.connect(_cleanup)

    controller.start(show_panel_on_start=True)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
