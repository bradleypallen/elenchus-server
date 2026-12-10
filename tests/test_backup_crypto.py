"""Tests for backup_crypto.py — the encrypted archive format.

What the format promises: a file that opens only with its key, and
that says so — never silently — when a byte was changed, a chunk was
moved or dropped, or the end was cut off.
"""

import io
import os

import pytest

from elenchus import backup_crypto as bc

KEY = "a-long-enough-backup-key-for-tests"
CHUNK = 1 << bc.CHUNK_LOG2
SEALED = CHUNK + bc.TAG_LEN


@pytest.fixture(autouse=True)
def _cheap_kdf(monkeypatch):
    # The real cost (2**15) is a tenth of a second a file; the format
    # records the cost it was written with, so reading is unaffected.
    monkeypatch.setattr(bc, "SCRYPT_LOG2_N", 10)


def _enc(data: bytes, key: str = KEY) -> bytes:
    out = io.BytesIO()
    bc.encrypt_stream(io.BytesIO(data), out, key)
    return out.getvalue()


def _dec(blob: bytes, key: str = KEY) -> bytes:
    out = io.BytesIO()
    bc.decrypt_stream(io.BytesIO(blob), out, key)
    return out.getvalue()


class TestRoundTrip:
    @pytest.mark.parametrize(
        "size", [0, 1, CHUNK - 1, CHUNK, CHUNK + 1, 3 * CHUNK, 3 * CHUNK + 17]
    )
    def test_any_length_comes_back(self, size):
        data = os.urandom(size)
        blob = _enc(data)
        assert _dec(blob) == data
        chunks = max(1, -(-size // CHUNK))
        assert len(blob) == bc.HEADER_LEN + size + chunks * bc.TAG_LEN

    def test_ciphertext_does_not_contain_the_plaintext(self):
        data = b"participant P07 wrote this sentence " * 50
        assert b"participant P07" not in _enc(data)

    def test_two_encryptions_of_one_file_differ(self):
        data = b"same bytes" * 100
        assert _enc(data) != _enc(data)

    def test_the_real_cost_is_what_a_file_is_written_with(self, monkeypatch):
        monkeypatch.setattr(bc, "SCRYPT_LOG2_N", 15)
        blob = _enc(b"x")
        assert blob[9] == 15 and _dec(blob) == b"x"

    def test_whitespace_around_the_key_is_not_part_of_it(self):
        assert _dec(_enc(b"data", KEY + "\n"), "  " + KEY) == b"data"


class TestRefusals:
    def test_wrong_key(self):
        with pytest.raises(bc.BackupDecryptError, match="key is wrong"):
            _dec(_enc(b"secret"), "another-long-enough-backup-key")

    def test_a_changed_byte_anywhere(self):
        blob = _enc(os.urandom(2 * CHUNK + 5))
        for at in (bc.HEADER_LEN + 3, bc.HEADER_LEN + SEALED + 9, len(blob) - 1):
            bad = bytearray(blob)
            bad[at] ^= 0x01
            with pytest.raises(bc.BackupDecryptError):
                _dec(bytes(bad))

    def test_a_changed_header_parameter(self):
        blob = bytearray(_enc(b"data"))
        blob[20] ^= 0x01  # inside the salt
        with pytest.raises(bc.BackupDecryptError):
            _dec(bytes(blob))

    def test_cut_short_at_a_chunk_boundary(self):
        blob = _enc(os.urandom(3 * CHUNK))
        with pytest.raises(bc.BackupDecryptError, match="cut short"):
            _dec(blob[: bc.HEADER_LEN + 2 * SEALED])

    def test_cut_short_inside_a_chunk(self):
        blob = _enc(os.urandom(3 * CHUNK))
        with pytest.raises(bc.BackupDecryptError):
            _dec(blob[:-100])

    def test_header_and_nothing_else(self):
        with pytest.raises(bc.BackupDecryptError, match="cut short"):
            _dec(_enc(b"data")[: bc.HEADER_LEN])

    def test_bytes_added_after_the_end(self):
        with pytest.raises(bc.BackupDecryptError):
            _dec(_enc(os.urandom(CHUNK)) + b"\x00" * 40)

    def test_chunks_swapped(self):
        blob = _enc(os.urandom(3 * CHUNK))
        h = bc.HEADER_LEN
        swapped = blob[:h] + blob[h + SEALED : h + 2 * SEALED] + blob[h : h + SEALED]
        with pytest.raises(bc.BackupDecryptError):
            _dec(swapped + blob[h + 2 * SEALED :])

    def test_not_one_of_ours(self):
        with pytest.raises(bc.BackupDecryptError, match="not an encrypted Elenchus backup"):
            _dec(b"\x1f\x8b" + os.urandom(200))

    def test_a_later_format_version_says_so(self):
        blob = bytearray(_enc(b"data"))
        blob[7] = 2
        with pytest.raises(bc.BackupDecryptError, match="format version 2"):
            _dec(bytes(blob))

    def test_a_header_asking_for_too_much_is_refused_before_any_work(self):
        blob = bytearray(_enc(b"data"))
        blob[9] = 30  # scrypt N = 2**30: a gigabyte-scale demand
        with pytest.raises(bc.BackupDecryptError, match="header is damaged"):
            _dec(bytes(blob))


class TestKey:
    def test_unset_means_no_key(self, monkeypatch):
        monkeypatch.delenv(bc.KEY_ENV, raising=False)
        assert bc.key_from_env() is None
        assert bc.key_status() == {"configured": False, "problem": None}
        monkeypatch.setenv(bc.KEY_ENV, "   ")
        assert bc.key_from_env() is None

    def test_a_short_key_is_an_error_not_no_key(self, monkeypatch):
        monkeypatch.setenv(bc.KEY_ENV, "hunter2")
        with pytest.raises(bc.BackupKeyError, match="at least 20"):
            bc.key_from_env()
        status = bc.key_status()
        assert status["configured"] is False and bc.KEY_ENV in status["problem"]
        assert "hunter2" not in status["problem"]

    @pytest.mark.parametrize("pasted", ["$(openssl rand -base64 36)", "`openssl rand -base64 36`"])
    def test_a_command_where_its_output_was_meant_is_an_error(self, monkeypatch, pasted):
        """An env file is not a shell script: `KEY=$(openssl …)` in one is
        those characters. They are long enough to pass the length rule and
        are printed in the documentation, so they must not pass as a key."""
        assert len(pasted) >= bc.MIN_KEY_CHARS
        monkeypatch.setenv(bc.KEY_ENV, pasted)
        with pytest.raises(bc.BackupKeyError, match="not its output"):
            bc.key_from_env()
        status = bc.key_status()
        assert status["configured"] is False and bc.KEY_ENV in status["problem"]
        with pytest.raises(bc.BackupKeyError):
            _enc(b"data", pasted)

    def test_a_good_key(self, monkeypatch):
        monkeypatch.setenv(bc.KEY_ENV, KEY)
        assert bc.key_from_env() == KEY
        assert bc.key_status() == {"configured": True, "problem": None}

    def test_encrypting_with_a_short_key_is_refused(self):
        with pytest.raises(bc.BackupKeyError):
            _enc(b"data", "short")


class TestFiles:
    def test_file_round_trip_and_detection(self, tmp_path):
        src, enc, back = tmp_path / "a.tar.gz", tmp_path / "a.tar.gz.enc", tmp_path / "b.tar.gz"
        src.write_bytes(os.urandom(100_000))
        bc.encrypt_file(str(src), str(enc), KEY)
        assert bc.is_encrypted(str(enc)) and not bc.is_encrypted(str(src))
        assert not bc.is_encrypted(str(tmp_path / "missing"))
        bc.decrypt_file(str(enc), str(back), KEY)
        assert back.read_bytes() == src.read_bytes()

    def test_a_failed_decrypt_leaves_nothing_behind(self, tmp_path):
        src, enc, back = tmp_path / "a", tmp_path / "a.enc", tmp_path / "b"
        src.write_bytes(os.urandom(3 * CHUNK))
        bc.encrypt_file(str(src), str(enc), KEY)
        enc.write_bytes(enc.read_bytes()[:-10])
        with pytest.raises(bc.BackupDecryptError):
            bc.decrypt_file(str(enc), str(back), KEY)
        assert sorted(p.name for p in tmp_path.iterdir()) == ["a", "a.enc"]
