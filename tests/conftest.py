from contextlib import ExitStack

import pytest

from geopackage_validator import utils


@pytest.fixture
def open_dataset():
    with ExitStack() as stack:
        yield lambda *args: stack.enter_context(utils.open_dataset(*args))
