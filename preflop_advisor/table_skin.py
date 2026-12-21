"""Read the documented FPDB-layer format with an independent renderer."""

import json
import logging
from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QRectF
from PySide6.QtGui import QPainter, QPixmap

from .card_art import rasterize, svg_renderer
from .paths import package_file
from .table_layout import SHAPES

logger = logging.getLogger(__name__)
LAYERS = ("background", "table_felt", "table_frame", "player_frame", "player_active_frame")
CACHE_LIMIT = 12
MAX_SIDE = 4096
MAX_PIXELS = 8_000_000
BUILTIN_AURORA_SKIN = "builtin:aurora"


class TableSkin:
    """Optional SVG layers, each independently validated and cached."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.shape = "ellipse"
        self.layers: set[str] = set()
        self.invalid: list[str] = []
        self._cache: OrderedDict[tuple[str, int, int, int, int, float], QPixmap] = OrderedDict()
        metadata = path / "skin.json"
        if metadata.is_file():
            try:
                shape = json.loads(metadata.read_text(encoding="utf-8")).get("felt_shape", "ellipse")
                if shape not in SHAPES:
                    raise ValueError(f"Unknown felt shape: {shape!r}")
                self.shape = shape
            except (OSError, ValueError, AttributeError) as error:
                logger.warning("Invalid skin metadata %s: %s", metadata, error)
                self.invalid.append("skin.json")
        for layer in LAYERS:
            asset = path / f"{layer}.svg"
            if not asset.exists():
                continue
            if svg_renderer(asset) is None:
                self.invalid.append(asset.name)
                logger.warning("Unusable skin layer %s", asset)
            else:
                self.layers.add(layer)

    def paint(self, painter: QPainter, layer: str, rect: QRectF) -> bool:
        if layer not in self.layers or rect.isEmpty():
            return False
        path = self.path / f"{layer}.svg"
        try:
            revision = path.stat()
        except OSError:
            return False
        device = painter.device()
        dpr = device.devicePixelRatioF() if device else 1.0
        w, h = round(rect.width() * dpr), round(rect.height() * dpr)
        if min(w, h) < 1 or max(w, h) > MAX_SIDE or w * h > MAX_PIXELS:
            return False
        key = (layer, revision.st_mtime_ns, revision.st_size, w, h, dpr)
        image = self._cached_layer(path, key, layer, w, h, dpr)
        if image is None:
            return False
        painter.drawPixmap(rect, image, QRectF(image.rect()))
        return True

    def _cached_layer(
        self, path: Path, key: tuple[str, int, int, int, int, float], layer: str, width: int, height: int, dpr: float
    ) -> QPixmap | None:
        image = self._cache.get(key)
        if image is None:
            renderer = svg_renderer(path)
            if renderer is None:
                logger.warning("Skin layer %s became invalid; using built-in layer", path)
                return None
            image = rasterize(renderer, width, height, dpr, fit=False)
            self._cache[key] = image
            if len(self._cache) > CACHE_LIMIT:
                self._cache.popitem(last=False)
        else:
            self._cache.move_to_end(key)
        return image


def load_skin(folder: str) -> TableSkin | None:
    if not folder:
        return None
    path = Path(package_file("table-skins/aurora")) if folder == BUILTIN_AURORA_SKIN else Path(folder)
    skin = TableSkin(path)
    if not skin.layers:
        logger.warning("No usable table skin layers in %s", folder)
        return None
    return skin
