"""Deterministic page layout on a 1280 x 720 canvas. The designer never sets positions.

    +--------+---------------------------------------------+
    |        | card | card | card | card | card            |   KPI row (only if the page has cards)
    | slicer +----------------------+----------------------+
    |  rail  |  chart 1             |  chart 2             |   charts: 1 = full, 2 = side by side,
    |        +----------------------+----------------------+   3 = wide first row, 4 = 2 x 2
    |        |  chart 3             |  chart 4             |
    +--------+----------------------+----------------------+
"""
from __future__ import annotations

from dataclasses import dataclass

from .spec import PageSpec, VisualSpec

W, H, GAP, RAIL, CARD_H = 1280, 720, 10, 190, 120


@dataclass(frozen=True)
class Box:
    x: float
    y: float
    w: float
    h: float


def layout(page: PageSpec) -> list[tuple[VisualSpec, Box]]:
    slicers = [v for v in page.visuals if v.kind == "slicer"]
    cards = [v for v in page.visuals if v.kind == "card"]
    charts = [v for v in page.visuals if v.kind not in ("slicer", "card")]
    out: list[tuple[VisualSpec, Box]] = []
    left = GAP
    if slicers:
        each = (H - GAP * (len(slicers) + 1)) / len(slicers)
        out += [(v, Box(GAP, GAP + i * (each + GAP), RAIL, each)) for i, v in enumerate(slicers)]
        left = GAP + RAIL + GAP
    width = W - GAP - left
    top = GAP
    if cards:
        cw = (width - GAP * (len(cards) - 1)) / len(cards)
        out += [(v, Box(left + i * (cw + GAP), top, cw, CARD_H)) for i, v in enumerate(cards)]
        top += CARD_H + GAP
    height = H - GAP - top
    half_w, half_h = (width - GAP) / 2, (height - GAP) / 2
    n = len(charts)
    if n == 1:
        boxes = [Box(left, top, width, height)]
    elif n == 2:
        boxes = [Box(left, top, half_w, height), Box(left + half_w + GAP, top, half_w, height)]
    elif n == 3:
        boxes = [Box(left, top, width, half_h), Box(left, top + half_h + GAP, half_w, half_h),
                 Box(left + half_w + GAP, top + half_h + GAP, half_w, half_h)]
    else:
        boxes = [Box(left + (i % 2) * (half_w + GAP), top + (i // 2) * (half_h + GAP), half_w, half_h)
                 for i in range(n)]
    out += list(zip(charts, boxes, strict=False))
    return out
