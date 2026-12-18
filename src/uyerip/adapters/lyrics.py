from pathlib import Path

from uyerip.adapters.files import atomic_write_bytes
from uyerip.services.models import Lyrics


def write_lrc(path: Path, lyrics: Lyrics | None) -> bool:
    """Write the synced lyrics to `path` atomically; return False when there are none."""
    if lyrics is None or not lyrics.synced or not lyrics.synced.strip():
        return False
    text = lyrics.synced.rstrip() + "\n"
    atomic_write_bytes(path, text.encode("utf-8"))
    return True
