"""Fixtures of the study-layer tests.

Tests that need the published TR4 inputs take them from two checkouts:
``PERUNIT_STUDY_CASES`` (BMGBMZZZZZ/cases, unpacked) and
``PERUNIT_STUDY_SECTIONS`` (BMGBMZZZZZ/typical-operation-section). Without
them those tests are skipped, unless ``PERUNIT_STUDY_REQUIRE_DATA=1`` (set
in CI), which turns a missing checkout into a failure.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from perunit_study import config as config_module  # noqa: E402
from perunit_study.kernel import BUILDER_RELATIVE, Kernel  # noqa: E402
from perunit_study.model import NetworkModel  # noqa: E402

import mini  # noqa: E402


def _checkout(variable: str, marker: Path) -> Path:
    value = os.environ.get(variable)
    if value and (Path(value) / marker).exists():
        return Path(value)
    message = f"{variable} does not point at a checkout that holds {marker}"
    if os.environ.get("PERUNIT_STUDY_REQUIRE_DATA") == "1":
        pytest.fail(message)
    pytest.skip(message)


@pytest.fixture(scope="session")
def cases_root() -> Path:
    return _checkout("PERUNIT_STUDY_CASES", BUILDER_RELATIVE)


@pytest.fixture(scope="session")
def unpacked_cases_root(cases_root: Path) -> Path:
    return _checkout("PERUNIT_STUDY_CASES", Path("projects/tr4/data/phase2/mapped_inputs/cases.json"))


@pytest.fixture(scope="session")
def sections_root() -> Path:
    return _checkout("PERUNIT_STUDY_SECTIONS", Path("projects/tr4/out/tr4_element_P.csv"))


@pytest.fixture(scope="session")
def kernel(cases_root: Path) -> Kernel:
    return Kernel.from_cases(cases_root)


@pytest.fixture()
def cfg() -> dict:
    """The configuration without controls: the baseline of E2."""
    return config_module.without_controls(config_module.load())


@pytest.fixture()
def cfg_controls() -> dict:
    """The configuration as packaged, with the controls of E3."""
    return config_module.load()


@pytest.fixture()
def model(cfg: dict) -> NetworkModel:
    return NetworkModel(mini.mini_model(), cfg)
