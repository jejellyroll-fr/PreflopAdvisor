#!/usr/bin/env python3
"""Paint a preflop situation. Unknown amounts stay blank, even with a skin."""

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from . import theme
from .card_art import Deck, card_text, paint_card
from .table_layout import TableLayout
from .table_skin import TableSkin
from .table_state import Seat, TableState

# Public geometry constants retained for consumers and tests.
BUTTON_RADIUS = theme.TABLE_BUTTON_RADIUS
MAX_ASPECT = theme.TABLE_MAX_ASPECT
CHIP_MODES = ("off", "pot", "commitments")


def amount_text(value: float) -> str:
    """Preserve the stored number, rather than :g's six significant digits."""
    return str(value).removesuffix(".0")


def draw_text(painter: QPainter, rect: QRectF, text: str, size: int, colour: str, *, bold: bool = True) -> None:
    """Keep the original amount/label, fitting its font to the reserved rectangle."""
    font = QFont(theme.FONT_FAMILY, size, QFont.Weight.Bold if bold else QFont.Weight.Normal)
    while font.pointSize() > 5 and QFontMetricsF(font).horizontalAdvance(text) > rect.width():
        font.setPointSize(font.pointSize() - 1)
    painter.setFont(font)
    painter.setPen(QColor(colour))
    painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)


def draw_chip_symbol(painter: QPainter, rect: QRectF) -> None:
    """A denomination-free symbol; the adjacent text is the exact amount."""
    painter.save()
    try:
        painter.setBrush(QColor("#c79553"))
        painter.setPen(QPen(QColor("#503717"), 1))
        for offset in (6, 3, 0):
            painter.drawEllipse(QRectF(rect.x() + 1, rect.y() + offset + 2, rect.width() - 2, 9))
        painter.setPen(QPen(QColor("#fff2d6"), 1))
        painter.drawEllipse(QRectF(rect.x() + 5, rect.y() + 4, rect.width() - 10, 4))
    finally:
        painter.restore()


class TrainerTable(QWidget):
    """Reusable Trainer and Explorer table with independent deck and skin choices."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state: TableState | None = None
        self.hand = ""
        self.deck: Deck | None = None
        self.skin: TableSkin | None = None
        self.chip_mode = "pot"
        self.setToolTip(
            "Seat commitments include antes; the total pot already includes those commitments. "
            "Chip symbols are not denominations; numeric labels are authoritative."
        )
        self.setMinimumSize(theme.TABLE_MIN_WIDTH, theme.TABLE_MIN_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def show_state(self, state: TableState | None, hand: str = "") -> None:
        self.state = state
        self.hand = hand
        self.setAccessibleName("Hero hand: " + " ".join(card_text(hand[i : i + 2]) for i in range(0, len(hand), 2)))
        self.update()

    def set_deck(self, deck: Deck | None) -> None:
        self.deck = deck
        self.update()

    def set_skin(self, skin: TableSkin | None) -> None:
        self.skin = skin
        self.update()

    def set_chip_mode(self, mode: str) -> None:
        self.chip_mode = mode if mode in CHIP_MODES else "pot"
        self.update()

    def geometry_model(self) -> TableLayout:
        return TableLayout(self.width(), self.height(), self.skin.shape if self.skin else "ellipse")

    def felt(self) -> QRectF:
        return self.geometry_model().felt

    def seat_centre(self, index: int, count: int, hero_index: int) -> QPointF:
        return self.geometry_model().seat_centre(index, count, hero_index)

    def centres(self, layout: TableLayout) -> tuple[QPointF, ...]:
        if not self.state:
            return ()
        seats = self.state.seats
        hero = next((i for i, seat in enumerate(seats) if seat.hero), 0)
        return tuple(layout.seat_centre(i, len(seats), hero) for i in range(len(seats)))

    def button_point(self, centre: QPointF) -> QPointF:
        layout = self.geometry_model()
        occupied = tuple(layout.plate(p) for p in self.centres(layout)) + (layout.pot,)
        return layout.dealer(centre, occupied) or layout.felt.center()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            layout = self.geometry_model()
            self.paint_felt(painter, layout)
            if not self.state:
                return
            centres = self.centres(layout)
            occupied = tuple(layout.plate(p) for p in centres) + (layout.pot,)
            occupied = self.paint_dealers(painter, layout, centres, occupied)
            self.paint_seats(painter, layout, centres, occupied)
            self.paint_pot(painter, self.state, layout.pot)
        finally:
            painter.end()

    def paint_dealers(
        self, painter: QPainter, layout: TableLayout, centres: tuple[QPointF, ...], occupied: tuple[QRectF, ...]
    ) -> tuple[QRectF, ...]:
        if self.state is None:
            return occupied
        for seat, centre in zip(self.state.seats, centres):
            if seat.button:
                point = layout.dealer(centre, occupied)
                if point is not None:
                    self.paint_button(painter, point)
                    occupied += (
                        QRectF(
                            point.x() - BUTTON_RADIUS, point.y() - BUTTON_RADIUS, 2 * BUTTON_RADIUS, 2 * BUTTON_RADIUS
                        ),
                    )
        return occupied

    def paint_seats(
        self, painter: QPainter, layout: TableLayout, centres: tuple[QPointF, ...], occupied: tuple[QRectF, ...]
    ) -> None:
        if self.state is None:
            return
        for seat, centre in zip(self.state.seats, centres):
            self.paint_seat(painter, seat, layout.plate(centre))
            occupied = self.paint_commitment_marker(painter, layout, seat, centre, centres, occupied)
            self.paint_hero_cards(painter, layout, seat, centre)

    def paint_commitment_marker(
        self,
        painter: QPainter,
        layout: TableLayout,
        seat: Seat,
        centre: QPointF,
        centres: tuple[QPointF, ...],
        occupied: tuple[QRectF, ...],
    ) -> tuple[QRectF, ...]:
        if self.chip_mode != "commitments" or seat.committed is None or seat.committed <= 0:
            return occupied
        marker = layout.commitment_marker(centre, centres, occupied)
        if marker is not None:
            draw_chip_symbol(painter, marker)
            return occupied + (marker,)
        return occupied

    def paint_hero_cards(self, painter: QPainter, layout: TableLayout, seat: Seat, centre: QPointF) -> None:
        if not seat.hero or not self.hand:
            return
        cards = [self.hand[i : i + 2] for i in range(0, len(self.hand), 2)]
        for card, rect in zip(cards, layout.cards(centre, len(cards))):
            paint_card(painter, rect, card, self.deck)

    def paint_felt(self, painter: QPainter, layout: TableLayout) -> None:
        skin = self.skin
        if skin:
            skin.paint(painter, "background", QRectF(self.rect()))
        if not skin or not skin.paint(painter, "table_felt", layout.felt):
            painter.fillPath(layout.contour, QColor(theme.TABLE_FELT))
        if not skin or not skin.paint(painter, "table_frame", layout.felt):
            painter.strokePath(layout.contour, QPen(QColor(theme.TABLE_FELT_EDGE), 6))

    def paint_seat(self, painter: QPainter, seat: Seat, plate: QRectF) -> None:
        # The active frame means the hero (the current decision), not the last
        # actor. A dark inner plate protects live text against arbitrary art.
        inner = self.seat_inner(painter, seat, plate)
        name = seat.name if seat.stack is None else f"{seat.name}  {amount_text(seat.stack)}"
        upper = QRectF(inner.left() + 2, inner.top() + 1, inner.width() - 4, inner.height() / 2)
        draw_text(painter, upper, name, 10, theme.TEXT_SECONDARY if seat.folded else theme.TEXT_PRIMARY)
        self.paint_seat_action(painter, seat, inner, upper)

    def seat_inner(self, painter: QPainter, seat: Seat, plate: QRectF) -> QRectF:
        skin = self.skin
        drawn = False
        if skin:
            drawn = seat.hero and skin.paint(painter, "player_active_frame", plate)
            if not drawn:
                drawn = skin.paint(painter, "player_frame", plate)
        inner = plate.adjusted(4, 4, -4, -4) if drawn else plate
        painter.setBrush(QColor(theme.SURFACE_RAISED if seat.hero else theme.SURFACE))
        painter.setPen(QPen(QColor(theme.ACCENT if seat.hero else theme.BORDER), 2 if seat.hero else 1))
        painter.drawRoundedRect(inner, 6, 6)
        return inner

    def paint_seat_action(self, painter: QPainter, seat: Seat, inner: QRectF, upper: QRectF) -> None:
        if seat.action:
            from .outputframe import short_action_label

            label = short_action_label(seat.action)
            if seat.committed:
                label += f"  {amount_text(seat.committed)}"
            # A colour cue, never the sole action indicator.
            painter.fillRect(
                QRectF(inner.left() + 3, upper.bottom() + 3, 3, 9), QColor(theme.action_color(seat.action))
            )
            lower = QRectF(inner.left() + 8, upper.bottom(), inner.width() - 10, inner.height() / 2 - 1)
            draw_text(painter, lower, label, 9, theme.TEXT_SECONDARY if seat.folded else theme.TEXT_PRIMARY)
        elif seat.committed:
            lower = QRectF(inner.left() + 2, upper.bottom(), inner.width() - 4, inner.height() / 2 - 1)
            draw_text(painter, lower, f"{amount_text(seat.committed)} BB", 9, theme.TEXT_SECONDARY)

    def paint_button(self, painter: QPainter, point: QPointF) -> None:
        painter.setBrush(QColor(theme.TEXT_PRIMARY))
        painter.setPen(QPen(QColor(theme.TABLE_FELT_EDGE), 1))
        painter.drawEllipse(point, BUTTON_RADIUS, BUTTON_RADIUS)
        box = QRectF(point.x() - BUTTON_RADIUS, point.y() - BUTTON_RADIUS, 2 * BUTTON_RADIUS, 2 * BUTTON_RADIUS)
        draw_text(painter, box, "D", 10, theme.TABLE_FELT_EDGE)

    def paint_pot(self, painter: QPainter, state: TableState, rect: QRectF) -> None:
        if state.pot is None:
            return
        painter.setBrush(QColor(theme.SURFACE))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRoundedRect(rect, 7, 7)
        text_rect = rect.adjusted(4, 0, -4, 0)
        if self.chip_mode == "pot" and state.pot > 0:
            draw_chip_symbol(painter, QRectF(rect.left() + 5, rect.center().y() - 9, 18, 18))
            text_rect.adjust(20, 0, 0, 0)
        draw_text(painter, text_rect, f"Total pot: {amount_text(state.pot)} BB", 12, theme.TEXT_PRIMARY)
