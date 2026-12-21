from datetime import date
from pathlib import Path

from tests.services.fakes import NOW
from uyerip.services.models import AlbumType, MediaIdentity, MediaRole, Quality
from uyerip.services.numbering import renames


def test_chronological_renumber_preserves_formats_and_unmanaged_names() -> None:
    unmanaged = Path("01. unmanaged.flac")
    later = Path("02. Later.flac")
    earlier = Path("03. Earlier.flac")
    earlier_mp3 = earlier.with_suffix(".mp3")
    paths = (unmanaged, later, earlier, earlier_mp3)
    later_identity = MediaIdentity(
        "2",
        "12",
        AlbumType.SINGLE,
        date(2020, 1, 1),
        "track",
        NOW,
        Quality.LOSSLESS,
        MediaRole.ORIGINAL,
        numbered=True,
    )
    earlier_identity = MediaIdentity(
        "1",
        "11",
        AlbumType.SINGLE,
        date(2019, 1, 1),
        "track",
        NOW,
        Quality.LOSSLESS,
        MediaRole.ORIGINAL,
        numbered=True,
    )
    identities = {later: later_identity, earlier: earlier_identity, earlier_mp3: earlier_identity}

    moves = renames(paths, identities.get)

    assert moves == {
        later: Path("03. Later.flac"),
        earlier: Path("02. Earlier.flac"),
        earlier_mp3: Path("02. Earlier.mp3"),
    }
