"""Card face rendering, independent of the simulation and FPDB installations."""

import logging
from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPaintEvent, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QLabel, QWidget

from . import theme

logger = logging.getLogger(__name__)

RANKS = "23456789TJQKA"
SUITS = "shdc"
CARDS = tuple(rank + suit for suit in SUITS for rank in RANKS)
CACHE_LIMIT = 128
MAX_PHYSICAL_SIDE = 512
BUILTIN_WHITE_DECK = "builtin:white"
BUILTIN_DECKS = {BUILTIN_WHITE_DECK: "White cards (Nicu Buculei, CC0)"}


def card_text(card: str) -> str:
    """A rank and suit glyph, never just a colour."""
    return card[0] + theme.SUIT_SYMBOLS[card[1]] if card in CARDS else ""


def face_filename(card: str) -> str:
    if card not in CARDS:
        raise ValueError(f"Unknown card: {card!r}")
    rank, suit = card[0], card[1]
    return f"{suit}_{'10' if rank == 'T' else rank.lower()}.svg"


def svg_renderer(path: Path) -> QSvgRenderer | None:
    try:
        # Refuse non-files before giving Qt an arbitrary path.
        if not path.is_file():
            return None
        renderer = QSvgRenderer(str(path))
        return renderer if renderer.isValid() and not renderer.viewBoxF().isEmpty() else None
    except OSError:
        return None


def rasterize(renderer: QSvgRenderer, width: int, height: int, dpr: float, *, fit: bool = True) -> QPixmap:
    """Render into physical pixels, then tag the result with its logical scale."""
    pixmap = QPixmap(width, height)
    pixmap.fill(Qt.GlobalColor.transparent)
    target = QRectF(0, 0, width, height)
    source = renderer.viewBoxF()
    if fit:
        scale = min(width / source.width(), height / source.height())
        w, h = source.width() * scale, source.height() * scale
        target = QRectF((width - w) / 2, (height - h) / 2, w, h)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        renderer.render(painter, target)
    finally:
        painter.end()
    pixmap.setDevicePixelRatio(dpr)
    return pixmap


class Deck:
    """A local FPDB-format folder. Validate once; rasterize requested faces lazily."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.invalid = tuple(face_filename(card) for card in CARDS if svg_renderer(path / face_filename(card)) is None)
        if self.invalid:
            logger.warning("Incomplete or invalid card deck %s: %s", path, ", ".join(self.invalid))
        self._cache: OrderedDict[tuple[str, int, int, int, int, float], QPixmap] = OrderedDict()

    @property
    def valid(self) -> bool:
        return not self.invalid

    def face(self, card: str, rect: QRectF, dpr: float) -> QPixmap | None:
        if not self.valid or card not in CARDS or rect.isEmpty() or dpr <= 0:
            return None
        width, height = round(rect.width() * dpr), round(rect.height() * dpr)
        if min(width, height) < 1 or max(width, height) > MAX_PHYSICAL_SIDE:
            return None
        path = self.path / face_filename(card)
        try:
            revision = path.stat()
        except OSError:
            return None
        key = (card, revision.st_mtime_ns, revision.st_size, width, height, dpr)
        return self._render_face(path, key, width, height, dpr)

    def _render_face(
        self, path: Path, key: tuple[str, int, int, int, int, float], width: int, height: int, dpr: float
    ) -> QPixmap | None:
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            return cached
        renderer = svg_renderer(path)
        if renderer is None:
            logger.warning("Unusable face %s; drawing the text card", path)
            return None
        pixmap = rasterize(renderer, width, height, dpr)
        self._cache[key] = pixmap
        if len(self._cache) > CACHE_LIMIT:
            self._cache.popitem(last=False)
        return pixmap


def load_deck(folder: str) -> Deck | None:
    if not folder:
        return None
    if folder == BUILTIN_WHITE_DECK:
        path = Path(__file__).resolve().parent / "card-decks" / "white"
    elif folder.startswith("builtin:"):
        logger.warning("Unknown bundled card deck %s", folder)
        return None
    else:
        path = Path(folder)
    deck = Deck(path)
    return deck if deck.valid else None


def paint_card(
    painter: QPainter,
    rect: QRectF,
    card: str,
    deck: Deck | None = None,
    *,
    boxed: bool = True,
    font: QFont | None = None,
) -> None:
    """Draw the *given* face, or the readable text fallback on failure."""
    if card not in CARDS or rect.isEmpty():
        return
    if deck is not None:
        device = painter.device()
        pixmap = deck.face(card, rect, device.devicePixelRatioF() if device else 1.0)
        if pixmap is not None:
            painter.drawPixmap(rect, pixmap, QRectF(pixmap.rect()))
            return
    painter.save()
    try:
        if boxed:
            painter.setBrush(QColor(theme.SURFACE_RAISED))
            painter.setPen(QPen(QColor(theme.BORDER), 1))
            painter.drawRoundedRect(rect, 4, 4)
        painter.setFont(font or QFont(theme.FONT_FAMILY, 11, QFont.Weight.Bold))
        painter.setPen(QColor(theme.SUIT_COLORS[card[1]]))
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), card_text(card))
    finally:
        painter.restore()


class CardLabel(QLabel):
    """Advisor header and preview: retain native accessible text and empty sizing."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.card = ""
        self.deck: Deck | None = None
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def set_card(self, card: str) -> None:
        self.card = card
        self.setText(card_text(card))
        self.setAccessibleName(card_text(card))
        self.updateGeometry()
        self.update()

    def set_deck(self, deck: Deck | None) -> None:
        self.deck = deck
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        if self.card and self.deck is not None:
            return QSize(30, 42)
        return super().sizeHint()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        try:
            paint_card(painter, QRectF(self.contentsRect()), self.card, self.deck, boxed=False, font=self.font())
        finally:
            painter.end()
