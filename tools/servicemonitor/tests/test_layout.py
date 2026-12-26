"""Every tab, laid out by a real browser (headless Chromium, PT-207): no two boxes side by
side in a grid or flex row overlap, no box sticks out of its parent, and the page is no
wider than the window, at a desktop and a phone width. The other tests read the HTML; a
CSS mistake (#696: the Skills board took base.html's .lane grid and its cards overlapped)
only shows here. So does the 15 s refresh, and what the page says once it fails (PT-366).

The app is served from the recordings the other tests use, through Playwright's request
routing into a TestClient: no port, no cluster, no Docker. It needs Chromium
(`uv run playwright install --only-shell chromium`), so `uv run pytest` leaves it out (pyproject's
addopts) and CI runs it in its own job: `uv run pytest tests/test_layout.py`."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import Browser, Page, Route, ViewportSize, expect, sync_playwright

from app.main import app
from tests import test_status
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


def serve(route: Route) -> None:
    """The app's own answer to the browser's request."""
    response = TestClient(app).get(route.request.url.removeprefix(ORIGIN))
    route.fulfill(
        status=response.status_code, headers=dict(response.headers), body=response.content
    )


@pytest.fixture
def page(browser: Browser) -> Iterator[Page]:
    page = browser.new_page()
    page.route(f"{ORIGIN}/**", serve)
    yield page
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
@pytest.mark.parametrize("down", [False, True])
def test_the_overview_folded_and_unfolded_lays_out(
    page: Page, healthy: Cluster, down: bool, width: str
) -> None:
    """Everything healthy, and one namespace Down; each as it is served, then with every
    panel open."""
    if down:
        healthy.targets[0]["health"] = "down"
    page.set_viewport_size(WIDTHS[width])
    page.goto(ORIGIN)
    page.evaluate("document.fonts.ready")
    assert page.locator(".nstable").is_visible() is down
    assert page.evaluate(PROBLEMS) == []
    page.evaluate("document.querySelectorAll('details').forEach(d => { d.open = true })")
    assert page.locator(".nstable").is_visible()
    assert page.evaluate(PROBLEMS) == []


def refreshed(page: Page) -> None:
    """The next refresh, landed: it brings a new #live."""
    page.evaluate("document.getElementById('live').dataset.old = ''")
    page.clock.run_for(15_000)
    expect(page.locator("#live")).not_to_have_attribute("data-old", "")


def test_a_refresh_keeps_what_the_reader_opened_and_folds_the_rest(
    page: Page, healthy: Cluster, uncached: None
) -> None:
    namespaces, components = page.locator("#fold-namespaces"), page.locator("#fold-components")
    page.clock.install()
    page.goto(ORIGIN)
    components.locator("summary").click()
    refreshed(page)
    expect(components).to_have_attribute("open", "")  # the reader's, over the page's fold
    expect(namespaces).not_to_have_attribute("open", "")

    healthy.targets[0]["health"] = "down"
    refreshed(page)
    expect(namespaces).to_have_attribute("open", "")  # a problem opens it
    namespaces.locator("summary").first.click()
    refreshed(page)
    expect(namespaces).not_to_have_attribute("open", "")  # the reader closed it

    healthy.targets[0]["health"] = "up"
    refreshed(page)
    healthy.targets[0]["health"] = "down"
    refreshed(page)
    expect(namespaces).to_have_attribute("open", "")  # a new problem opens it again

    healthy.targets[0]["health"] = "up"
    refreshed(page)
    expect(namespaces).not_to_have_attribute("open", "")  # healthy again, not the reader's
    expect(components).to_have_attribute("open", "")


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
