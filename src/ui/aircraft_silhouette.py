"""Original top-view aircraft silhouettes, one per broad class of airframe."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap, QPolygonF

_QUADS = ("A34", "A38", "B74", "BLCF", "A124", "IL76", "IL96", "C17", "A400", "C130", "C30J")
_HELICOPTERS = (
    "EC",
    "H1",
    "H2",
    "R22",
    "R44",
    "R66",
    "S76",
    "S92",
    "A139",
    "A169",
    "A189",
    "B06",
    "B407",
    "B429",
    "AS3",
    "AS5",
)
_BUSINESS = (
    "GL",
    "GA",
    "G2",
    "CL3",
    "CL6",
    "C25",
    "C5",
    "C68",
    "C70",
    "C75",
    "FA",
    "F2TH",
    "F900",
    "E55P",
    "E545",
    "E550",
    "LJ",
    "H25",
    "PC24",
)
_TURBOPROPS = ("AT4", "AT7", "DH8", "B350", "BE20", "C208", "PC12", "SF34", "E120", "JS")


def classify(type_code: str) -> str:
    """Return "quad", "helicopter", "business", "turboprop", "twin" or "unknown"."""
    code = type_code.upper()
    if not code:
        return "unknown"
    for name, prefixes in (
        ("quad", _QUADS),
        ("helicopter", _HELICOPTERS),
        ("business", _BUSINESS),
        ("turboprop", _TURBOPROPS),
    ):
        if code.startswith(prefixes):
            return name
    return "twin"


def _mirrored(points: list[tuple[float, float]]) -> QPolygonF:
    """Polygon symmetric about x = 0 from its right half, nose to tail."""
    right = [QPointF(x, y) for x, y in points]
    left = [QPointF(-x, y) for x, y in reversed(points)]
    return QPolygonF(right + left)


def silhouette(kind: str, size: int = 220, color: str = "#8fb8e8") -> QPixmap:
    """Draw the silhouette of *kind*, nose up."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.translate(size / 2, size / 2)
    p.scale(size / 200.0, size / 200.0)  # drawing units: -100..100
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))

    if kind == "helicopter":
        p.drawEllipse(QRectF(-17, -55, 34, 70))
        p.drawRect(QRectF(-4, 10, 8, 70))
        p.drawRect(QRectF(-20, 70, 40, 7))
        for angle in (45, -45):
            p.save()
            p.translate(0, -25)
            p.rotate(angle)
            p.drawRect(QRectF(-75, -3, 150, 6))
            p.restore()
    elif kind == "unknown":
        p.setPen(QColor(color))
        font = p.font()
        font.setPointSizeF(70)
        p.setFont(font)
        p.drawText(QRectF(-100, -100, 200, 200), Qt.AlignmentFlag.AlignCenter, "?")
    else:
        straight = kind == "turboprop"
        # Fuselage.
        p.drawPolygon(_mirrored([(0, -92), (7, -80), (8, -60), (8, 55), (3, 88)]))
        # Wings: straight for turboprops, swept otherwise.
        if straight:
            p.drawPolygon(_mirrored([(8, -18), (90, -10), (90, 3), (8, 8)]))
        else:
            p.drawPolygon(_mirrored([(8, -20), (90, 25), (90, 35), (8, 12)]))
        # Tailplane.
        p.drawPolygon(_mirrored([(5, 58), (34, 80), (34, 87), (5, 76)]))
        engines: dict[str, list[tuple[float, float]]] = {
            "twin": [(31, -14)],
            "quad": [(28, -15), (55, 2)],
            "turboprop": [(32, -30)],
            "business": [(15, 30)],
        }
        for x, y in engines.get(kind, []):
            for side in (-1, 1):
                p.drawRoundedRect(QRectF(side * x - 6, y, 12, 24), 5, 5)
                if straight:
                    p.drawRect(QRectF(side * x - 17, y - 3, 34, 3))
    p.end()
    return pixmap
