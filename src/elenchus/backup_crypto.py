"""
backup_crypto.py — encrypt a backup archive so it can leave the machine.

A backup holds everything: accounts, the identifier register, every
dialectic. `backup.py` writes it as a tar.gz; this module turns that
file into one that is useless without a key, so it can be copied to
storage the machine doesn't control (`ELENCHUS_BACKUP_COPY_DIR`).

The key is `ELENCHUS_BACKUP_KEY`: any long random string (for example
`openssl rand -base64 36`), set once in the server's env file **and
kept somewhere other than the server** — a backup that can only be
decrypted with a key that died with the machine is not a backup. It is
deliberately a different secret from `ELENCHUS_SECRET_KEY` (which
encrypts the LLM API key at rest): the two have different custody, and
rotating one must not strand the other's ciphertext.

File format (version 1), so an archive can be decrypted without this
package by anyone holding the key and these forty lines:

    header, 36 bytes
        0..7    magic      b"ELNCHBK" + version byte 0x01
        8       KDF id     1 = scrypt
        9       scrypt log2(N)
        10      scrypt r
        11      scrypt p
        12      log2(chunk size in bytes)
        13..28  salt       16 random bytes
        29..35  nonce prefix, 7 random bytes
    body
        the plaintext cut into chunks of `chunk size` bytes (the last
        one shorter, possibly empty); each chunk is AES-256-GCM
        ciphertext followed by its 16-byte tag

    key    = scrypt(password = the key string as UTF-8, salt, N, r, p,
                    32 bytes)
    nonce  = prefix (7) || chunk counter (4, big-endian) || last (1)
             where `last` is 1 for the final chunk and 0 otherwise
    AAD    = the 36 header bytes, on every chunk

This is the STREAM construction (Hoang, Reyhanitabar, Rogaway, Vizár
2015) that `age` and Tink use: the counter makes chunks impossible to
reorder or drop, the `last` flag makes truncation detectable, and the
header as associated data means a changed parameter fails the first
tag. Each file derives its own key from a fresh salt, so a nonce is
never reused under a key. Memory use is one chunk, whatever the size
of the archive.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import secrets
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import secretbox

logger = logging.getLogger(__name__)

KEY_ENV = "ELENCHUS_BACKUP_KEY"
# Short enough to be a mistake (a pasted word, a truncated line), long
# enough that a deliberate key passes: `openssl rand -base64 36` is 48.
MIN_KEY_CHARS = 20

ENC_SUFFIX = ".enc"

MAGIC = b"ELNCHBK\x01"
HEADER_LEN = 36
KDF_SCRYPT = 1
# 2**15 × r=8 costs about 32 MiB and a tenth of a second per file —
# nothing for one backup a day, a real cost for someone guessing keys.
SCRYPT_LOG2_N = 15
SCRYPT_R = 8
SCRYPT_P = 1
CHUNK_LOG2 = 16  # 64 KiB
TAG_LEN = 16

# What a header may ask of whoever decrypts it. A file is untrusted
# input: without bounds, a forged header could demand gigabytes.
_MAX_LOG2_N = 20
_MAX_R = 16
_MAX_P = 4
_MIN_CHUNK_LOG2 = 10
_MAX_CHUNK_LOG2 = 24


class BackupKeyError(RuntimeError):
    """`ELENCHUS_BACKUP_KEY` is set but can't be used (too short)."""


class BackupDecryptError(RuntimeError):
    """The file isn't an Elenchus backup, the key is wrong, or the file
    was damaged or cut short. The message says which, as far as can be
    told; a wrong key and a changed byte look the same by design."""


def check_key(secret: str) -> str:
    """Return the key stripped of surrounding whitespace, or raise."""
    secret = (secret or "").strip()
    if secretbox.looks_unexpanded(secret):
        raise BackupKeyError(
            "The backup key is the text of a command, not its output: the env "
            "file is not a shell script, so the command was never run. Run "
            "`openssl rand -base64 36` and put the result itself in the file."
        )
    if len(secret) < MIN_KEY_CHARS:
        raise BackupKeyError(
            f"The backup key is {len(secret)} characters long; it must be at least "
            f"{MIN_KEY_CHARS}. Generate one with `openssl rand -base64 36`."
        )
    return secret


def key_from_env() -> str | None:
    """The configured backup key, None when there isn't one. Raises
    `BackupKeyError` for a key that is set but too short: writing an
    unencrypted backup because the key was mistyped would be the wrong
    way to fail."""
    raw = os.environ.get(KEY_ENV, "")
    if not raw.strip():
        return None
    try:
        return check_key(raw)
    except BackupKeyError as e:
        raise BackupKeyError(f"{KEY_ENV}: {e}") from None


def key_status() -> dict:
    """For the System tab: is there a usable key (never the key)."""
    try:
        return {"configured": key_from_env() is not None, "problem": None}
    except BackupKeyError as e:
        return {"configured": False, "problem": str(e)}


def _derive(secret: str, salt: bytes, log2_n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        secret.encode("utf-8"),
        salt=salt,
        n=1 << log2_n,
        r=r,
        p=p,
        dklen=32,
        maxmem=(1 << log2_n) * r * 128 * 2 + (1 << 20),
    )


def _nonce(prefix: bytes, counter: int, last: bool) -> bytes:
    return prefix + counter.to_bytes(4, "big") + (b"\x01" if last else b"\x00")


def encrypt_stream(src: BinaryIO, dst: BinaryIO, secret: str) -> None:
    """Read plaintext from `src`, write the encrypted file to `dst`."""
    secret = check_key(secret)
    salt = secrets.token_bytes(16)
    prefix = secrets.token_bytes(7)
    header = (
        MAGIC + bytes([KDF_SCRYPT, SCRYPT_LOG2_N, SCRYPT_R, SCRYPT_P, CHUNK_LOG2]) + salt + prefix
    )
    assert len(header) == HEADER_LEN
    aead = AESGCM(_derive(secret, salt, SCRYPT_LOG2_N, SCRYPT_R, SCRYPT_P))
    chunk = 1 << CHUNK_LOG2
    dst.write(header)
    counter = 0
    buf = src.read(chunk)
    while True:
        nxt = src.read(chunk)
        last = len(nxt) == 0
        dst.write(aead.encrypt(_nonce(prefix, counter, last), buf, header))
        if last:
            return
        buf = nxt
        counter += 1


def decrypt_stream(src: BinaryIO, dst: BinaryIO, secret: str) -> None:
    """Read an encrypted file from `src`, write the plaintext to `dst`.
    Raises `BackupDecryptError`; what was written to `dst` before the
    error is authentic as far as it goes but incomplete — callers that
    write a file should use `decrypt_file`, which discards it."""
    secret = check_key(secret)
    header = src.read(HEADER_LEN)
    if len(header) < HEADER_LEN or header[:7] != MAGIC[:7]:
        raise BackupDecryptError("This is not an encrypted Elenchus backup.")
    if header[7] != MAGIC[7]:
        raise BackupDecryptError(
            f"This backup uses format version {header[7]}, which this release cannot read."
        )
    kdf, log2_n, r, p, chunk_log2 = header[8:13]
    if (
        kdf != KDF_SCRYPT
        or not 1 <= log2_n <= _MAX_LOG2_N
        or not 1 <= r <= _MAX_R
        or not 1 <= p <= _MAX_P
        or not _MIN_CHUNK_LOG2 <= chunk_log2 <= _MAX_CHUNK_LOG2
    ):
        raise BackupDecryptError("The backup's header is damaged.")
    salt, prefix = header[13:29], header[29:36]
    aead = AESGCM(_derive(secret, salt, log2_n, r, p))
    sealed = (1 << chunk_log2) + TAG_LEN
    counter = 0
    buf = src.read(sealed)
    if len(buf) < TAG_LEN:
        raise BackupDecryptError("The backup is cut short: it has a header and nothing else.")
    while True:
        nxt = src.read(sealed)
        last = len(nxt) == 0
        try:
            dst.write(aead.decrypt(_nonce(prefix, counter, last), buf, header))
        except InvalidTag:
            if counter == 0:
                raise BackupDecryptError(
                    "The backup could not be decrypted: the key is wrong, or the file is damaged."
                ) from None
            raise BackupDecryptError(
                "The backup is damaged or cut short "
                f"(the key is right; chunk {counter + 1} failed its check)."
            ) from None
        if last:
            return
        buf = nxt
        counter += 1


def is_encrypted(path: str) -> bool:
    """True when the file begins with this format's magic bytes."""
    try:
        with open(path, "rb") as f:
            return f.read(7) == MAGIC[:7]
    except OSError:
        return False


def _through_part(src_path: str, dst_path: str, secret: str, fn) -> None:
    part = dst_path + ".part"
    try:
        with open(src_path, "rb") as src, open(part, "wb") as dst:
            fn(src, dst, secret)
            dst.flush()
            os.fsync(dst.fileno())
        os.replace(part, dst_path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(part)
        raise


def encrypt_file(src_path: str, dst_path: str, secret: str) -> None:
    """Encrypt `src_path` to `dst_path`. The destination appears only
    once it is complete (written as `.part`, then renamed)."""
    _through_part(src_path, dst_path, secret, encrypt_stream)


def decrypt_file(src_path: str, dst_path: str, secret: str) -> None:
    """Decrypt `src_path` to `dst_path`. Nothing is left at the
    destination unless every chunk passed its check."""
    _through_part(src_path, dst_path, secret, decrypt_stream)
