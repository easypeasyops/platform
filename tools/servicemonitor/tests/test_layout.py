"""Every tab, laid out by a real browser (headless Chromium, PT-207): no two boxes side by
side in a grid or flex row overlap, no box sticks out of its parent, and the page is no
wider than the window, at a desktop and a phone width. The other tests read the HTML; a
CSS mistake (#696: the Skills board took base.html's .lane grid and its cards overlapped)
only shows here. So does the 15 s refresh, and what the page says once it fails (PT-366).

The app is served from the recordings the other tests use, through Playwright's request
routing into a TestClient: no port, no cluster, no Docker. It needs Chromium
(`uv run playwright install --only-shell chromium`), so `uv run pytest` leaves it out (pyproject's
addopts) and CI runs it in its own job: `uv run pytest tests/test_layout.py`."""

import os
import re
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import Browser, Locator, Page, Route, ViewportSize, expect, sync_playwright

from app import pages
from app.main import app
from tests import test_status
from tests.test_details import profiled
from tests.test_status import Cluster

cluster = test_status.cluster  # the monitors' recording behind every tab
healthy = test_status.healthy
ORIGIN = "http://servicemonitor.test"
TABS = ["/", "/monitors", "/graph", "/skills", "/radar", "/learn"]
WIDTHS: dict[str, ViewportSize] = {
    "desktop": {"width": 1440, "height": 900},
    "phone": {"width": 390, "height": 844},
}

# What the browser sees wrong, one line each: the elements are named by tag, id and class.
# Only HTML that CSS lays out: an SVG drawing places its own shapes, and .sr text is a 1px
# box for screen readers on purpose.
PROBLEMS = """() => {
  const name = e => e.tagName.toLowerCase() + (e.id ? "#" + e.id : "") +
    [...e.classList].map(c => "." + c).join("");
  const box = e => e.getBoundingClientRect();
  const laidOut = e => {
    const s = getComputedStyle(e);
    return e instanceof HTMLElement && !e.closest(".sr") && s.display !== "none" &&
      s.visibility !== "hidden" && !["absolute", "fixed"].includes(s.position) &&
      box(e).width > 0 && box(e).height > 0;
  };
  const problems = [];
  const page = document.documentElement;
  if (page.scrollWidth > page.clientWidth) {
    problems.push(`the page is ${page.scrollWidth}px wide in a ${page.clientWidth}px window`);
  }
  for (const e of document.body.querySelectorAll("*")) {
    if (!laidOut(e)) continue;
    const s = getComputedStyle(e);
    if (/grid|flex/.test(s.display)) {
      const kids = [...e.children].filter(laidOut);
      for (let i = 0; i < kids.length; i++) {
        for (let j = i + 1; j < kids.length; j++) {
          const a = box(kids[i]), b = box(kids[j]);
          const x = Math.min(a.right, b.right) - Math.max(a.left, b.left);
          const y = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
          if (x > 1 && y > 1) {
            problems.push(`${name(kids[i])} and ${name(kids[j])} overlap in ${name(e)}`);
          }
        }
      }
    }
    // Out of its parent's box, not just into its padding: fonts render a few px wider on
    // Linux than on a Mac, and a gutter is there to take that.
    if (s.overflowX === "visible") {
      for (const kid of [...e.children].filter(laidOut)) {
        const out = Math.max(box(kid).right - box(e).right, box(e).left - box(kid).left);
        if (out > 1) problems.push(`${name(kid)} sticks out of ${name(e)} by ${out}px`);
      }
    }
  }
  return problems;
}"""


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


def tab(page: Page, name: str) -> Locator:
    """A tab of the open details, by what it is called: its radio button."""
    return page.locator(".detail:visible").get_by_role("radio", name=name)


def serve(route: Route) -> None:
    """The app's own answer to the browser's request."""
    response = TestClient(app).get(route.request.url.removeprefix(ORIGIN))
    route.fulfill(
        status=response.status_code, headers=dict(response.headers), body=response.content
    )


@pytest.fixture
def page(browser: Browser, request: pytest.FixtureRequest) -> Iterator[Page]:
    page = browser.new_page()
    page.route(f"{ORIGIN}/**", serve)
    yield page
    if folder := os.environ.get("SHOTS"):  # what each test ended on, to look at
        name = re.sub(r"\W+", "-", request.node.name).strip("-")
        for scheme in ("light", "dark"):
            page.emulate_media(color_scheme=scheme)
            page.screenshot(path=Path(folder) / f"{name}-{scheme}.png", full_page=True)
    page.close()


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("tab", TABS)
def test_nothing_overlaps_or_overflows(page: Page, tab: str, width: str) -> None:
    page.set_viewport_size(WIDTHS[width])
    response = page.goto(ORIGIN + tab)
    assert response is not None and response.ok
    page.evaluate("document.fonts.ready")  # the app's own fonts, as people see the page
    assert page.evaluate(PROBLEMS) == []


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("group", [key for key in pages.GROUP_BY if key])
def test_the_overview_s_boxes_lay_out(page: Page, cluster: Cluster, group: str, width: str) -> None:
    """Grouped with its chip (PT-420), then with a tile's details open."""
    profiled(cluster)
    page.set_viewport_size(WIDTHS[width])
    page.goto(ORIGIN)
    page.evaluate("document.fonts.ready")
    expect(page.locator(".proj")).to_have_count(0)
    page.get_by_role("link", name=pages.GROUP_BY[group], exact=True).click()
    page.wait_for_url(f"{ORIGIN}/?group={group}")
    page.evaluate("document.fonts.ready")
    assert page.locator(".proj a.tile").count() == 16
    assert page.evaluate(PROBLEMS) == []
    page.locator(".boxes a.tile").first.click()
    expect(page.locator(".detail:visible")).to_have_count(1)
    assert page.evaluate(PROBLEMS) == []


def test_a_refresh_keeps_what_the_tiles_are_grouped_by(
    page: Page, healthy: Cluster, uncached: None
) -> None:
    page.clock.install()
    page.goto(ORIGIN + "/?group=app")
    page.locator('a.tile[href="#d-kyverno"]').click()
    refreshed(page)
    expect(page.locator(".proj", has_text="Kyverno").first).to_be_visible()
    expect(page.locator('.chips a[aria-current="true"]')).to_have_text("App")
    expect(page.locator(".detail:visible")).to_have_id("d-kyverno")


@pytest.mark.parametrize("width", WIDTHS)
def test_a_name_opens_its_own_details_a_component_s_or_a_namespace_s(
    page: Page, cluster: Cluster, uncached: None, width: str
) -> None:
    """PT-421: in "needs you", then in its box; and they stay open over a refresh."""
    page.set_viewport_size(WIDTHS[width])
    page.clock.install()
    page.goto(ORIGIN)
    page.evaluate("document.fonts.ready")
    opened = page.locator(".detail:visible")
    needs = page.locator(".needs")
    needs.get_by_role("link", name="Front door", exact=True).click()
    expect(opened).to_have_id("c-front-door")
    expect(opened).to_be_in_viewport()
    assert page.evaluate(PROBLEMS) == []
    needs.get_by_role("link", name="monitoring", exact=True).click()
    expect(opened).to_have_id("d-monitoring")
    page.goto(ORIGIN + "/?group=app")
    page.locator(".boxes").get_by_role("link", name="Grafana", exact=True).click()
    expect(opened).to_have_id("c-grafana")
    refreshed(page)
    expect(opened).to_have_id("c-grafana")
    assert page.evaluate(PROBLEMS) == []


def test_the_one_list_is_by_name_on_a_phone_too(page: Page, healthy: Cluster) -> None:
    """Only a box puts its problems first there."""
    healthy.targets[0]["health"] = "down"
    page.set_viewport_size(WIDTHS["phone"])
    page.goto(ORIGIN)
    drawn = [
        (tile.bounding_box() or {"x": 0, "y": 0}, tile) for tile in page.locator("a.tile").all()
    ]
    drawn.sort(key=lambda one: (one[0]["y"], one[0]["x"]))
    names = [tile.locator(".mono").inner_text() for _, tile in drawn]
    assert len(names) == 16 and names == sorted(names)


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("down", [False, True])
def test_the_overview_and_its_details_lay_out(
    page: Page, healthy: Cluster, down: bool, width: str
) -> None:
    """Everything healthy, and one namespace Down; each as it is served, then with
    each of two namespaces' details open."""
    if down:
        healthy.targets[0]["health"] = "down"
    page.set_viewport_size(WIDTHS[width])
    page.goto(ORIGIN)
    page.evaluate("document.fonts.ready")
    assert page.locator(".nstiles").first.is_visible()  # the tiles never fold
    assert page.locator(".detail:visible").count() == 0
    assert page.evaluate(PROBLEMS) == []
    for namespace in ("aipostit-prod", "argocd"):
        page.locator(f'a.tile[href="#d-{namespace}"]').click()
        expect(page.locator(".detail:visible")).to_have_id(f"d-{namespace}")
        for name in ("Information", "Alerts & warnings"):
            tab(page, name).check()
            assert page.evaluate(PROBLEMS) == []


def contrast(one: str, other: str) -> float:
    """WCAG's contrast ratio of two colours as the browser computes them: "rgb(200, 57, 46)"."""

    def luminance(colour: str) -> float:
        parts = [int(n) / 255 for n in re.findall(r"\d+", colour)]
        assert len(parts) == 3, colour  # an alpha would need what is behind it
        r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    dark, light = sorted((luminance(one), luminance(other)))
    return (light + 0.05) / (dark + 0.05)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_down_square_stands_out_from_an_up_one(
    page: Page, healthy: Cluster, scheme: Literal["light", "dark"]
) -> None:
    # One of aipostit-prod's two targets: a down square beside an up one.
    next(t for t in healthy.targets if t["labels"]["job"] == "aipostit")["health"] = "down"
    page.emulate_media(color_scheme=scheme)
    page.goto(ORIGIN)
    page.locator("a.tile.down").click()  # the squares are in its details
    expect(page.locator(".detail:visible")).to_have_id("d-aipostit-prod")
    tab(page, "Information").check()

    def style(selector: str, name: str) -> str:
        shown = f"getComputedStyle(document.querySelector('{selector}')).{name}"
        return str(page.evaluate(shown))

    down = style("#d-aipostit-prod a.square.down", "backgroundColor")
    assert (
        style("#d-aipostit-prod a.square.up", "backgroundColor") == "rgba(0, 0, 0, 0)"
    )  # an outline only
    for beside in (
        style("#d-aipostit-prod a.square.up", "borderTopColor"),
        style(".panel", "backgroundColor"),
        style("#d-aipostit-prod .part", "backgroundColor"),
    ):
        assert contrast(down, beside) >= 3, beside
    width = "document.querySelector('#d-aipostit-prod a.square.{}').getBoundingClientRect().width"
    assert page.evaluate(width.format("down")) > page.evaluate(width.format("up"))


def test_on_a_phone_the_tiles_are_two_across_problems_first_in_their_group(
    page: Page, healthy: Cluster
) -> None:
    down = next(t for t in healthy.targets if t["labels"]["job"] == "kps-alertmanager")
    down["health"] = "down"  # monitoring's, which its box has after event-exporter
    page.set_viewport_size(WIDTHS["phone"])
    page.goto(ORIGIN + "/?group=app")
    box = page.locator(".proj", has=page.locator("a[href='#d-monitoring']"))
    platform = box.locator("a.tile")
    boxes = [(tile.bounding_box() or {"x": 0, "y": 0}, tile) for tile in platform.all()]
    top = min(boxes, key=lambda box: (box[0]["y"], box[0]["x"]))[1]
    assert top.locator(".mono").inner_text() == "monitoring"
    assert "Down" in top.inner_text()
    assert len({box["x"] for box, _ in boxes}) == 2
    # Its details' five parts are one under another, in the same order as on a desktop.
    top.click()
    expect(page.locator(".detail:visible")).to_have_id("d-monitoring")
    tab(page, "Information").check()
    parts = page.locator(".detail:visible .part")
    assert len({(part.bounding_box() or {"x": 0})["x"] for part in parts.all()}) == 1
    assert [part.locator("h4").inner_text().split()[0] for part in parts.all()] == [
        "Workload",
        "Error",
        "Requests",
        "CronJobs",
        "Monitors",
    ]


@pytest.mark.parametrize("width", WIDTHS)
def test_an_slo_s_name_is_on_one_line_in_the_details(
    page: Page, cluster: Cluster, width: str
) -> None:
    """Seen live (PT-400): "redirect-availability" broken into five lines of a few letters."""
    for budget in cluster.budgets:
        budget["metric"]["slo"] = budget["metric"]["slo"].replace(
            "aipostit", "redirect-to-the-long"
        )
    page.set_viewport_size(WIDTHS[width])
    page.goto(ORIGIN)
    page.locator('a.tile[href="#d-aipostit-prod"]').click()
    tab(page, "Information").check()
    names = page.locator("#d-aipostit-prod .budget .mono")
    expect(names.first).to_be_visible()
    assert names.count() == 2
    for name in names.all():
        box = name.bounding_box()
        assert box and box["height"] < 20 and box["width"] > 100, name.inner_text()


def test_an_address_that_names_a_tile_opens_its_details(page: Page, cluster: Cluster) -> None:
    page.goto(f"{ORIGIN}/#d-argocd")
    expect(page.locator(".detail:visible")).to_have_id("d-argocd")
    expect(page.locator('a.tile[href="#d-argocd"]')).to_have_attribute("aria-current", "true")


def test_without_the_page_s_script_a_tile_s_link_still_shows_its_details(
    browser: Browser, cluster: Cluster
) -> None:
    context = browser.new_context(java_script_enabled=False)
    page = context.new_page()
    page.route(f"{ORIGIN}/**", serve)
    page.goto(ORIGIN)
    assert page.locator(".detail:visible").count() == 0
    page.locator('a.tile[href="#d-argocd"]').click()
    expect(page.locator(".detail:visible")).to_have_id("d-argocd")
    page.locator("#d-argocd label", has_text="Information").click()
    expect(page.locator("#d-argocd .info")).to_be_visible()
    expect(page.locator("#d-argocd .reasons")).to_be_hidden()
    context.close()


def test_a_picked_tile_s_details_come_into_view_on_a_phone(page: Page, cluster: Cluster) -> None:
    page.set_viewport_size(WIDTHS["phone"])
    page.goto(ORIGIN)
    page.locator('a.tile[href="#d-aipostit-prod"]').click()
    expect(page.locator("#d-aipostit-prod .dhead")).to_be_in_viewport()


KYVERNO = "ServiceMonitor/argocd/kyverno"


def test_an_address_that_names_a_monitor_picks_its_tile_and_shows_its_details(
    page: Page, cluster: Cluster
) -> None:
    """The Overview's links: a namespace's monitors, and one of them."""
    page.goto(f"{ORIGIN}/monitors?q=argocd#{KYVERNO}")
    expect(page.locator(".mdetail:visible")).to_have_id(KYVERNO)
    expect(page.locator(f'a.mtile[href="#{KYVERNO}"]')).to_have_attribute("aria-current", "true")
    expect(page.locator(".mpanel .hint")).to_be_hidden()


def test_with_no_monitor_picked_the_panel_says_to_pick_one(page: Page, cluster: Cluster) -> None:
    page.goto(f"{ORIGIN}/monitors")
    assert page.locator(".mdetail:visible").count() == 0
    expect(page.locator(".mpanel .hint")).to_be_visible()


def test_without_the_page_s_script_a_monitor_s_link_still_shows_its_details(
    browser: Browser, cluster: Cluster
) -> None:
    context = browser.new_context(java_script_enabled=False)
    page = context.new_page()
    page.route(f"{ORIGIN}/**", serve)
    page.goto(f"{ORIGIN}/monitors")
    page.locator(f'a.mtile[href="#{KYVERNO}"]').click()
    expect(page.locator(".mdetail:visible")).to_have_id(KYVERNO)
    expect(page.locator(".mpanel .hint")).to_be_hidden()
    context.close()


@pytest.mark.parametrize("width", WIDTHS)
def test_the_monitor_s_panel_is_the_same_place_and_size_whichever_tile_is_picked(
    page: Page, cluster: Cluster, width: str
) -> None:
    """One target down, so a monitor with an error, alerts and a budget is among them."""
    cluster.targets[0]["health"] = "down"
    cluster.targets[0]["lastError"] = "context deadline exceeded"
    page.set_viewport_size(WIDTHS[width])
    page.goto(f"{ORIGIN}/monitors")
    box = "(e) => [e.offsetLeft, e.offsetTop, e.offsetWidth, e.offsetHeight]"
    inside = "(e) => [e.offsetLeft, e.offsetTop, e.offsetWidth]"  # as tall as it has to say
    seen = {tuple(page.locator(".mpanel").evaluate(box))}
    within = set()
    tiles = page.locator("a.mtile").all()
    assert len(tiles) == 9
    for tile in tiles:
        tile.click()
        # Its own details: the tile picked before it has one visible too, until the page swaps them.
        expect(page.locator(".mdetail:visible")).to_have_id(str(tile.get_attribute("href"))[1:])
        seen.add(tuple(page.locator(".mpanel").evaluate(box)))
        within.add(tuple(page.locator(".mdetail:visible").evaluate(inside)))
        assert page.evaluate(PROBLEMS) == []
    assert len(seen) == 1 and len(within) == 1


def test_a_picked_monitor_s_details_come_into_view_on_a_phone(page: Page, cluster: Cluster) -> None:
    page.set_viewport_size(WIDTHS["phone"])
    page.goto(f"{ORIGIN}/monitors")
    page.locator("a.mtile").first.click()
    expect(page.locator(".mdetail:visible h3")).to_be_in_viewport()


def places(page: Page) -> list[tuple[float, float]]:
    """Where each part of the open details is, from the details' own corner."""
    corner = page.locator(".detail:visible").bounding_box() or {"x": 0, "y": 0}
    boxes = [part.bounding_box() or corner for part in page.locator(".detail:visible .part").all()]
    return [(box["x"] - corner["x"], box["y"] - corner["y"]) for box in boxes]


def test_the_details_parts_stay_where_they_are_whichever_tile_is_picked(
    page: Page, cluster: Cluster
) -> None:
    """Every part, both rows: a namespace with much to say scrolls inside its part, so no
    part below or beside it moves (found live on 0.21.0, where the second row did)."""
    page.set_viewport_size(WIDTHS["desktop"])
    page.goto(ORIGIN)
    seen = {}
    for tile in page.locator("a.tile").all():
        name = (tile.get_attribute("href") or "")[1:]
        tile.click()
        expect(page.locator(".detail:visible")).to_have_id(name)
        tab(page, "Information").check()
        panel = page.locator(".detail:visible").bounding_box()
        assert panel
        top = panel["y"]
        boxes = [part.bounding_box() for part in page.locator(".detail:visible .part").all()]
        seen[name] = [(b["x"], b["y"] - top, b["width"], b["height"]) for b in boxes if b]
    first = seen["d-aipostit-prod"]
    assert len(seen) == 16 and len(first) == 5
    assert len({x for x, *_ in first}) == 3 and len({y for _, y, *_ in first}) == 2
    assert {name for name, found in seen.items() if found != first} == set()


def test_a_reason_is_a_line_until_its_details_are_opened_and_a_refresh_keeps_them(
    page: Page, cluster: Cluster, uncached: None
) -> None:
    """Then its condition is beside it, in sight without scrolling."""
    alert = cluster.alerts[0]
    rule = {"query": "kube_job_failed > 0", "duration": 900, "alerts": [alert]}
    cluster.bodies["rules"] = {"data": {"groups": [{"rules": [rule]}]}}
    page.set_viewport_size(WIDTHS["desktop"])
    page.clock.install()
    page.goto(f"{ORIGIN}/#d-aipostit-prod")
    reason = page.locator(".detail:visible .reasons li").first
    line = reason.bounding_box()
    assert line and line["height"] < 60
    expect(reason.locator(".what b")).to_have_text("Job failed to complete.")
    expect(reason.locator("pre")).to_be_hidden()
    assert page.evaluate(PROBLEMS) == []
    reason.locator("summary").click()
    refreshed(page)
    expect(reason.locator("pre")).to_be_visible()
    box = page.locator(".detail:visible .reasons").bounding_box()
    condition = reason.locator("pre").bounding_box()
    assert box and condition
    assert condition["y"] + condition["height"] <= box["y"] + box["height"]
    assert page.evaluate(PROBLEMS) == []


def test_every_tile_opens_on_its_alerts_the_first_tab(page: Page, cluster: Cluster) -> None:
    """And what is under the details stays where it is, whichever tab shows."""
    page.set_viewport_size(WIDTHS["desktop"])
    page.goto(ORIGIN)
    tones, heights = set(), set()
    for tile in page.locator("a.tile").all():
        tone = re.findall(r"tile (\w+)", tile.get_attribute("class") or "")[0]
        tile.click()
        opened = page.locator(".detail:visible")
        name = (tile.get_attribute("href") or "")[3:]
        expect(opened).to_have_id(f"d-{name}")
        alerts, information = tab(page, "Alerts & warnings"), tab(page, "Information")
        expect(alerts).to_be_checked()
        expect(opened.locator(".dtabs input").first).to_have_id(f"a-{name}")
        for picked in (information, alerts):
            picked.check()
            expect(opened.locator(".info")).to_be_visible(visible=picked is information)
            expect(opened.locator(".reasons")).to_be_visible(visible=picked is alerts)
            panes = opened.locator(".info, .reasons").locator("visible=true")
            box = panes.bounding_box()
            heights.add(box and box["height"])
        tones.add(tone)
    assert {"ok", "warn"} <= tones
    assert len(heights) == 1


def test_a_refresh_keeps_the_details_tab_and_the_keyboard_changes_it(
    page: Page, cluster: Cluster, uncached: None
) -> None:
    page.clock.install()
    page.goto(f"{ORIGIN}/#d-aipostit-prod")
    alerts, information = tab(page, "Alerts & warnings"), tab(page, "Information")
    expect(alerts).to_be_checked()
    alerts.focus()
    page.keyboard.press("ArrowRight")
    expect(information).to_be_checked()
    refreshed(page)
    expect(information).to_be_checked()
    expect(information).to_be_focused()


def test_the_profile_s_groups_stay_where_they_are_whichever_tile_is_picked(
    page: Page, cluster: Cluster
) -> None:
    """PT-401: three groups in a row above the parts, a long value cut on its line."""
    page.set_viewport_size(WIDTHS["desktop"])
    page.goto(ORIGIN)
    seen = {}
    for tile in page.locator("a.tile").all():
        name = (tile.get_attribute("href") or "")[1:]
        tile.click()
        expect(page.locator(".detail:visible")).to_have_id(name)
        tab(page, "Information").check()
        panel = page.locator(".detail:visible").bounding_box()
        assert panel
        boxes = [fact.bounding_box() for fact in page.locator(".detail:visible .fact").all()]
        seen[name] = [(b["x"], b["y"] - panel["y"], b["width"], b["height"]) for b in boxes if b]
        # PT-405: a group's last row, the fourth of "What it is", is inside its box.
        cut = "(e) => e.querySelector('dl').getBoundingClientRect().bottom > "
        cut += "e.getBoundingClientRect().bottom"
        assert not any(fact.evaluate(cut) for fact in page.locator(".detail:visible .fact").all())
    first = seen["d-aipostit-prod"]
    assert len(seen) == 16 and len(first) == 3
    assert len({x for x, *_ in first}) == 3 and len({y for _, y, *_ in first}) == 1
    assert {name for name, found in seen.items() if found != first} == set()


def test_a_picked_tile_stays_open_over_a_refresh_until_it_is_closed(
    page: Page, healthy: Cluster, uncached: None
) -> None:
    page.clock.install()
    page.goto(ORIGIN)
    tile = page.locator('a.tile[href="#d-kyverno"]')
    tile.click()
    expect(page.locator(".detail:visible")).to_have_id("d-kyverno")
    expect(tile).to_have_attribute("aria-current", "true")
    next(t for t in healthy.targets if t["labels"]["job"] == "kyverno-svc-metrics")["health"] = (
        "down"
    )
    refreshed(page)
    expect(page.locator(".detail:visible")).to_have_id("d-kyverno")  # the new page's, still open
    expect(page.locator(".detail:visible .pill").first).to_have_text("Down")
    expect(page.locator('a.tile[href="#d-kyverno"]')).to_have_attribute("aria-current", "true")
    page.locator(".detail:visible .close").click()
    expect(page.locator(".detail:visible")).to_have_count(0)
    refreshed(page)
    expect(page.locator(".detail:visible")).to_have_count(0)
    expect(page.locator("a.tile[aria-current]")).to_have_count(0)


@pytest.mark.parametrize("width", WIDTHS)
def test_a_number_in_the_history_is_whole_or_left_to_its_cell_s_text(
    page: Page, cluster: Cluster, width: str
) -> None:
    this_hour = int(time.time()) // 3600 * 3600 + 3600
    cluster.bodies["history"]["alerts"]["data"]["result"] = [
        {
            "metric": {},
            "values": [[this_hour - 3600 * n, ("2", "20", "200")[n % 3]] for n in range(24)],
        }
    ]
    page.set_viewport_size(WIDTHS[width])
    page.goto(ORIGIN)
    page.evaluate("document.fonts.ready")
    cells = page.locator(".cells .cell.h-alerts").all()
    assert len(cells) == 24
    for cell in cells:
        text = cell.locator("[aria-hidden]").text_content()
        assert f"up to {text} " in (cell.locator(".sr").text_content() or "")
        box, number = cell.bounding_box(), cell.locator("[aria-hidden]").bounding_box()
        assert box and number
        inside = number["x"] >= box["x"] and number["width"] <= box["width"]
        below = number["y"] >= box["y"] + box["height"]  # clipped, all of it
        assert inside or below
        if text != "20":  # it just fits a phone's cell on Linux, and just doesn't on a Mac
            assert below is (text == "200" and width == "phone")


def refreshed(page: Page) -> None:
    """The next refresh, landed: it brings a new #live."""
    page.evaluate("document.getElementById('live').dataset.old = ''")
    page.clock.run_for(15_000)
    expect(page.locator("#live")).not_to_have_attribute("data-old", "")


def test_a_refresh_keeps_what_the_reader_opened_and_closed(
    page: Page, healthy: Cluster, uncached: None
) -> None:
    fold = page.locator("#live details").first
    page.clock.install()
    page.goto(ORIGIN + "/graph")
    expect(fold).not_to_have_attribute("open", "")
    fold.locator("summary").click()
    refreshed(page)
    expect(fold).to_have_attribute("open", "")  # the reader's, over the page's
    fold.locator("summary").click()
    refreshed(page)
    expect(fold).not_to_have_attribute("open", "")


def test_a_page_that_stopped_refreshing_says_so_until_the_next_answer(page: Page) -> None:
    """The verdict is the largest text on the page, and the title is all a background tab
    shows: neither may keep saying what was true before the answers stopped."""

    def icon() -> str | None:
        return page.locator("link[rel=icon]").get_attribute("href")

    page.clock.install()
    page.goto(ORIGIN)
    page.evaluate("document.title = 'not refreshed yet'")
    page.clock.run_for(15_000)
    expect(page).to_have_title("(10) ServiceMonitors")  # a refresh updates it
    answered = page.evaluate("Date.now()")
    verdict, said, drawn = page.locator("#verdict"), page.inner_text("#verdict"), icon()

    page.route(f"{ORIGIN}/**", lambda route: route.abort())
    for _ in range(2):  # still since the last answer, not since the last try
        page.clock.run_for(15_000)
        expect(page).to_have_title("(?) ServiceMonitors")
        expect(verdict).to_contain_text("Out of date since")
        since = page.evaluate("Date.parse(document.querySelector('#verdict time').dateTime)")
        assert abs(since - answered) < 5_000
        assert verdict.locator("time").count() == 1
        assert icon() != drawn

    page.unroute(f"{ORIGIN}/**")
    page.route(f"{ORIGIN}/**", serve)
    page.clock.run_for(15_000)
    expect(page).to_have_title("(10) ServiceMonitors")
    expect(verdict).to_have_text(said)
    assert icon() == drawn


def test_a_tab_with_no_verdict_still_says_it_stopped_refreshing(page: Page) -> None:
    page.clock.install()
    page.goto(f"{ORIGIN}/learn")
    page.route(f"{ORIGIN}/**", lambda route: route.abort())
    page.clock.run_for(15_000)
    expect(page).to_have_title("(?) ServiceMonitors")
    expect(page.locator("#status")).to_contain_text("Not refreshing")
