"""The Learn tab (PT-218): a deploy from push to pods in eight stages, each with one sentence
and the link behind it. Its animation runs in a browser; tests/test_layout.py lays it out."""

import html
import re

from fastapi.testclient import TestClient

from app.main import app
from tests import test_status

cluster = test_status.cluster  # the monitors' recording behind the page's shell


def page() -> str:
    response = TestClient(app).get("/learn")
    assert response.status_code == 200
    return html.unescape(response.text)


def test_it_steps_through_eight_stages_in_order() -> None:
    stops = re.findall(r'data-go="(\d)"><span>\d</span>([^<]+)</button>', page())
    assert stops == [
        ("1", "Push"),
        ("2", "CI checks"),
        ("3", "Release tag"),
        ("4", "Build and sign"),
        ("5", "Digest PR"),
        ("6", "Argo CD sync"),
        ("7", "Admission"),
        ("8", "Pods ready"),
    ]


def test_each_stage_has_its_drawing_a_sentence_and_a_link() -> None:
    text = page()
    for n in range(1, 9):
        assert f'<g data-s="{n}">' in text
        say = re.search(rf'data-say="{n}"[^>]*>\s*<h3>.+?</h3><p>(.+?)</p><a href="(.+?)"', text)
        assert say, n
        assert say[2].startswith(("https://github.com/easypeasyops/", "https://consultingcem."))
    # The first stage shows at load; the others wait for Next.
    assert 'data-say="1">' in text
    assert len(re.findall(r'data-say="\d" hidden>', text)) == 7


def test_its_tab_is_current_in_the_rail() -> None:
    assert '<a href="/learn" aria-current="page">Learn</a>' in page()


def test_without_motion_each_stage_is_a_still() -> None:
    # Keyframes give only where a shape starts; with reduced motion none runs.
    text = page()
    still = "@media (prefers-reduced-motion: reduce) { .learn * { animation: none !important } }"
    assert still in text
    assert not re.search(r"@keyframes \w+ \{ from \{[^}]*\} to", text)
