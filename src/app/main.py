import atexit
import signal
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from app.entrypoints.main_window import MainWindow, build_api_client
from app.runtime.local_api import create_local_api
from app.shared.config import theme
from app.shared.config.connection import load_connection_config
from app.shared.config.settings_io import load_settings


def main() -> None:
    app = QApplication(sys.argv)
    app.setStyleSheet(theme.STYLESHEET)
    theme.apply_application_font(app)

    try:
        config = load_connection_config(settings=load_settings())
    except ValueError as exc:
        QMessageBox.critical(None, "接続設定エラー", str(exc))
        sys.exit(2)
    local_api = create_local_api(config)
    if local_api is not None:
        # 異常な終了経路でも、自分が起動した子プロセスを残さない
        atexit.register(local_api.stop)

    window = MainWindow(api_client=build_api_client(config), local_api=local_api)
    app.aboutToQuit.connect(window.shutdown)

    # Ctrl+C / SIGTERM でもイベントループを抜けて終了処理を通す
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, lambda *_args: app.quit())
    heartbeat = QTimer()
    heartbeat.timeout.connect(lambda: None)
    heartbeat.start(500)

    window.show()
    window.start()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
