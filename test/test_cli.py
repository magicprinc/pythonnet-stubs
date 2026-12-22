"""Tests for the stubgen command-line interface."""

from __future__ import annotations

import os
import subprocess
import sys
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from typing import TYPE_CHECKING

from stubgen.__main__ import _version

if TYPE_CHECKING:  # pragma: no cover
    import pytest


def test_version_without_package_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fall back to a source version when package metadata is unavailable."""

    def missing_version(name: str) -> str:
        raise PackageNotFoundError(name)

    monkeypatch.setattr("importlib.metadata.version", missing_version)
    assert _version() == "0.0.0+source"


def test_cli_help_and_version_from_source() -> None:
    """Run the CLI help and version commands from the source tree."""
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")}

    cases = (
        ([sys.executable, "-m", "stubgen"], "python -m stubgen"),
        ([sys.executable, "-c", "from stubgen.__main__ import main; main()"], "python -m stubgen"),
        (
            [
                sys.executable,
                "-c",
                (
                    "import sys; sys.argv[0] = 'pythonnet-stubgen'; "
                    "from stubgen.__main__ import main; main()"
                ),
            ],
            "pythonnet-stubgen",
        ),
    )
    for command, expected_program in cases:
        version = subprocess.run(
            [*command, "--version"],
            capture_output=True,
            check=False,
            env=env,
            text=True,
        )
        help_result = subprocess.run(
            [*command, "--help"],
            capture_output=True,
            check=False,
            env=env,
            text=True,
        )

        assert version.returncode == 0, version.stderr
        assert version.stdout.strip()
        assert help_result.returncode == 0, help_result.stderr
        assert help_result.stdout.startswith(f"usage: {expected_program} ")
        assert "extract" in help_result.stdout
        assert "build" in help_result.stdout
