"""The job-agent command must point at a package that pip actually installs."""
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_console_script_module_is_packaged():
    setuptools = pytest.importorskip("setuptools")
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    module = pyproject["project"]["scripts"]["job-agent"].split(":")[0]
    include = pyproject["tool"]["setuptools"]["packages"]["find"]["include"]
    packages = setuptools.find_packages(str(ROOT), include=include)
    assert module.rpartition(".")[0] in packages
