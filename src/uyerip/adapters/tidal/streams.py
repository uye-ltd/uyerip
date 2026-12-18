import base64
import binascii
from typing import Final

from pydantic import ValidationError

from uyerip.adapters.tidal.crypto import decrypt_key_id
from uyerip.adapters.tidal.http import TidalApi
from uyerip.adapters.tidal.schemas import (
    BTS_MIME_TYPE,
    BtsManifest,
    PlaybackInfo,
    restriction_reason,
    to_quality,
)
from uyerip.services.errors import NotStreamableError, TidalApiError
from uyerip.services.models import Quality, StreamInfo

_UNENCRYPTED: Final = frozenset({"", "NONE"})


def codec_extension(codec: str) -> str | None:
    """File extension of a manifest codec: `flac` or `m4a`; None when unsupported."""
    codec = codec.strip().lower()
    if codec == "flac":
        return "flac"
    if codec.startswith(("mp4a", "aac", "alac")):
        return "m4a"
    return None


class TidalStreams:
    """`StreamProvider` backed by `playbackinfopostpaywall` and BTS manifests."""

    def __init__(self, api: TidalApi) -> None:
        self._api = api

    async def get_stream(self, track_id: str, quality: Quality) -> StreamInfo:
        """Return the stream Tidal grants for `quality`; it may be lower than requested."""
        path = f"tracks/{track_id}/playbackinfopostpaywall"
        params = {
            "audioquality": quality.value,
            "playbackmode": "STREAM",
            "assetpresentation": "FULL",
        }
        data = await self._api.get(path, params)
        try:
            info = PlaybackInfo.model_validate(data)
        except ValidationError as error:
            raise TidalApiError(f"Unexpected Tidal response for {path}: {error}") from error

        manifest = _decode_manifest(info)
        if not manifest.urls:
            if manifest.restrictions:
                raise NotStreamableError(restriction_reason(manifest.restrictions[0].code))
            raise NotStreamableError("Tidal returned no stream URL")

        extension = codec_extension(manifest.codecs)
        if extension is None:
            raise NotStreamableError(f"unsupported codec {manifest.codecs!r}")

        return StreamInfo(
            urls=tuple(manifest.urls),
            codec=manifest.codecs.lower(),
            extension=extension,
            quality=to_quality(info.audio_quality) or quality,
            bit_depth=info.bit_depth,
            sample_rate=info.sample_rate,
            encryption_key=_encryption_key(manifest),
            replay_gain=info.track_replay_gain,
            peak=info.track_peak_amplitude,
            album_replay_gain=info.album_replay_gain,
            album_peak=info.album_peak_amplitude,
        )


def _decode_manifest(info: PlaybackInfo) -> BtsManifest:
    if info.manifest_mime_type != BTS_MIME_TYPE:
        raise NotStreamableError(f"unsupported manifest {info.manifest_mime_type}")
    try:
        raw = base64.b64decode(info.manifest, validate=True)
        return BtsManifest.model_validate_json(raw)
    except (binascii.Error, ValidationError) as error:
        raise NotStreamableError("invalid stream manifest") from error


def _encryption_key(manifest: BtsManifest) -> bytes | None:
    if (manifest.encryption_type or "").upper() in _UNENCRYPTED:
        return None
    if not manifest.key_id:
        raise NotStreamableError("encrypted stream without a key ID")
    try:
        return decrypt_key_id(manifest.key_id)
    except ValueError as error:
        raise NotStreamableError(f"invalid stream key: {error}") from error
