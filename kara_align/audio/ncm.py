"""Decrypt NetEase Cloud Music ``.ncm`` files.

An ``.ncm`` file holds the original audio stream XORed with a 256-byte
keystream derived from a key stored in its header: the key blob is AES-128-ECB
encrypted, then run through the RC4 key schedule.  The header also carries a
small encrypted JSON block (title / artists / album) and the cover picture.

The format is not published by NetEase; this module implements just the parts
needed to recover the untouched audio file.  AES is implemented here so the
feature adds no dependency (only ~200 bytes per file are decrypted).
"""

from __future__ import annotations

import json
import os
import struct
from base64 import b64decode
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Optional, Union

import numpy as np

PathLike = Union[str, Path]

_HEADER = b"CTENFDAM"  # "CTENFDAM"
_CORE_KEY = bytes.fromhex("687A4852416D736F356B496E62617857")  # b"hzHRAmso5kInbaxW"
_META_KEY = bytes.fromhex("2331346C6A6B5F215C5D2630553C2728")
_CHUNK = 1 << 20


class NcmError(Exception):
    """The file is not an NCM file, or is damaged / uses an unknown layout."""


# ---------------------------------------------------------------------------
# AES-128 (decryption only)
# ---------------------------------------------------------------------------


def _gf_mul(a: int, b: int) -> int:
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        a = ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else (a << 1) & 0xFF
        b >>= 1
    return p


def _gf_pow(a: int, n: int) -> int:
    r = 1
    while n:
        if n & 1:
            r = _gf_mul(r, a)
        a = _gf_mul(a, a)
        n >>= 1
    return r


def _rotl8(x: int, n: int) -> int:
    return ((x << n) | (x >> (8 - n))) & 0xFF


def _build_sboxes() -> tuple[bytes, bytes]:
    sbox = bytearray(256)
    for x in range(256):
        inv = _gf_pow(x, 254) if x else 0  # multiplicative inverse in GF(2^8)
        sbox[x] = inv ^ _rotl8(inv, 1) ^ _rotl8(inv, 2) ^ _rotl8(inv, 3) ^ _rotl8(inv, 4) ^ 0x63
    inv_sbox = bytearray(256)
    for i, v in enumerate(sbox):
        inv_sbox[v] = i
    return bytes(sbox), bytes(inv_sbox)


_SBOX, _INV_SBOX = _build_sboxes()
_RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36]


def _expand_key(key: bytes) -> list[bytes]:
    if len(key) != 16:
        raise ValueError("AES-128 key must be 16 bytes")
    words = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    for i in range(4, 44):
        t = words[i - 1][:]
        if i % 4 == 0:
            t = [_SBOX[b] for b in t[1:] + t[:1]]
            t[0] ^= _RCON[i // 4 - 1]
        words.append([a ^ b for a, b in zip(words[i - 4], t)])
    return [bytes(sum(words[r * 4:r * 4 + 4], [])) for r in range(11)]


def _inv_shift_rows(s: list[int]) -> list[int]:
    out = s[:]
    for row in (1, 2, 3):
        vals = [s[row + 4 * c] for c in range(4)]
        vals = vals[-row:] + vals[:-row]
        for c in range(4):
            out[row + 4 * c] = vals[c]
    return out


def _inv_mix_columns(s: list[int]) -> list[int]:
    out = [0] * 16
    for c in range(4):
        a0, a1, a2, a3 = s[4 * c:4 * c + 4]
        out[4 * c + 0] = _gf_mul(a0, 14) ^ _gf_mul(a1, 11) ^ _gf_mul(a2, 13) ^ _gf_mul(a3, 9)
        out[4 * c + 1] = _gf_mul(a0, 9) ^ _gf_mul(a1, 14) ^ _gf_mul(a2, 11) ^ _gf_mul(a3, 13)
        out[4 * c + 2] = _gf_mul(a0, 13) ^ _gf_mul(a1, 9) ^ _gf_mul(a2, 14) ^ _gf_mul(a3, 11)
        out[4 * c + 3] = _gf_mul(a0, 11) ^ _gf_mul(a1, 13) ^ _gf_mul(a2, 9) ^ _gf_mul(a3, 14)
    return out


def _decrypt_block(block: bytes, round_keys: list[bytes]) -> bytes:
    s = [b ^ k for b, k in zip(block, round_keys[10])]
    for rnd in range(9, 0, -1):
        s = [_INV_SBOX[b] for b in s]
        s = _inv_shift_rows(s)
        s = [b ^ k for b, k in zip(s, round_keys[rnd])]
        s = _inv_mix_columns(s)
    s = [_INV_SBOX[b] for b in s]
    s = _inv_shift_rows(s)
    return bytes(b ^ k for b, k in zip(s, round_keys[0]))


def aes_ecb_decrypt(data: bytes, key: bytes, *, unpad: bool = True) -> bytes:
    """AES-128-ECB decrypt ``data`` (PKCS#7 padding removed unless ``unpad=False``)."""
    if not data or len(data) % 16:
        raise ValueError("AES ciphertext length must be a multiple of 16")
    keys = _expand_key(key)
    out = b"".join(_decrypt_block(data[i:i + 16], keys) for i in range(0, len(data), 16))
    if unpad:
        pad = out[-1] if out else 0
        if not 1 <= pad <= 16 or out[-pad:] != bytes([pad]) * pad:
            raise ValueError("bad PKCS#7 padding")
        out = out[:-pad]
    return out


# ---------------------------------------------------------------------------
# NCM container
# ---------------------------------------------------------------------------


@dataclass
class NcmResult:
    """The decrypted audio file and the tags found in the NCM header."""

    path: Path
    format: str  # the original codec: "mp3", "flac", "wav", ...
    title: str = ""
    artists: list[str] = field(default_factory=list)
    album: str = ""
    bitrate_kbps: Optional[int] = None

    @property
    def name(self) -> str:
        """A readable base name for the converted file (no extension)."""
        who = "、".join(self.artists) if self.artists else ""
        return f"{who} - {self.title}" if who and self.title else (self.title or who)


def _read(f: BinaryIO, n: int, what: str) -> bytes:
    data = f.read(n)
    if len(data) != n:
        raise NcmError(f"NCM 文件不完整（读取{what}时提前结束）")
    return data


def _u32(f: BinaryIO, what: str) -> int:
    return struct.unpack("<I", _read(f, 4, what))[0]


def _key_stream(key: bytes) -> bytes:
    """The 256-byte keystream: RC4 key schedule, then one PRGA round per index."""
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) & 0xFF
        s[i], s[j] = s[j], s[i]
    return bytes(s[(s[i] + s[(i + s[i]) & 0xFF]) & 0xFF] for i in range(256))


def _metadata(blob: bytes) -> dict:
    # base64("163 key(Don't modify):" + base64(AES(json with "music:" prefix)))
    text = bytes(b ^ 0x63 for b in blob)
    clear = aes_ecb_decrypt(b64decode(text[22:]), _META_KEY).decode("utf-8", "replace")
    if clear.startswith("music:"):
        clear = clear[6:]
    try:
        data = json.loads(clear)
    except ValueError as e:
        raise NcmError("无法解析 NCM 文件中的歌曲信息") from e
    return data if isinstance(data, dict) else {}


def _artists(meta: dict) -> list[str]:
    raw = meta.get("musicArtist") or meta.get("artist") or []
    names: list[str] = []
    for item in raw if isinstance(raw, list) else [raw]:
        name = item[0] if isinstance(item, (list, tuple)) and item else item
        if isinstance(name, str) and name.strip():
            names.append(name.strip())
    return names


def _sniff(head: bytes) -> str:
    if head.startswith(b"fLaC"):
        return "flac"
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return "wav"
    if head.startswith(b"OggS"):
        return "ogg"
    if head.startswith(b"ID3") or (len(head) > 1 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0):
        return "mp3"
    if len(head) > 12 and head[4:8] == b"ftyp":
        return "m4a"
    if head.startswith(b"\x30\x26\xb2\x75"):
        return "wma"
    return "bin"


def _strict_audio(head: bytes) -> bool:
    """A signature long enough to trust while scanning every header offset."""
    return (
        head.startswith(b"fLaC")
        or head.startswith(b"OggS")
        or head.startswith(b"ID3")
        or (head.startswith(b"RIFF") and head[8:12] == b"WAVE")
        or head.startswith(b"\x30\x26\xb2\x75")
        or head[4:8] == b"ftyp"
    )


def _probe(f: BinaryIO, offset: int, stream: bytes) -> bytes:
    """Decrypt the first bytes at ``offset`` as if the audio started there."""
    f.seek(offset)
    data = f.read(16)
    return bytes(a ^ b for a, b in zip(data, stream[1:1 + len(data)]))


def _audio_offset(f: BinaryIO, here: int, first: int, second: int, stream: bytes) -> int:
    """Locate the encrypted audio stream, tolerating the cover-header variants.

    NetEase writes either ``[image_space][image_size][image]`` (older files, the
    image padded up to ``image_space``) or just ``[image_size][image]``, and a
    partially downloaded file can carry an implausible size.  The cover itself is
    not needed, so every plausible offset is validated by trial decryption
    instead of trusting the size fields.
    """
    end = os.fstat(f.fileno()).st_size
    remaining = max(0, end - here - 8)  # bytes after the two size fields
    candidates: list[int] = []

    def add(offset: int) -> None:
        if here <= offset <= end - 16 and offset not in candidates:
            candidates.append(offset)

    if 0 <= second <= remaining:
        add(here + 8 + second)               # image then audio, no padding
    if second <= first <= remaining:
        add(here + 8 + first)                # image padded up to image_space
    if 0 <= first <= remaining + 4:
        add(here + 4 + first)                # single size field
    add(here + 8)                            # no cover, both fields present
    add(here + 4)                            # no cover, single field
    add(here)                                # no cover header at all

    for offset in candidates:
        if _strict_audio(_probe(f, offset, stream)):
            return offset
    # Weaker signatures (a bare MPEG frame sync) only when nothing strict matched.
    for offset in candidates:
        if _sniff(_probe(f, offset, stream)) != "bin":
            return offset

    # Shifted / damaged header: scan for the first offset that decrypts to audio.
    for offset in range(here, min(end - 16, here + (1 << 16))):
        if _strict_audio(_probe(f, offset, stream)):
            return offset

    for offset in (here + 8 + max(first, second), here + 4 + first):
        if here <= offset <= end - 16:
            return offset
    raise NcmError("NCM 文件的封面信息损坏，找不到音频数据（文件可能不完整）")


def decrypt(src: PathLike, dest: PathLike) -> NcmResult:
    """Decrypt the NCM at ``src`` into ``dest``; the audio bytes are unchanged."""
    src, dest = Path(src), Path(dest)
    with open(src, "rb") as f:
        if _read(f, 8, "文件头") != _HEADER:
            raise NcmError("不是网易云 NCM 文件（文件头不匹配）")
        f.seek(2, 1)
        key_len = _u32(f, "密钥长度")
        if not 0 < key_len <= 1 << 20:
            raise NcmError("NCM 文件的密钥长度无效（文件可能已损坏）")
        key_blob = bytes(b ^ 0x64 for b in _read(f, key_len, "密钥"))
        try:
            key_data = aes_ecb_decrypt(key_blob, _CORE_KEY)[17:]
        except ValueError as e:
            raise NcmError("无法解开 NCM 文件的密钥（文件可能已损坏）") from e
        if not key_data:
            raise NcmError("NCM 文件的密钥为空（文件可能已损坏）")
        stream = _key_stream(key_data)

        meta_len = _u32(f, "歌曲信息长度")
        meta: dict = {}
        if meta_len:
            if meta_len > 1 << 24:
                raise NcmError("NCM 文件的歌曲信息过大（文件可能已损坏）")
            blob = _read(f, meta_len, "歌曲信息")
            try:
                meta = _metadata(blob)
            except NcmError:
                raise
            except Exception as e:  # base64 / AES / json of a damaged block
                raise NcmError("无法解析 NCM 文件中的歌曲信息") from e

        f.seek(4, 1)  # CRC32 of the audio
        f.seek(5, 1)
        cover_pos = f.tell()
        first = _u32(f, "封面长度")
        second = _u32(f, "封面大小")
        f.seek(_audio_offset(f, cover_pos, first, second, stream))

        ks = np.frombuffer(stream, dtype=np.uint8)
        tiled = np.tile(ks, _CHUNK // 256 + 2)
        with open(dest, "wb") as out:
            head = b""
            while True:
                chunk = f.read(_CHUNK)  # multiple of 256: the keystream phase restarts at 0
                if not chunk:
                    break
                audio = np.frombuffer(chunk, dtype=np.uint8)
                plain = (audio ^ tiled[1:1 + audio.size]).tobytes()
                if not head:
                    head = plain[:16]
                out.write(plain)

    fmt = str(meta.get("format") or "").strip().lower() or _sniff(head)
    bitrate = meta.get("bitrate")
    return NcmResult(
        path=dest,
        format=fmt,
        title=str(meta.get("musicName") or "").strip(),
        artists=_artists(meta),
        album=str(meta.get("album") or "").strip(),
        bitrate_kbps=int(round(bitrate / 1000)) if isinstance(bitrate, (int, float)) and bitrate > 0 else None,
    )
