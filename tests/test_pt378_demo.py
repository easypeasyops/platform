"""PT-378 demo, never merge."""

import random


def test_fails_about_1_time_in_20() -> None:
    assert random.random() > 0.05  # noqa: S311
