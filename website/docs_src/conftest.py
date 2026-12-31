"""Shared fixtures for the tutorial tests."""

from pathlib import Path

import pytest

DOCS_SRC = Path(__file__).parent


@pytest.fixture(scope="session", autouse=True)
def keep_tutorial_images():
    """Put existing tutorial images back after the tests have rewritten them.

    The tests run the tutorials, which save charts over the committed images, and
    charts render slightly differently from one machine to the next. The files
    are restored to how they were before the run; new images are left in place.
    """
    before = {
        path: path.read_bytes()
        for path in DOCS_SRC.rglob("images/*")
        if path.is_file()
    }
    yield
    for path, data in before.items():
        if not path.is_file() or path.read_bytes() != data:
            path.write_bytes(data)
