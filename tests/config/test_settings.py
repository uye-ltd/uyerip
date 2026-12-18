import re
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from uyerip.config import (
    ArtworkSettings,
    ConversionSettings,
    DatabaseSettings,
    DownloadSettings,
    LogSettings,
    NamingSettings,
    Settings,
    TidalSettings,
    config_file_path,
    load_settings,
)
from uyerip.config.settings import env_fields

ENV_EXAMPLE = Path(__file__).parents[2] / ".env.example"


def test_settings_use_code_defaults() -> None:
    settings = load_settings()
    assert settings.console.width is None
    assert settings.console.color_system == "auto"
    assert settings.log.level == "INFO"
    assert settings.log.format == "console"
    assert settings.log.dir is None


def test_nested_environment_variables(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("UYERIP_CONSOLE__WIDTH", "120")
    monkeypatch.setenv("UYERIP_LOG__LEVEL", "WARNING")
    monkeypatch.setenv("UYERIP_LOG__DIR", str(tmp_path))

    settings = load_settings()

    assert settings.console.width == 120
    assert settings.log.level == "WARNING"
    assert settings.log.resolved_dir == tmp_path


def test_process_environment_overrides_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    Path(".env").write_text("UYERIP_LOG__LEVEL=ERROR\nUYERIP_LOG__FORMAT=json\n")
    monkeypatch.setenv("UYERIP_LOG__LEVEL", "DEBUG")

    settings = load_settings()

    assert settings.log.level == "DEBUG"
    assert settings.log.format == "json"


def test_empty_values_fall_back_to_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UYERIP_CONSOLE__WIDTH", "")
    assert load_settings().console.width is None


def test_invalid_level_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UYERIP_LOG__LEVEL", "LOUD")
    with pytest.raises(ValidationError):
        load_settings()


def test_env_example_parses_to_defaults() -> None:
    assert Settings(_env_file=ENV_EXAMPLE) == Settings()


def test_env_example_documents_every_setting() -> None:
    documented = set(
        re.findall(r"^#? ?(UYERIP_[A-Z0-9_]+)=", ENV_EXAMPLE.read_text(), re.MULTILINE)
    )
    settings = {name for name, _ in env_fields()}
    assert settings - documented == set(), "add new settings to .env.example"
    assert documented - settings == set(), "remove stale settings from .env.example"


def test_every_setting_has_a_description() -> None:
    assert [name for name, field in env_fields() if not field.description] == []


@pytest.mark.parametrize("name", ["", ".", "..", "a/b.log", "../x.log", "a\\b.log"])
def test_log_file_name_must_be_a_basename(name: str) -> None:
    with pytest.raises(ValidationError):
        LogSettings(file_name=name)


def test_log_file_name_accepts_basename() -> None:
    assert LogSettings(file_name="app.log").file_name == "app.log"


def test_new_section_defaults() -> None:
    settings = load_settings()
    assert settings.tidal.quality == "LOSSLESS"
    assert settings.downloads.folder == Path.home() / "Music" / "uyerip"
    assert settings.downloads.max_concurrent == 6
    assert settings.naming.track_file == "{tracknumber:02d}. {artist} - {title}"
    assert settings.playlists.layout == "folder"
    assert settings.artist.dedupe_titles is True
    assert settings.artwork.embed_px == 1280
    assert settings.metadata.exclude_tags == []
    assert settings.database.enabled is True
    assert settings.conversion.enabled is False
    assert settings.conversion.codec == "MP3"
    assert settings.conversion.bit_depth is None


def test_resolved_paths(tmp_path: Path) -> None:
    assert TidalSettings().resolved_session_file.name == "tidal-session.json"
    assert DatabaseSettings().resolved_path.name == "uyerip.db"
    assert TidalSettings(session_file=tmp_path / "s.json").resolved_session_file == (
        tmp_path / "s.json"
    )
    assert DatabaseSettings(path=tmp_path / "x.db").resolved_path == tmp_path / "x.db"


def test_credentials_are_masked() -> None:
    tidal = TidalSettings(client_id=SecretStr("abc"), client_secret=SecretStr("shh"))
    assert "abc" not in repr(tidal)
    assert "shh" not in repr(tidal)
    assert tidal.client_secret is not None
    assert tidal.client_secret.get_secret_value() == "shh"


@pytest.mark.parametrize("code", ["us", "USA", "U", "ÜS", "1A"])
def test_bad_country_code(code: str) -> None:
    with pytest.raises(ValidationError):
        TidalSettings(country_code=code)


def test_good_country_code() -> None:
    assert TidalSettings(country_code="DE").country_code == "DE"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("album_folder", "{unknown}"),
        ("album_folder", "{title}"),
        ("track_file", "{album"),
        ("track_file", "}{"),
        ("playlist_folder", "{album}"),
    ],
)
def test_bad_templates(field: str, value: str) -> None:
    with pytest.raises(ValidationError, match="template"):
        NamingSettings.model_validate({field: value})


def test_good_templates() -> None:
    naming = NamingSettings(
        album_folder="{albumartist} ({year}) {album} [{quality}]",
        track_file="{discnumber}-{tracknumber:02d} {title} {{literal}}",
        playlist_folder="{owner} - {playlist}",
    )
    assert naming.playlist_folder == "{owner} - {playlist}"


@pytest.mark.parametrize("size", [0, 100, 2000])
def test_bad_artwork_size(size: int) -> None:
    with pytest.raises(ValidationError):
        ArtworkSettings(embed_px=size)
    with pytest.raises(ValidationError):
        ArtworkSettings(save_px=size)


def test_good_artwork_size() -> None:
    assert ArtworkSettings(embed_px=320, save_px=80).embed_px == 320


@pytest.mark.parametrize("name", ["", "..", "a/b.jpg", "a\\b.jpg"])
def test_artwork_file_name_must_be_a_basename(name: str) -> None:
    with pytest.raises(ValidationError):
        ArtworkSettings(file_name=name)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_name_bytes": 31},
        {"max_name_bytes": 256},
    ],
)
def test_bad_name_bytes(kwargs: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        NamingSettings.model_validate(kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"lossy_bitrate": 31},
        {"lossy_bitrate": 513},
        {"sample_rate": 7999},
        {"bit_depth": 32},
        {"codec": "WAV"},
        {"mode": "move"},
    ],
)
def test_bad_conversion(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ConversionSettings.model_validate(kwargs)


def test_bad_downloads() -> None:
    with pytest.raises(ValidationError):
        DownloadSettings(max_concurrent=0)


def test_exclude_tags_from_json_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UYERIP_METADATA__EXCLUDE_TAGS", '["comment", "lyrics"]')
    assert load_settings().metadata.exclude_tags == ["comment", "lyrics"]


def test_config_file_path_from_environment(tmp_path: Path) -> None:
    assert config_file_path() == tmp_path / "missing-config.toml"


def test_config_file_path_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("UYERIP_CONFIG_FILE")
    assert config_file_path().name == "config.toml"


def test_missing_toml_is_harmless() -> None:
    assert load_settings().log.level == "INFO"


def test_toml_values_are_loaded(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text(
        '[tidal]\nquality = "HIGH"\n\n[conversion]\nenabled = true\nbit_depth = 24\n'
        '\n[metadata]\nexclude_tags = ["x"]\n'
    )
    monkeypatch.setenv("UYERIP_CONFIG_FILE", str(config))

    settings = load_settings()

    assert settings.tidal.quality == "HIGH"
    assert settings.conversion.enabled is True
    assert settings.conversion.bit_depth == 24
    assert settings.metadata.exclude_tags == ["x"]


def test_source_priority(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('[log]\nlevel = "ERROR"\nformat = "json"\nfile_level = "WARNING"\n')
    monkeypatch.setenv("UYERIP_CONFIG_FILE", str(config))
    Path(".env").write_text("UYERIP_LOG__FORMAT=console\nUYERIP_LOG__FILE_LEVEL=CRITICAL\n")
    monkeypatch.setenv("UYERIP_LOG__FILE_LEVEL", "DEBUG")

    settings = load_settings()

    assert settings.log.level == "ERROR"  # TOML beats defaults
    assert settings.log.format == "console"  # .env beats TOML
    assert settings.log.file_level == "DEBUG"  # environment beats .env and TOML
    assert Settings(log=LogSettings(level="WARNING")).log.level == "WARNING"  # init beats all


def test_paths_expand_the_home_directory() -> None:
    home = Path.home()

    assert DownloadSettings(folder=Path("~/x")).folder == home / "x"
    assert TidalSettings(session_file=Path("~/x")).session_file == home / "x"
    assert DatabaseSettings(path=Path("~/x")).path == home / "x"
    assert LogSettings(dir=Path("~/x")).dir == home / "x"


def test_copy_suffix_is_limited_in_bytes() -> None:
    assert ConversionSettings(copy_suffix="é" * 16).copy_suffix == "é" * 16
    with pytest.raises(ValidationError):
        ConversionSettings(copy_suffix="é" * 17)
