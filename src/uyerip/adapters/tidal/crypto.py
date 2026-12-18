import base64
import binascii
from typing import Final, Protocol

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

# Tidal's fixed master key for BTS manifest key IDs (from streamrip).
MASTER_KEY: Final = base64.b64decode("UIlTTEMmmLfGowo/UC60x2H45W6MdGgTRfo/umg4754=")

KEY_SIZE: Final = 16
NONCE_SIZE: Final = 8
_IV_SIZE: Final = 16
_BLOCK_SIZE: Final = 16


class StreamDecryptor(Protocol):
    """Incremental decryptor of an encrypted audio stream."""

    def update(self, data: bytes) -> bytes:
        """Decrypt the next chunk."""
        ...

    def finalize(self) -> bytes:
        """Return any remaining bytes; empty for CTR mode."""
        ...


def decrypt_key_id(key_id: str) -> bytes:
    """Decrypt a manifest `keyId` into the AES key followed by the CTR nonce.

    Raises `ValueError` when the key ID is not valid base64 or has the wrong length.
    """
    try:
        token = base64.b64decode(key_id, validate=True)
    except binascii.Error as error:
        raise ValueError("key ID is not valid base64") from error

    iv, encrypted = token[:_IV_SIZE], token[_IV_SIZE:]
    if len(encrypted) < KEY_SIZE + NONCE_SIZE or len(encrypted) % _BLOCK_SIZE:
        raise ValueError("key ID has an unexpected length")

    decryptor = Cipher(algorithms.AES(MASTER_KEY), modes.CBC(iv)).decryptor()
    decrypted = decryptor.update(encrypted) + decryptor.finalize()
    return decrypted[: KEY_SIZE + NONCE_SIZE]


def make_decryptor(encryption_key: bytes) -> StreamDecryptor:
    """Return an AES-CTR decryptor for `StreamInfo.encryption_key` (key followed by nonce)."""
    if len(encryption_key) != KEY_SIZE + NONCE_SIZE:
        raise ValueError("encryption key must be 24 bytes: AES key and CTR nonce")

    key, nonce = encryption_key[:KEY_SIZE], encryption_key[KEY_SIZE:]

    # The 16-byte counter block is the nonce followed by a 64-bit block counter starting at 0.
    counter = nonce + bytes(_BLOCK_SIZE - NONCE_SIZE)
    return Cipher(algorithms.AES(key), modes.CTR(counter)).decryptor()
