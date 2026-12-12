#!/usr/bin/env python3
"""Build a PLAT how-to whiteboard SVG from a small spec (PT-219).

Spec: dict with title, subtitle, legend [(label, fill)], boxes {id: (col, row, fill,
title, [lines])}, sections [(id, title, fill, [box ids])], edges [(from, to, sa, ea,
label or None, points or None)], footer [lines], W, H, GX, GY.
Usage: python3 whiteboard.py <spec.json> > out.svg (example: examples/whiteboard.json)
"""
# ruff: noqa: E501  (SVG element templates read best on one line)

import json
import sys
from pathlib import Path
from xml.sax.saxutils import escape

FONT = "Atlassian Sans, ui-sans-serif, -apple-system, BlinkMacSystemFont, Segoe UI, Ubuntu, Helvetica Neue, sans-serif"


def build(spec):
    W, H = spec.get("W", 240), spec.get("H", 130)
    GX, GY = spec.get("GX", 110), spec.get("GY", 110)
    X0, Y0 = 100, 330
    out = []
    geo = {}

    def pos(col, row):
        return X0 + col * (W + GX), Y0 + row * (H + GY)

    for bid, (col, row, *_rest) in spec["boxes"].items():
        x, y = pos(col, row)
        geo[bid] = (x, y, W, H)

    ncols = max(b[0] for b in spec["boxes"].values()) + 1
    nrows = max(b[1] for b in spec["boxes"].values()) + 1
    right = X0 + ncols * W + (ncols - 1) * GX
    bottom = Y0 + nrows * H + (nrows - 1) * GY

    # header
    out.append(
        f'<text id="title" data-type="text" x="{X0}" y="120" width="{right - X0}" font-size="40px" fill="#172b4d"><tspan x="{X0}" dy="0" font-weight="bold">{escape(spec["title"])}</tspan></text>'
    )
    out.append(
        f'<text id="subtitle" data-type="text" x="{X0}" y="175" width="{right - X0}" font-size="22px" fill="#172b4d"><tspan x="{X0}" dy="0">{escape(spec["subtitle"])}</tspan></text>'
    )
    lx = X0
    for i, (label, fill) in enumerate(spec["legend"]):
        lw = 240
        out.append(
            f'<rect id="legend-{i}" x="{lx}" y="200" width="{lw}" height="60" rx="8" fill="{fill}"/>'
        )
        out.append(
            f'<text id="legend-{i}-text" belongs-to="legend-{i}" x="{lx + lw / 2}" y="236" width="{lw - 20}" text-anchor="middle" font-size="16px" fill="#172b4d"><tspan x="{lx + lw / 2}" dy="0" font-weight="bold">{escape(label)}</tspan></text>'
        )
        lx += lw + 30

    # sections first, then boxes inside them
    owner = {}
    for sid, stitle, sfill, members in spec.get("sections", []):
        xs = [geo[m][0] for m in members]
        ys = [geo[m][1] for m in members]
        sx, sy = min(xs) - 30, min(ys) - 30
        sw = max(geo[m][0] + W for m in members) + 30 - sx
        sh = max(geo[m][1] + H for m in members) + 30 - sy
        out.append(
            f'<rect id="{sid}" x="{sx}" y="{sy}" width="{sw}" height="{sh}" fill="{sfill}" data-type="section" data-title="{escape(stitle)}"/>'
        )
        for m in members:
            owner[m] = sid

    for bid, (_col, _row, fill, title, lines) in spec["boxes"].items():
        x, y, w, h = geo[bid]
        parent = f' belongs-to="{owner[bid]}"' if bid in owner else ""
        out.append(
            f'<rect id="{bid}" x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="{fill}"{parent}/>'
        )
        cx = x + w / 2
        n = 1 + len(lines)
        ty = y + h / 2 - (n - 1) * 11 + 5
        spans = [
            f'<tspan x="{cx}" dy="0" font-weight="bold" font-size="16px">{escape(title)}</tspan>'
        ]
        spans += [
            f'<tspan x="{cx}" dy="22" font-size="14px"> {escape(line)}</tspan>' for line in lines
        ]
        out.append(
            f'<text id="{bid}-text" belongs-to="{bid}" x="{cx}" y="{ty}" width="{w - 24}" text-anchor="middle" fill="#172b4d">{"".join(spans)}</text>'
        )

    def anchor(bid, side):
        x, y, w, h = geo[bid]
        return {
            "left": (x, y + h / 2),
            "right": (x + w, y + h / 2),
            "top": (x + w / 2, y),
            "bottom": (x + w / 2, y + h),
        }[side]

    for i, (a, b, sa, ea, label, via) in enumerate(spec.get("edges", [])):
        eid = f"edge-{i}"
        common = f'id="{eid}" data-type="connector" begins-at="{a}" ends-at="{b}" start-anchor="{sa}" end-anchor="{ea}" stroke="#758195" stroke-width="2" marker-end="arrow"'
        p0, p1 = anchor(a, sa), anchor(b, ea)
        if via:
            pts = [p0] + [tuple(v) for v in via] + [p1]
            out.append(
                f'<polyline {common} fill="none" points="{" ".join(f"{px},{py}" for px, py in pts)}"/>'
            )
            mx, my = (pts[0][0] + pts[1][0]) / 2, (pts[0][1] + pts[1][1]) / 2
            seg = [
                abs(pts[k + 1][0] - pts[k][0]) + abs(pts[k + 1][1] - pts[k][1])
                for k in range(len(pts) - 1)
            ]
            prop = round(seg[0] / 2 / sum(seg), 3)
        else:
            out.append(f"<line {common}/>")
            mx, my = (p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2
            prop = 0.5
        if label:
            out.append(
                f'<text id="{eid}-label" data-type="pathLabel" belongs-to="{eid}" data-proportion="{prop}" x="{mx}" y="{my}" font-size="14px" fill="#172b4d"><tspan dy="0">{escape(label)}</tspan></text>'
            )

    if spec.get("footer"):
        fy = bottom + 80
        fh = 40 + 24 * len(spec["footer"])
        out.append(
            f'<rect id="footer" x="{X0}" y="{fy}" width="{right - X0}" height="{fh}" rx="8" fill="#fff7d6"/>'
        )
        cx = X0 + (right - X0) / 2
        bold = ' font-weight="bold"'
        spans = [
            f'<tspan x="{cx}" dy="{0 if k == 0 else 24}" font-size="16px"{bold if k == 0 else ""}>{" " if k else ""}{escape(line)}</tspan>'
            for k, line in enumerate(spec["footer"])
        ]
        out.append(
            f'<text id="footer-text" belongs-to="footer" x="{cx}" y="{fy + 32}" width="{right - X0 - 40}" text-anchor="middle" fill="#172b4d">{"".join(spans)}</text>'
        )
        bottom = fy + fh

    vw, vh = right + 100, bottom + 100
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{vw}" height="{vh}" viewBox="0 0 {vw} {vh}" font-family="{FONT}">\n'
        + "\n".join(out)
        + "\n</svg>\n"
    )


if __name__ == "__main__":
    spec = json.loads(Path(sys.argv[1]).read_text())
    svg = build(spec)
    import xml.dom.minidom

    xml.dom.minidom.parseString(svg)  # noqa: S318  well-formed check of our own output
    sys.stdout.write(svg)
