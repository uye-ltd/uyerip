import os
import re
from collections.abc import Iterator
from pathlib import Path
from string import Formatter
from typing import Annotated, Literal, get_origin

from platformdirs import user_config_path, user_data_path, user_log_path
from pydantic import AfterValidator, BaseModel, Field, SecretStr, field_validator
from pydantic.fields import FieldInfo
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

type LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
type UserPath = Annotated[Path, AfterValidator(Path.expanduser)]

CONFIG_FILE_VARIABLE = "UYERIP_CONFIG_FILE"
ARTWORK_SIZES = (80, 160, 320, 640, 1280)

ALBUM_FIELDS = frozenset(
    {
        "albumartist",
        "album",
        "year",
        "date",
        "quality",
        "bit_depth",
        "sample_rate",
        "album_id",
        "explicit",
    }
)
TRACK_FIELDS = ALBUM_FIELDS | {
    "title",
    "artist",
    "tracknumber",
    "discnumber",
    "tracktotal",
    "disctotal",
    "isrc",
    "track_id",
    "version",
    "composer",
}
PLAYLIST_FIELDS = frozenset({"playlist", "playlist_id", "owner"})


def validate_template(template: str, allowed: frozenset[str]) -> str:
    """Reject malformed templates and unknown field names."""
    try:
        parsed = list(Formatter().parse(template))
    except ValueError as error:
        raise ValueError(f"Malformed name template {template!r}: {error}") from error

    for _, field_name, _, _ in parsed:
        if field_name is None:
            continue
        if field_name not in allowed:
            raise ValueError(
                f"Unknown field {field_name!r} in name template {template!r}; "
                f"allowed: {', '.join(sorted(allowed))}"
            )
    return template


class ConsoleSettings(BaseModel):
    """Rich console output."""

    width: int | None = Field(
        default=None, ge=1, description="Fixed width; terminal width if unset"
    )
    height: int | None = Field(
        default=None, ge=1, description="Fixed height; terminal height if unset"
    )
    color_system: Literal["auto", "standard", "256", "truecolor", "windows"] = Field(
        default="auto", description="Color system; `auto` detects terminal support"
    )
    no_color: bool = Field(default=False, description="Disable all color output")
    force_terminal: bool | None = Field(
        default=None, description="Force terminal control codes; detected automatically if unset"
    )
    quiet: bool = Field(default=False, description="Suppress all console output")
    soft_wrap: bool = Field(default=False, description="Disable word wrapping")
    markup: bool = Field(default=True, description="Render Rich console markup")
    emoji: bool = Field(default=True, description="Render `:emoji:` codes")
    highlight: bool = Field(default=True, description="Highlight numbers, strings, and paths")
    tab_size: int = Field(default=8, ge=1, description="Spaces per tab character")


class LogSettings(BaseModel):
    """Console and rotating file logging."""

    level: LogLevel = Field(default="INFO", description="Root log level")
    console_level: LogLevel = Field(default="DEBUG", description="Minimum level printed to stderr")
    file_level: LogLevel = Field(default="INFO", description="Minimum level written to the file")
    format: Literal["console", "json"] = Field(
        default="console", description="Console log renderer; file logs are always JSON"
    )
    dir: UserPath | None = Field(
        default=None, description="Log directory; the platform user log directory if unset"
    )
    file_name: str = Field(
        default="uyerip.log", description="Log file basename without directory separators"
    )
    file_max_bytes: int = Field(
        default=4 * 1024 * 1024, ge=0, description="File size that triggers rotation"
    )
    download_retention_days: int = Field(
        default=30, ge=1, description="Days to retain download reports"
    )
    file_backup_count: int = Field(default=5, ge=0, description="Rotated files to keep")

    @field_validator("file_name")
    @classmethod
    def _require_basename(cls, value: str) -> str:
        """Keep the log file inside the configured directory."""
        if value in {"", ".", ".."} or "/" in value or "\\" in value:
            raise ValueError("Log file name must be a basename")
        return value

    @property
    def resolved_dir(self) -> Path:
        """Select the explicit log directory or the platform default."""
        return self.dir if self.dir is not None else user_log_path("uyerip")


class TidalSettings(BaseModel):
    """Tidal account and stream quality."""

    quality: Literal["LOW", "HIGH", "LOSSLESS"] = Field(
        default="LOSSLESS", description="Requested stream quality"
    )
    session_file: UserPath | None = Field(
        default=None, description="Session token file; the platform user data directory if unset"
    )
    client_id: SecretStr | None = Field(
        default=None, description="Override of the built-in device-flow client ID"
    )
    client_secret: SecretStr | None = Field(
        default=None, description="Override of the built-in device-flow client secret"
    )
    country_code: str | None = Field(
        default=None,
        pattern=r"^[A-Z]{2}$",
        description="Two-letter uppercase country code; taken from the account if unset",
    )

    @property
    def resolved_session_file(self) -> Path:
        """Select the explicit session file or the platform default."""
        if self.session_file is not None:
            return self.session_file
        return user_data_path("uyerip") / "tidal-session.json"


class SpotifySettings(BaseModel):
    """Spotify app credentials and matching of Spotify references."""

    client_id: SecretStr | None = Field(
        default=None,
        description="Client ID of your Spotify app; needed for Spotify references and login",
    )
    client_secret: SecretStr | None = Field(
        default=None,
        description="Client secret of your Spotify app; reads catalog data without a login",
    )
    session_file: UserPath | None = Field(
        default=None, description="Session token file; the platform user data directory if unset"
    )
    match_by_title: bool = Field(
        default=False, description="Search Tidal by title when no ISRC or UPC matches"
    )
    callback_port: int = Field(
        default=8888, ge=1, le=65535, description="Local port of the login redirect URI"
    )

    @property
    def resolved_session_file(self) -> Path:
        """Select the explicit session file or the platform default."""
        if self.session_file is not None:
            return self.session_file
        return user_data_path("uyerip") / "spotify-session.json"


class DownloadSettings(BaseModel):
    """Download location, concurrency, and network behavior."""

    folder: UserPath = Field(
        default_factory=lambda: Path.home() / "Music" / "uyerip",
        description="Root download directory",
    )
    max_concurrent: int = Field(default=6, ge=1, description="Maximum parallel track downloads")
    requests_per_minute: int = Field(default=120, ge=1, description="API request rate limit")
    connect_timeout: float = Field(default=10.0, gt=0, description="Connect timeout in seconds")
    read_timeout: float = Field(default=30.0, gt=0, description="Read timeout in seconds")
    max_retries: int = Field(default=5, ge=0, description="Retries per failed request")
    verify_existing: bool = Field(
        default=True, description="Decode existing files with ffmpeg before skipping them"
    )
    disc_subdirectories: bool = Field(
        default=True, description="Put multi-disc albums into per-disc subdirectories"
    )
    singles_in_album_folder: bool = Field(
        default=False, description="Place singles into their own album folder"
    )


class NamingSettings(BaseModel):
    """File and folder name templates."""

    album_folder: str = Field(
        default="{albumartist} - {year} - {album}", description="Album folder template"
    )
    track_file: str = Field(
        default="{tracknumber:02d}. {artist} - {title}", description="Track file name template"
    )
    playlist_folder: str = Field(default="{playlist}", description="Playlist folder template")
    ascii_only: bool = Field(
        default=False, description="Strip accents from names and drop other non-ASCII characters"
    )
    max_name_bytes: int = Field(
        default=200, ge=32, le=255, description="Maximum UTF-8 bytes in one path component"
    )

    @field_validator("album_folder")
    @classmethod
    def _check_album_folder(cls, value: str) -> str:
        """Validate album template fields."""
        return validate_template(value, ALBUM_FIELDS)

    @field_validator("track_file")
    @classmethod
    def _check_track_file(cls, value: str) -> str:
        """Validate track template fields."""
        return validate_template(value, TRACK_FIELDS)

    @field_validator("playlist_folder")
    @classmethod
    def _check_playlist_folder(cls, value: str) -> str:
        """Validate playlist template fields."""
        return validate_template(value, PLAYLIST_FIELDS)


LAYOUT_FIELDS = TRACK_FIELDS | PLAYLIST_FIELDS | {"ext", "codec", "sequence", "playlist_position"}
LAYOUT_CONDITIONS = frozenset(
    {"source", "release_type", "playlist_layout", "multi_disc", "quality", "ext", "codec"}
)
_SEQUENCE_PREFIX = re.compile(r"^\{sequence(?::0?[1-9][0-9]*d)?\}(?=[ ._\-])")


def _validate_layout_path(template: str) -> str:
    parts = template.split("/")
    if any(
        part in {"", ".", ".."} or "\\" in part or ":" in part.split("{", 1)[0] for part in parts
    ):
        raise ValueError(f"Invalid relative path template: {template!r}")
    for part in parts:
        validate_template(part, LAYOUT_FIELDS)
    if "{sequence" in template and (
        "{sequence" in "/".join(parts[:-1])
        or _SEQUENCE_PREFIX.match(parts[-1]) is None
        or parts[-1].count("{sequence") > 1
    ):
        raise ValueError("sequence must start the file name and be followed by a separator")
    return template


type LayoutPath = Annotated[str, AfterValidator(_validate_layout_path)]


class LayoutRuleSettings(BaseModel):
    """Select a path template by matching download properties."""

    track: LayoutPath = Field(description="Relative audio path template without the extension")
    when: dict[str, str | bool] = Field(
        default_factory=dict, description="Required property values"
    )

    @field_validator("when")
    @classmethod
    def _validate_conditions(cls, when: dict[str, str | bool]) -> dict[str, str | bool]:
        for key, value in when.items():
            if key not in LAYOUT_CONDITIONS or (key == "multi_disc") != isinstance(value, bool):
                raise ValueError(f"Invalid layout condition: {key}={value!r}")
        return when


class LayoutSettings(BaseModel):
    """Path templates and ordering for single releases."""

    track: LayoutPath | None = Field(
        default=None, description="Default relative audio path template"
    )
    rules: list[LayoutRuleSettings] = Field(
        default_factory=list, description="First matching path rule; a JSON list in the environment"
    )
    singles_numbering: Literal["append", "chronological"] = Field(
        default="append", description="Number new singles or reorder the folder chronologically"
    )


class PlaylistSettings(BaseModel):
    """Playlist download layout."""

    layout: Literal["folder", "library"] = Field(
        default="folder",
        description="`folder` keeps tracks in the playlist folder; `library` in album folders",
    )
    album_as_playlist: bool = Field(
        default=True, description="Tag the album as the playlist name (folder layout)"
    )
    renumber: bool = Field(
        default=True, description="Number tracks by playlist position (folder layout)"
    )


class ArtistSettings(BaseModel):
    """Artist discography filters."""

    include_eps_singles: bool = Field(default=True, description="Include EPs and singles")
    main_artist_only: bool = Field(
        default=False, description="Skip albums where the artist only appears as a guest"
    )
    dedupe_titles: bool = Field(
        default=True, description="Keep one release when several share a title"
    )


def _check_artwork_size(value: int) -> int:
    """Accept only sizes Tidal serves."""
    if value not in ARTWORK_SIZES:
        raise ValueError(f"Artwork size must be one of {', '.join(map(str, ARTWORK_SIZES))}")
    return value


class ArtworkSettings(BaseModel):
    """Cover art embedding and saving."""

    embed: bool = Field(default=True, description="Embed cover art in tracks")
    embed_px: int = Field(
        default=1280, description="Embedded cover size in pixels: 80, 160, 320, 640, or 1280"
    )
    save: bool = Field(
        default=True, description="Save a separate JPEG in the built-in release folder"
    )
    save_px: int = Field(
        default=1280, description="Saved cover size in pixels: 80, 160, 320, 640, or 1280"
    )
    file_name: str = Field(
        default="cover.jpg", description="Saved cover basename without directory separators"
    )

    @field_validator("embed_px", "save_px")
    @classmethod
    def _require_size(cls, value: int) -> int:
        """Restrict sizes to those Tidal serves."""
        return _check_artwork_size(value)

    @field_validator("file_name")
    @classmethod
    def _require_basename(cls, value: str) -> str:
        """Keep the cover inside the album directory."""
        if value in {"", ".", ".."} or "/" in value or "\\" in value:
            raise ValueError("Cover file name must be a basename")
        return value


class MetadataSettings(BaseModel):
    """Embedded track tags."""

    embed_lyrics: bool = Field(default=True, description="Embed lyrics in the LYRICS tag")
    credits: bool = Field(default=True, description="Write composer, lyricist, and producer tags")
    replaygain: bool = Field(default=True, description="Write ReplayGain tags")
    exclude_tags: list[str] = Field(
        default_factory=list, description="Tag names never written; a JSON list in the environment"
    )


class ConversionSettings(BaseModel):
    """ffmpeg executable configuration."""

    ffmpeg_path: str = Field(default="ffmpeg", description="ffmpeg executable")


def config_file_path() -> Path:
    """Select the TOML file from UYERIP_CONFIG_FILE or the platform default."""
    override = os.environ.get(CONFIG_FILE_VARIABLE)
    if override:
        return Path(override).expanduser()
    return user_config_path("uyerip") / "config.toml"


class Settings(BaseSettings):
    """Load application settings from UYERIP_* variables, .env, and a TOML file."""

    model_config = SettingsConfigDict(
        env_prefix="UYERIP_",
        env_file=".env",
        env_nested_delimiter="__",
        env_ignore_empty=True,
        extra="ignore",
    )

    console: ConsoleSettings = Field(default_factory=ConsoleSettings)
    log: LogSettings = Field(default_factory=LogSettings)
    tidal: TidalSettings = Field(default_factory=TidalSettings)
    spotify: SpotifySettings = Field(default_factory=SpotifySettings)
    downloads: DownloadSettings = Field(default_factory=DownloadSettings)
    naming: NamingSettings = Field(default_factory=NamingSettings)
    layout: LayoutSettings = Field(default_factory=LayoutSettings)
    playlists: PlaylistSettings = Field(default_factory=PlaylistSettings)
    artist: ArtistSettings = Field(default_factory=ArtistSettings)
    artwork: ArtworkSettings = Field(default_factory=ArtworkSettings)
    metadata: MetadataSettings = Field(default_factory=MetadataSettings)
    conversion: ConversionSettings = Field(default_factory=ConversionSettings)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Order sources: init, environment, .env, TOML file."""
        toml_settings = TomlConfigSettingsSource(settings_cls, toml_file=config_file_path())
        return (init_settings, env_settings, dotenv_settings, toml_settings, file_secret_settings)


def nested_model(field: FieldInfo) -> type[BaseModel] | None:
    """Return the settings model of a nested section, if the field is one."""
    if get_origin(field.annotation) is list:
        return None
    for candidate in getattr(field.annotation, "__args__", (field.annotation,)):
        if isinstance(candidate, type) and issubclass(candidate, BaseModel):
            return candidate
    return None


def env_fields(
    model: type[BaseModel] = Settings, prefix: str = "UYERIP_"
) -> Iterator[tuple[str, FieldInfo]]:
    """Yield every leaf setting with its environment variable name."""
    for name, field in model.model_fields.items():
        variable = f"{prefix}{name.upper()}"
        section = nested_model(field)
        if section is None:
            yield variable, field
        else:
            yield from env_fields(section, f"{variable}__")


def load_settings() -> Settings:
    """Load settings from the environment, .env, and the TOML file."""
    return Settings()
