from typing import ClassVar, Final

LOGIN_HINT: Final = "run 'uyerip auth login' or 'uyerip auth import-desktop'"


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
    """The download history database cannot be opened or is incompatible."""

    exit_code = 8
