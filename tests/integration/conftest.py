import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from uyerip.adapters.tidal.catalog import TidalCatalog
from uyerip.config import Settings
from uyerip.runtime import Runtime, build_runtime

REPO_ROOT = Path(__file__).resolve().parents[2]

# The autouse fixtures in tests/conftest.py clear UYERIP_* variables, so read them at import.
ENVIRONMENT = {name: value for name, value in os.environ.items() if name.startswith("UYERIP_")}


def read_dotenv(path: Path) -> dict[str, str]:
    """Read KEY=VALUE lines of a .env file; a missing file gives an empty mapping."""
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        name, _, value = stripped.partition("=")
        values[name.strip()] = value.strip().strip("\"'")
    return values


DOTENV = read_dotenv(REPO_ROOT / ".env")


@dataclass(frozen=True, slots=True)
class LiveEnv:
    """Isolated settings for a live test and the IDs it may use."""

    settings: Settings
    downloads: Path
    database: Path

    def require_id(self, name: str, what: str) -> str:
        """Return the ID from `UYERIP_LIVE_<name>` or skip the test when it is unset."""
        value = ENVIRONMENT.get(f"UYERIP_LIVE_{name}") or DOTENV.get(f"UYERIP_LIVE_{name}")
        if not value:
            pytest.skip(f"set UYERIP_LIVE_{name} to {what} to run this test")
        return value


@pytest.fixture
def live_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> LiveEnv:
    """Use the stored session with a temporary download folder and history database."""
    monkeypatch.chdir(REPO_ROOT)  # Settings read the repository's .env from the working directory.
    for name, value in ENVIRONMENT.items():
        monkeypatch.setenv(name, value)

    downloads = tmp_path / "music"
    database = tmp_path / "history.db"
    monkeypatch.setenv("UYERIP_DOWNLOADS__FOLDER", str(downloads))
    monkeypatch.setenv("UYERIP_DATABASE__ENABLED", "true")
    monkeypatch.setenv("UYERIP_DATABASE__PATH", str(database))
    monkeypatch.setenv("UYERIP_LOG__DIR", str(tmp_path / "logs"))

    settings = Settings()
    session_file = settings.tidal.resolved_session_file
    if not session_file.is_file():
        pytest.skip(f"no Tidal session at {session_file}; run 'uyerip auth login' first")
    return LiveEnv(settings, downloads, database)


@pytest.fixture
async def runtime(live_env: LiveEnv) -> AsyncIterator[Runtime]:
    async with build_runtime(live_env.settings) as live_runtime:
        yield live_runtime


@pytest.fixture
def catalog(runtime: Runtime) -> TidalCatalog:
    return runtime._tidal_stack().catalog
