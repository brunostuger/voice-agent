"""Tests that what goes live is what was tested: every package in pylock.toml (the list the
upload uses) has the same version, and the same file, as in uv.lock (the list the tests use)."""

import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def read(name: str) -> dict[str, Any]:
    return tomllib.loads((ROOT / name).read_text())


def test_the_upload_uses_the_tested_packages() -> None:
    tested = {package["name"]: package for package in read("uv.lock")["package"]}
    uploaded = read("pylock.toml")["packages"]
    assert {"fastapi", "pydantic", "starlette", "tzdata"} <= {one["name"] for one in uploaded}
    for package in uploaded:
        name = package["name"]
        assert package["version"] == tested[name]["version"], f"{name}: run `uv lock` or sync"
        known = {wheel["hash"] for wheel in tested[name]["wheels"]}
        for wheel in package["wheels"]:
            assert f"sha256:{wheel['hashes']['sha256']}" in known, name


def test_new_releases_wait_a_week() -> None:
    assert read("pyproject.toml")["tool"]["uv"]["exclude-newer"] == "7 days"
