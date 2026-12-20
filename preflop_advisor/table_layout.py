"""Visual geometry only: no hand state, betting arithmetic or solver data."""

import math
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF
from PySide6.QtGui import QPainterPath

from . import theme

SHAPES = ("ellipse", "stadium")


@dataclass(frozen=True)
class TableLayout:
    width: int
    height: int
    shape: str = "ellipse"

    @property
    def card_height(self) -> float:
        return min(58, max(theme.TABLE_CARD_HEIGHT, self.height / 9))

    @property
    def felt(self) -> QRectF:
        margin = theme.TABLE_SEAT_WIDTH / 2 + 8
        top = theme.TABLE_SEAT_HEIGHT / 2 + 8
        bottom = top + self.card_height + 8
        height = max(1, self.height - top - bottom)
        width = min(max(1, self.width - margin * 2), height * theme.TABLE_MAX_ASPECT)
        return QRectF((self.width - width) / 2, top, width, height)

    @property
    def contour(self) -> QPainterPath:
        path = QPainterPath()
        felt = self.felt
        if self.shape == "stadium":
            radius = min(felt.width(), felt.height()) / 2
            path.addRoundedRect(felt, radius, radius)
        else:
            path.addEllipse(felt)
        return path

    def seat_centre(self, index: int, count: int, hero: int) -> QPointF:
        angle = math.pi / 2 + (index - hero) * math.tau / max(1, count)
        felt = self.felt
        # The ellipse uses the familiar normalised ring. For a stadium, walk
        # the same ray until it meets the actual drawn boundary.
        direction = QPointF(math.cos(angle) * felt.width() / 2, math.sin(angle) * felt.height() / 2)
        if self.shape != "stadium":
            return felt.center() + direction
        path = self.contour
        lo, hi = 0.0, 2.0
        for _ in range(24):
            mid = (lo + hi) / 2
            if path.contains(felt.center() + direction * mid):
                lo = mid
            else:
                hi = mid
        return felt.center() + direction * lo

    def plate(self, centre: QPointF) -> QRectF:
        return QRectF(
            centre.x() - theme.TABLE_SEAT_WIDTH / 2,
            centre.y() - theme.TABLE_SEAT_HEIGHT / 2,
            theme.TABLE_SEAT_WIDTH,
            theme.TABLE_SEAT_HEIGHT,
        )

    @property
    def pot(self) -> QRectF:
        centre = self.felt.center()
        return QRectF(centre.x() - 69, centre.y() - 14, 138, 28)

    def cards(self, centre: QPointF, count: int) -> tuple[QRectF, ...]:
        top = self.plate(centre).bottom() + 5
        height = min(self.card_height, self.height - top - 4)
        width = height * theme.TABLE_CARD_WIDTH / theme.TABLE_CARD_HEIGHT
        left = centre.x() - (count * (width + 3) - 3) / 2
        return tuple(QRectF(left + index * (width + 3), top, width, height) for index in range(count))

    def commitment_marker(
        self, centre: QPointF, centres: tuple[QPointF, ...], occupied: tuple[QRectF, ...]
    ) -> QRectF | None:
        """A symbolic contribution marker, nearest to its own seat; optional if crowded."""
        path = self.contour
        for distance in range(34, 86, 4):
            for index in range(32):
                angle = math.tau * index / 32
                point = centre + QPointF(distance * math.cos(angle), distance * math.sin(angle))
                nearest = min(centres, key=lambda seat: (seat - point).manhattanLength())
                rect = QRectF(point.x() - 9, point.y() - 9, 18, 18)
                if (
                    nearest == centre
                    and path.contains(rect)
                    and not any(rect.intersects(o.adjusted(-2, -2, 2, 2)) for o in occupied)
                ):
                    return rect
        return None

    def dealer(self, centre: QPointF, occupied: tuple[QRectF, ...]) -> QPointF | None:
        """Nearest free marker position wholly inside the actual contour."""
        r = theme.TABLE_BUTTON_RADIUS
        path = self.contour
        # Sample concentric rings around the seat rather than nudging a marker
        # blindly into the pot or another seat.
        for distance in range(32, int(max(self.width, self.height)) + 1, 4):
            for index in range(32):
                angle = math.tau * index / 32
                point = centre + QPointF(distance * math.cos(angle), distance * math.sin(angle))
                rect = QRectF(point.x() - r, point.y() - r, 2 * r, 2 * r)
                if path.contains(rect) and not any(rect.intersects(o.adjusted(-2, -2, 2, 2)) for o in occupied):
                    return point
        return None
