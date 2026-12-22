#!/usr/bin/env python3

import argparse
import logging
import sys
import traceback
from types import TracebackType

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from . import gui, theme
from .gui import MainWindow


def configure_logging(verbose: bool = False) -> None:
    """Set up logging for the whole application.

    The single place logging is configured: modules only ever call
    ``logging.getLogger(__name__)``. At INFO the app stays quiet; ``--verbose`` turns on
    the per-lookup tracing, which is far too chatty for normal use (it fires once per
    displayed cell).
    """
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s - %(levelname)s - %(name)s - %(message)s",
    )


def parse_args(argv: list[str] | None = None) -> tuple[argparse.Namespace, list[str]]:
    parser = argparse.ArgumentParser(prog="preflop_advisor", description="Preflop Advisor based on Monker")
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="log every range lookup (very chatty)",
    )
    parser.add_argument(
        "--review",
        metavar="FILE",
        help="open on Review Hands with this hand-review document loaded (as fpdb-3 writes it)",
    )
    parser.add_argument(
        "--smoke-test",
        metavar="REPORT",
        help="build the main window, quit at once, and write the outcome to REPORT (used by the release CI)",
    )
    return parser.parse_known_args(argv)


def smoke_test(app: QApplication, report: str) -> int:
    """Start the application as far as its event loop, then stop, and say how it went.

    Run against the packaged bundle, this is what proves the bundle works: every module
    and Qt plugin the window needs is reached, which a PyInstaller exit status of 0 does
    not show. The outcome goes to a file because a windowed bundle has no stderr on
    Windows, and an exception left to escape there opens a dialog that would hold the CI
    job until it times out. Exceptions raised inside Qt slots never reach this frame, so
    the excepthook collects them too.
    """
    errors: list[str] = []

    def record(kind: type[BaseException], value: BaseException, tb: TracebackType | None) -> None:
        errors.append("".join(traceback.format_exception(kind, value, tb)))

    previous = sys.excepthook
    sys.excepthook = record
    try:
        from .card_art import BUILTIN_WHITE_DECK, load_deck

        if load_deck(BUILTIN_WHITE_DECK) is None:
            raise RuntimeError("The bundled White card deck could not be loaded.")
        ui = MainWindow()
        ui.show()
        QTimer.singleShot(0, app.quit)
        status = int(app.exec())
    except Exception:  # noqa: BLE001 -- whatever it is, it goes in the report
        errors.append(traceback.format_exc())
        status = 1
    finally:
        sys.excepthook = previous

    if errors and status == 0:
        status = 1
    with open(report, "w", encoding="utf-8") as handle:
        handle.write("".join(errors) if errors else "ok\n")
    return status


def main() -> None:
    args, qt_args = parse_args(sys.argv[1:])
    configure_logging(args.verbose)

    app = QApplication([sys.argv[0], *qt_args])
    # Named before the window is built: QSettings has nowhere to read the remembered
    # window layout from until the application identifies itself.
    app.setOrganizationName(gui.SETTINGS_ORGANIZATION)
    app.setApplicationName(gui.SETTINGS_APPLICATION)
    app.setStyleSheet(theme.APPLICATION_QSS)
    if args.smoke_test:
        sys.exit(smoke_test(app, args.smoke_test))
    ui = MainWindow()
    ui.show()
    if args.review:
        ui.open_review(args.review)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
