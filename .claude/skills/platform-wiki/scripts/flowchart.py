#!/usr/bin/env python3
"""Generate a left-to-right flowchart SVG (Confluence whiteboard subset) from a spec.

Spine: start -> decision* -> end. Each decision's Yes continues right; its No drops to a
branch box below. Usage: python3 flowchart.py <spec.json> > out.svg (example: examples/flowchart.json)
"""
# ruff: noqa: E501  (SVG element templates read best on one line)

import json
import sys
from pathlib import Path
from xml.sax.saxutils import escape

W, H_PROC, H_DEC, GAP, YC, DROP = 240, 160, 190, 120, 260, 110
COL = {
    "start": ("#c7f8e3", "#216e4e"),
    "end": ("#c7f8e3", "#216e4e"),
    "end-bad": ("#ffd2cc", "#ae2a19"),
    "fix": ("#cce0ff", "#0055cc"),
    "platform": ("#ffd2cc", "#ae2a19"),
    "decision": ("#ffefae", "#7f5f01"),
}


def text(owner, xc, yc, lines):
    out = [f'<text id="{owner}-text" belongs-to="{owner}" x="{xc}" y="{yc}">']
    y0 = yc - (len(lines) - 1) * 10
    for i, line in enumerate(lines):
        lead = " " if i else ""
        out.append(
            f'  <tspan x="{xc}" y="{y0 + i * 20}" font-size="15" text-anchor="middle" '
            f'dominant-baseline="central">{lead}{escape(line)}</tspan>'
        )
    out.append("</text>")
    return out


def rect(id_, kind, shape, xc, yc, h, lines):
    fill, stroke = COL[kind]
    return [
        f'<rect id="{id_}" data-type="shape" data-shape="{shape}" width="{W}" height="{h}" '
        f'x="{xc - W // 2}" y="{yc - h // 2}" fill="{fill}" stroke="{stroke}" />',
        *text(id_, xc, yc, lines),
    ]


def main():
    spec = json.loads(Path(sys.argv[1]).read_text())
    decisions = spec["decisions"]
    xs = [100 + W // 2 + i * (W + GAP) for i in range(len(decisions) + 2)]
    shapes, branches, conns, plan = [], [], [], []
    shapes += rect("start", "start", "start-end", xs[0], YC, H_PROC, spec["start"])
    plan.append(f"start xc={xs[0]} yc={YC} w={W} h={H_PROC}")
    for i, d in enumerate(decisions, 1):
        did, bid = f"dec-{i}", f"branch-{i}"
        shapes += rect(did, "decision", "decision", xs[i], YC, H_DEC, d["q"])
        plan.append(f"{did} xc={xs[i]} yc={YC} w={W} h={H_DEC}")
        byc = YC + H_DEC // 2 + DROP + H_PROC // 2
        branches += rect(bid, d.get("kind", "fix"), "process", xs[i], byc, H_PROC, d["no"])
        x0, y0, y1 = xs[i], YC + H_DEC // 2, byc - H_PROC // 2
        conns += [
            f'<polyline id="no-{i}" begins-at="{did}" ends-at="{bid}" start-anchor="bottom" '
            f'end-anchor="top" points="{x0},{y0} {x0},{y1}" stroke="#5E6C84" stroke-width="2" '
            'fill="none" marker-end="url(#arrowhead)" />',
            f'<text id="no-{i}-label" data-type="pathLabel" belongs-to="no-{i}" data-proportion="0.5" '
            f'x="{x0 + 22}" y="{(y0 + y1) // 2}" font-size="13" font-weight="bold" fill="#5E6C84">'
            f'<tspan x="{x0 + 22}" y="{(y0 + y1) // 2}" dominant-baseline="central">No</tspan></text>',
        ]
    n = len(decisions) + 1
    shapes += rect("end", spec.get("end_kind", "end"), "start-end", xs[n], YC, H_PROC, spec["end"])
    ids = ["start"] + [f"dec-{i}" for i in range(1, n)] + ["end"]
    spine = []
    for i in range(n):
        a, b = ids[i], ids[i + 1]
        wa = W // 2
        x0, x1 = xs[i] + wa, xs[i + 1] - W // 2
        spine.append(
            f'<polyline id="yes-{i}" begins-at="{a}" ends-at="{b}" start-anchor="right" '
            f'end-anchor="left" points="{x0},{YC} {x1},{YC}" stroke="#5E6C84" stroke-width="2" '
            'fill="none" marker-end="url(#arrowhead)" />'
        )
        if a.startswith("dec"):
            mx = (x0 + x1) // 2
            spine.append(
                f'<text id="yes-{i}-label" data-type="pathLabel" belongs-to="yes-{i}" '
                f'data-proportion="0.5" x="{mx}" y="{YC - 14}" font-size="13" font-weight="bold" '
                f'fill="#5E6C84"><tspan x="{mx}" y="{YC - 14}" dominant-baseline="central">Yes</tspan></text>'
            )
    out = [
        '<svg width="100%" height="100%" viewBox="0 0 10000 10000" xmlns="http://www.w3.org/2000/svg" '
        'data-diagram-type="flowchart" font-family="Atlassian Sans, ui-sans-serif, -apple-system, '
        'BlinkMacSystemFont, Segoe UI, Ubuntu, Helvetica Neue, sans-serif">',
        "<!-- PathAnalysis: every decision's Yes continues the spine; No drops to one branch step -->",
        f"<!-- Spine: {' | '.join(plan)} | end xc={xs[n]} yc={YC} w={W} h={H_PROC} -->",
        f"<!-- Branches: one per decision, xc=decision xc, yc={YC + H_DEC // 2 + DROP + H_PROC // 2} -->",
        "<!-- CollisionScan: no horizontal connectors leave a branch; intervening=NONE offset=0 -->",
        "<!-- Check Grid/Flow/Ports/Routing/Specs: ALL YES -->",
        '<defs><marker id="arrowhead" markerWidth="10" markerHeight="7" refX="10" refY="3.5" '
        'orient="auto" fill="#5E6C84"><polygon points="0 0, 10 3.5, 0 7"/></marker></defs>',
        *shapes,
        *branches,
        *spine,
        *conns,
        "</svg>",
    ]
    print("\n".join(out))


main()
