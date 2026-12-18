import base64
import os

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from uyerip.adapters.tidal.crypto import MASTER_KEY, decrypt_key_id, make_decryptor


def make_key_id(key: bytes, nonce: bytes) -> str:
    iv = os.urandom(16)
    plain = key + nonce + bytes(8)
    encryptor = Cipher(algorithms.AES(MASTER_KEY), modes.CBC(iv)).encryptor()
    return base64.b64encode(iv + encryptor.update(plain) + encryptor.finalize()).decode()


def encrypt(key: bytes, nonce: bytes, data: bytes) -> bytes:
    encryptor = Cipher(algorithms.AES(key), modes.CTR(nonce + bytes(8))).encryptor()
    return encryptor.update(data) + encryptor.finalize()


def test_key_id_round_trip_and_chunked_decryption() -> None:
    key, nonce = os.urandom(16), os.urandom(8)
    audio = os.urandom(5000)
    encrypted = encrypt(key, nonce, audio)

    material = decrypt_key_id(make_key_id(key, nonce))
    decryptor = make_decryptor(material)
    chunks = [encrypted[i : i + 777] for i in range(0, len(encrypted), 777)]

    assert material == key + nonce
    assert b"".join(decryptor.update(chunk) for chunk in chunks) + decryptor.finalize() == audio


@pytest.mark.parametrize(
    ("key_id", "message"),
    [
        ("not base64!", "base64"),
        (base64.b64encode(bytes(20)).decode(), "length"),
        (base64.b64encode(bytes(16 + 33)).decode(), "length"),
    ],
)
def test_invalid_key_id(key_id: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        decrypt_key_id(key_id)


def test_decryptor_requires_24_bytes() -> None:
    with pytest.raises(ValueError, match="24 bytes"):
        make_decryptor(bytes(16))
