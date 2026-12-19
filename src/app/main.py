import sys
from PySide6.QtWidgets import QApplication

from app.shared.config import theme
from app.entrypoints.main_window import MainWindow


def main() -> None:
    app = QApplication(sys.argv)
    app.setStyleSheet(theme.STYLESHEET)
    theme.apply_application_font(app)

    window = MainWindow()
    window.show()
    window.start()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
