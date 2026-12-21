from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "data" / "samples"))


@pytest.fixture(scope="session")
def tmp_data_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("add_data")


@pytest.fixture(scope="session")
def client(tmp_data_dir: Path):  # type: ignore[no-untyped-def]
    import os

    os.environ["ADD_DATA_DIR"] = str(tmp_data_dir)
    os.environ.pop("ADD_DATABASE_URL", None)
    from app.core.config import get_settings

    get_settings.cache_clear()
    from fastapi.testclient import TestClient

    from app.main import create_app

    with TestClient(create_app()) as c:
        yield c


@pytest.fixture(scope="session")
def samples():  # type: ignore[no-untyped-def]
    import generate_samples as g

    return g
