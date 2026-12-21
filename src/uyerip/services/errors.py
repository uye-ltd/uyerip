from typing import ClassVar, Final

LOGIN_HINT: Final = "run 'uyerip auth login' or 'uyerip auth import-desktop'"
SPOTIFY_LOGIN_HINT: Final = "run 'uyerip spotify login'"
SPOTIFY_SETUP_HINT: Final = "set UYERIP_SPOTIFY__CLIENT_ID and UYERIP_SPOTIFY__CLIENT_SECRET"


def error_kind(error: BaseException) -> str:
    """Return the stable error kind used in outcomes."""
    return "OSError" if isinstance(error, OSError) else type(error).__name__


class ServiceError(Exception):
    """Base class for expected use-case failures reported by the CLI."""

    exit_code: ClassVar[int] = 1


class InvalidInputError(ServiceError):
    """The input cannot be processed."""

    # Matches Click's exit code for usage errors.
    exit_code = 2


class DownloadIncompleteError(ServiceError):
    """Some tracks of a run failed; the others completed."""

    exit_code = 3


class AuthRequiredError(ServiceError):
    """No valid Tidal session: log in again."""

    exit_code = 4


class TidalApiError(ServiceError):
    """The Tidal API failed after retries or returned an unexpected response."""

    exit_code = 5


class SpotifyApiError(ServiceError):
    """The Spotify API failed or returned an unexpected or incomplete response."""

    exit_code = 10


class SpotifyAuthRequiredError(SpotifyApiError):
    """Spotify is not configured or needs a new login; recorded as a failed item."""

    exit_code = 11


class ToolMissingError(ServiceError):
    """An external program, such as ffmpeg, is not installed."""

    exit_code = 6


class RunCancelledError(ServiceError):
    """The user cancelled the operation."""

    # Matches the shell convention for SIGINT.
    exit_code = 130


class NotFoundError(ServiceError):
    """An item does not exist; recorded as a failed track, the run continues."""


class NotStreamableError(ServiceError):
    """A track has no stream at any allowed quality; recorded as a failed track."""


class AssetNotReadyError(NotStreamableError):
    """Tidal reports a stream as not ready at one quality; lower qualities are still tried."""


class PlaybackDeniedError(AuthRequiredError):
    """The session's OAuth client is not allowed to play streams; aborts the run."""

    exit_code = 9


class MediaError(ServiceError):
    """An audio file cannot be tagged or converted."""

    exit_code = 7


class StorageError(ServiceError):
    """Local download storage cannot be read, written or recovered."""

    exit_code = 8


class JournalError(StorageError):
    """The operational download journal cannot be written."""
