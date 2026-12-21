"""Reproducible, solver-free visual review of actual Qt TrainerTable widgets."""

import argparse
import hashlib
import json
import multiprocessing
import os
import platform
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import qVersion
from PySide6.QtGui import QFont, QFontInfo, QPixmap
from PySide6.QtWidgets import QApplication

from preflop_advisor import theme
from preflop_advisor.card_art import CARDS, Deck, face_filename, load_deck
from preflop_advisor.sizings import Sizing
from preflop_advisor.table_skin import LAYERS, TableSkin, load_skin
from preflop_advisor.table_state import TableState, table_state
from preflop_advisor.trainer_table import TrainerTable

SIZINGS = {"fold": Sizing("fold"), "all_in": Sizing("allin"), "raisepot": Sizing("pot", 1)}
HANDS = {2: "AsKh", 4: "AsKhQdJc", 5: "AsKhQdJcTs"}
POSITIONS = ["UTG", "UTG1", "MP", "LJ", "HJ", "CO", "BU", "SB", "BB"]


@dataclass(frozen=True)
class CaptureContext:
    output: Path
    table: TrainerTable
    app: QApplication


@dataclass(frozen=True)
class RenderRequest:
    name: str
    state: TableState | None
    hand: str
    size: tuple[int, int]
    appearance: str
    deck: Deck | None
    skin: TableSkin | None
    modes: tuple[str, ...]


def scenarios() -> list[tuple[str, TableState | None, str]]:
    result: list[tuple[str, TableState | None, str]] = []
    for count, cards in ((2, 2), (6, 4), (7, 5), (8, 4), (9, 5)):
        seats = POSITIONS[-count:]
        line = [(seats[0], "RaisePot")] if count == 2 else [(seats[0], "Fold"), (seats[1], "All_In")]
        state = table_state(seats, line, seats[-1], SIZINGS, stack=123456.78 if count == 9 else 100, ante=0.125)
        result.append((f"{count}max-{cards}cards", state, HANDS[cards]))
    seats = POSITIONS[-6:]
    result.append(("unknown-pot", table_state(seats, [(seats[0], "Unknown")], "BB", SIZINGS), HANDS[4]))
    result.append(("empty", None, ""))
    return result


def digest_assets(folder: str, filenames: tuple[str, ...]) -> dict[str, str]:
    if not folder:
        return {}
    result = {}
    for filename in filenames:
        path = Path(folder) / filename
        if path.is_file():
            try:
                result[filename] = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                continue
    return result


def revision() -> str:
    configured = os.environ.get("GITHUB_SHA") or os.environ.get("PREFLOP_ADVISOR_REVISION")
    if configured:
        return configured
    git_dir = Path(__file__).resolve().parents[1] / ".git"
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref: "):
            return head
        ref = head.removeprefix("ref: ")
        loose_ref = git_dir / ref
        if loose_ref.is_file():
            return loose_ref.read_text(encoding="utf-8").strip()
        for line in (git_dir / "packed-refs").read_text(encoding="utf-8").splitlines():
            sha, _, name = line.partition(" ")
            if name == ref and not line.startswith("#"):
                return sha
    except OSError:
        pass
    return "unknown"


def capture_cases(quick: bool) -> list[tuple[str, TableState | None, str]]:
    return scenarios()[:1] if quick else scenarios()


def capture_appearances(deck: Deck | None, skin: TableSkin | None) -> list[tuple[str, Deck | None, TableSkin | None]]:
    appearances: list[tuple[str, Deck | None, TableSkin | None]] = [("builtin", None, None)]
    if deck or skin:
        appearances.append(("local-artwork", deck, skin))
    return appearances


def render_cases(
    output: Path,
    table: TrainerTable,
    app: QApplication,
    cases: list[tuple[str, TableState | None, str]],
    appearances: list[tuple[str, Deck | None, TableSkin | None]],
    quick: bool,
) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    sizes = [(460, 260)] if quick else [(460, 260), (900, 480)]
    modes = ("pot",) if quick else ("pot", "commitments", "off")
    context = CaptureContext(output, table, app)
    for name, state, hand in cases:
        for size in sizes:
            for appearance, faces, artwork in appearances:
                request = RenderRequest(name, state, hand, size, appearance, faces, artwork, modes)
                records.extend(render_modes(context, request))
    return records


def render_modes(context: CaptureContext, request: RenderRequest) -> list[dict[str, object]]:
    records = []
    for mode in request.modes:
        context.table.resize(*request.size)
        context.table.set_deck(request.deck)
        context.table.set_skin(request.skin)
        context.table.set_chip_mode(mode)
        context.table.show_state(request.state, request.hand)
        context.app.processEvents()
        image = context.table.grab()
        filename = f"{request.name}-{request.size[0]}x{request.size[1]}-{request.appearance}-{mode}.png"
        if not image.save(str(context.output / filename)):
            raise OSError(f"Could not save {filename}")
        records.append(render_record(request, mode, filename, image))
    return records


def render_record(request: RenderRequest, mode: str, filename: str, image: QPixmap) -> dict[str, object]:
    return {
        "image": filename,
        "scenario": request.name,
        "logical_size": list(request.size),
        "physical_size": [image.width(), image.height()],
        "actual_dpr": image.devicePixelRatioF(),
        "appearance": request.appearance,
        "chip_mode": mode,
        "felt_shape": request.skin.shape if request.skin else "ellipse",
    }


def capture_manifest(
    app: QApplication,
    table: TrainerTable,
    scale: float,
    deck_folder: str,
    skin_folder: str,
    records: list[dict[str, object]],
) -> dict[str, object]:
    return {
        "revision": revision(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "qt": qVersion(),
        "platform_plugin": app.platformName(),
        "font": QFontInfo(table.font()).family(),
        "requested_annotation_font": theme.FONT_FAMILY,
        "annotation_font_resolved": QFontInfo(QFont(theme.FONT_FAMILY, 10)).family(),
        "palette": {"felt": theme.TABLE_FELT, "surface": theme.SURFACE, "text": theme.TEXT_PRIMARY},
        "requested_dpr": scale,
        "deck_files": digest_assets(deck_folder, tuple(face_filename(c) for c in CARDS)),
        "skin_files": digest_assets(skin_folder, tuple(f"{name}.svg" for name in LAYERS) + ("skin.json",)),
        "captures": records,
    }


def capture(output: Path, scale: float, deck_folder: str = "", skin_folder: str = "", quick: bool = False) -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ["QT_SCALE_FACTOR"] = str(scale)
    app = QApplication([])
    deck = load_deck(deck_folder)
    skin = load_skin(skin_folder)
    if (deck_folder and deck is None) or (skin_folder and skin is None):
        raise ValueError("Requested artwork is unavailable or invalid")
    output.mkdir(parents=True, exist_ok=True)
    table = TrainerTable()
    records = render_cases(output, table, app, capture_cases(quick), capture_appearances(deck, skin), quick)
    manifest = capture_manifest(app, table, scale, deck_folder, skin_folder, records)
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return len(records)


def _capture_process(args: tuple[str, str, str, str, bool]) -> None:
    output, scale, deck, skin, quick = args
    capture(Path(output), float(scale), deck, skin, quick)


def capture_all(args: argparse.Namespace) -> None:
    context = multiprocessing.get_context("spawn")
    for scale in ("1", "1.5", "2"):
        output = args.out / f"dpr-{scale}"
        process_args = (str(output), scale, args.deck, args.skin, args.quick)
        process = context.Process(target=_capture_process, args=(process_args,))
        process.start()
        process.join()
        if process.exitcode != 0:
            raise RuntimeError(f"Capture process for DPR {scale} failed with exit code {process.exitcode}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--dpr", choices=("all", "1", "1.5", "2"), default="all")
    parser.add_argument("--deck", default="")
    parser.add_argument("--skin", default="")
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    if args.dpr == "all":
        capture_all(args)
        return
    count = capture(args.out / f"dpr-{args.dpr}", float(args.dpr), args.deck, args.skin, args.quick)
    print(f"{count} captures at requested DPR {args.dpr}")


if __name__ == "__main__":
    main()
