import pytest

from uyerip.services.errors import (
    AssetNotReadyError,
    AuthRequiredError,
    DownloadIncompleteError,
    InvalidInputError,
    MediaError,
    NotFoundError,
    NotStreamableError,
    PlaybackDeniedError,
    RunCancelledError,
    ServiceError,
    SpotifyApiError,
    SpotifyAuthRequiredError,
    StorageError,
    TidalApiError,
    ToolMissingError,
)


@pytest.mark.parametrize(
    ("error", "exit_code"),
    [
        (ServiceError, 1),
        (InvalidInputError, 2),
        (DownloadIncompleteError, 3),
        (AuthRequiredError, 4),
        (TidalApiError, 5),
        (ToolMissingError, 6),
        (MediaError, 7),
        (StorageError, 8),
        (RunCancelledError, 130),
        (NotFoundError, 1),
        (NotStreamableError, 1),
        (AssetNotReadyError, 1),
        (PlaybackDeniedError, 9),
        (SpotifyApiError, 10),
        (SpotifyAuthRequiredError, 11),
    ],
)
def test_exit_codes(error: type[ServiceError], exit_code: int) -> None:
    assert issubclass(error, ServiceError)
    assert error.exit_code == exit_code
