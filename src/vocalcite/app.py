from __future__ import annotations

import sys
from typing import Optional

from PySide6.QtWidgets import QApplication

from vocalcite.ui.main_window import MainWindow


def main(argv: Optional[list[str]] = None) -> int:
    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName("Vocalcite")
    app.setOrganizationName("Vocalcite")
    app.setStyle("Fusion")

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
