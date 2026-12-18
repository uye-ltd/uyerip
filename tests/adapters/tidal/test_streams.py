import base64
import json
import os
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from uyerip.adapters.tidal.crypto import MASTER_KEY, make_decryptor
from uyerip.adapters.tidal.http import TidalApi
from uyerip.adapters.tidal.streams import TidalStreams, codec_extension
from uyerip.services.errors import NotStreamableError, TidalApiError
from uyerip.services.models import Quality

type Load = Callable[[str], dict[str, Any]]
type Handler = Callable[[httpx.Request], httpx.Response]
type MakeApi = Callable[[Handler], TidalApi]


def bts(**fields: object) -> str:
    manifest = {
        "mimeType": "audio/flac",
        "codecs": "flac",
        "encryptionType": "NONE",
        "urls": ["https://cdn.example.test/audio.flac"],
    } | fields
    return base64.b64encode(json.dumps(manifest).encode()).decode()


def respond_with(
    body: dict[str, Any],
    seen: list[httpx.Request] | None = None,
) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, json=body)

    return handler


async def test_unencrypted_flac(make_api: MakeApi, load_fixture: Load) -> None:
    seen: list[httpx.Request] = []
    body = load_fixture("playbackinfo") | {"manifest": bts()}
    streams = TidalStreams(make_api(respond_with(body, seen)))

    stream = await streams.get_stream("90000001", Quality.LOSSLESS)

    params = seen[0].url.params
    assert seen[0].url.path == "/v1/tracks/90000001/playbackinfopostpaywall"
    assert (params["audioquality"], params["playbackmode"], params["assetpresentation"]) == (
        "LOSSLESS",
        "STREAM",
        "FULL",
    )
    assert stream.urls == ("https://cdn.example.test/audio.flac",)
    assert (stream.codec, stream.extension, stream.quality) == ("flac", "flac", Quality.LOSSLESS)
    assert (stream.bit_depth, stream.sample_rate) == (16, 44100)
    assert stream.encryption_key is None
    assert (stream.replay_gain, stream.peak) == (-8.1, 0.98)
    assert (stream.album_replay_gain, stream.album_peak) == (-7.5, 0.999969)


async def test_lower_quality_is_returned_as_granted(make_api: MakeApi, load_fixture: Load) -> None:
    body = load_fixture("playbackinfo") | {
        "audioQuality": "HIGH",
        "bitDepth": None,
        "sampleRate": None,
        "manifest": bts(codecs="mp4a.40.2", encryptionType=None),
    }
    streams = TidalStreams(make_api(respond_with(body)))

    stream = await streams.get_stream("1", Quality.LOSSLESS)

    assert (stream.quality, stream.extension, stream.bit_depth) == (Quality.HIGH, "m4a", None)


async def test_unknown_quality_keeps_requested(make_api: MakeApi, load_fixture: Load) -> None:
    body = load_fixture("playbackinfo") | {"audioQuality": None, "manifest": bts()}

    stream = await TidalStreams(make_api(respond_with(body))).get_stream("1", Quality.HIGH)

    assert stream.quality is Quality.HIGH


async def test_encrypted_manifest_round_trip(make_api: MakeApi, load_fixture: Load) -> None:
    key, nonce, iv = os.urandom(16), os.urandom(8), os.urandom(16)
    cbc = Cipher(algorithms.AES(MASTER_KEY), modes.CBC(iv)).encryptor()
    key_id = base64.b64encode(iv + cbc.update(key + nonce + bytes(8)) + cbc.finalize()).decode()
    audio = os.urandom(1000)
    ctr = Cipher(algorithms.AES(key), modes.CTR(nonce + bytes(8))).encryptor()
    encrypted = ctr.update(audio) + ctr.finalize()
    body = load_fixture("playbackinfo") | {"manifest": bts(encryptionType="OLD_AES", keyId=key_id)}

    stream = await TidalStreams(make_api(respond_with(body))).get_stream("1", Quality.LOSSLESS)

    assert stream.encryption_key == key + nonce
    assert make_decryptor(stream.encryption_key).update(encrypted) == audio


@pytest.mark.parametrize(
    ("manifest_fields", "message"),
    [
        ({"encryptionType": "OLD_AES"}, "without a key ID"),
        ({"encryptionType": "OLD_AES", "keyId": "AAAA"}, "invalid stream key"),
        ({"codecs": "mqa"}, "unsupported codec 'mqa'"),
        (
            {"urls": [], "restrictions": [{"code": "UserNotAllowedInCountry"}]},
            "User not allowed in country",
        ),
        ({"urls": []}, "no stream URL"),
    ],
)
async def test_unstreamable_manifests(
    make_api: MakeApi,
    load_fixture: Load,
    manifest_fields: dict[str, object],
    message: str,
) -> None:
    body = load_fixture("playbackinfo") | {"manifest": bts(**manifest_fields)}

    with pytest.raises(NotStreamableError, match=message):
        await TidalStreams(make_api(respond_with(body))).get_stream("1", Quality.LOSSLESS)


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        (
            {"manifestMimeType": "application/dash+xml", "manifest": "PE1QRD4="},
            "unsupported manifest application/dash",
        ),
        ({"manifest": "%%%"}, "invalid stream manifest"),
        ({"manifest": base64.b64encode(b"[1]").decode()}, "invalid stream manifest"),
    ],
)
async def test_bad_manifests(
    make_api: MakeApi,
    load_fixture: Load,
    fields: dict[str, object],
    message: str,
) -> None:
    body = load_fixture("playbackinfo") | fields

    with pytest.raises(NotStreamableError, match=message):
        await TidalStreams(make_api(respond_with(body))).get_stream("1", Quality.LOSSLESS)


async def test_unexpected_playbackinfo(make_api: MakeApi) -> None:
    with pytest.raises(TidalApiError, match="playbackinfopostpaywall"):
        await TidalStreams(make_api(respond_with({"trackId": 1}))).get_stream("1", Quality.LOW)


@pytest.mark.parametrize(
    ("codec", "extension"),
    [("FLAC", "flac"), ("mp4a.40.2", "m4a"), ("aac", "m4a"), ("alac", "m4a"), ("ec-3", None)],
)
def test_codec_extension(codec: str, extension: str | None) -> None:
    assert codec_extension(codec) == extension
