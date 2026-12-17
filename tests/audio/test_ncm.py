"""NCM decryption: AES, container layout / tags, and the HTTP conversion endpoint."""

import base64
import json
import shutil
import struct

import numpy as np
import pytest
import soundfile as sf

from kara_align.audio.io import ffmpeg_path
from kara_align.audio.ncm import (
    _CORE_KEY,
    _META_KEY,
    _SBOX,
    _expand_key,
    _gf_mul,
    _key_stream,
    aes_ecb_decrypt,
    decrypt,
    NcmError,
)

needs_ffmpeg = pytest.mark.skipif(shutil.which(ffmpeg_path()) is None, reason="needs ffmpeg")


def test_aes128_matches_fips_197():
    key = bytes.fromhex("000102030405060708090a0b0c0d0e0f")
    cipher = bytes.fromhex("69c4e0d86a7b0430d8cdb78070b4c55a")
    assert aes_ecb_decrypt(cipher, key, unpad=False).hex() == "00112233445566778899aabbccddeeff"


# ---------------------------------------------------------------------------
# building a small NCM file (encryption side, for the round trip)


def _shift_rows(s):
    out = s[:]
    for row in (1, 2, 3):
        vals = [s[row + 4 * c] for c in range(4)]
        vals = vals[row:] + vals[:row]
        for c in range(4):
            out[row + 4 * c] = vals[c]
    return out


def _mix_columns(s):
    out = [0] * 16
    for c in range(4):
        a0, a1, a2, a3 = s[4 * c:4 * c + 4]
        out[4 * c + 0] = _gf_mul(a0, 2) ^ _gf_mul(a1, 3) ^ a2 ^ a3
        out[4 * c + 1] = a0 ^ _gf_mul(a1, 2) ^ _gf_mul(a2, 3) ^ a3
        out[4 * c + 2] = a0 ^ a1 ^ _gf_mul(a2, 2) ^ _gf_mul(a3, 3)
        out[4 * c + 3] = _gf_mul(a0, 3) ^ a1 ^ a2 ^ _gf_mul(a3, 2)
    return out


def _encrypt_block(block, round_keys):
    s = [b ^ k for b, k in zip(block, round_keys[0])]
    for rnd in range(1, 10):
        s = _mix_columns([_SBOX[b] for b in _shift_rows(s)])
        s = [b ^ k for b, k in zip(s, round_keys[rnd])]
    s = [_SBOX[b] for b in _shift_rows(s)]
    return bytes(b ^ k for b, k in zip(s, round_keys[10]))


def _aes_ecb_encrypt(data, key):
    pad = 16 - len(data) % 16
    data += bytes([pad]) * pad
    keys = _expand_key(key)
    return b"".join(_encrypt_block(data[i:i + 16], keys) for i in range(0, len(data), 16))


def _u32(n):
    return struct.pack("<I", n)


def make_ncm(audio: bytes, meta: dict | None = None, *, key_data: bytes = b"rc4-key-0123456789",
             image: bytes = b"", layout: str = "classic", claimed_size: int | None = None) -> bytes:
    key_blob = _aes_ecb_encrypt(b"\x00" * 17 + key_data, _CORE_KEY)
    key_blob = bytes(b ^ 0x64 for b in key_blob)
    meta_blob = b""
    if meta is not None:
        inner = base64.b64encode(_aes_ecb_encrypt(b"music:" + json.dumps(meta).encode(), _META_KEY))
        meta_blob = bytes(b ^ 0x63 for b in b"163 key(Don't modify):" + inner)
    ks = _key_stream(key_data)
    stream = (ks * (len(audio) // 256 + 2))[1:1 + len(audio)]
    body = bytes(a ^ b for a, b in zip(audio, stream))
    size = len(image) if claimed_size is None else claimed_size
    if layout == "single":  # newer files: one size field only
        cover = _u32(size) + image
    elif layout == "padded":  # older files: image padded up to the space field
        cover = _u32(len(image) + 64) + _u32(size) + image + bytes(64)
    else:  # classic: two equal size fields
        cover = _u32(size) + _u32(size) + image
    return b"".join([
        b"CTENFDAM", b"\x00\x00", _u32(len(key_blob)), key_blob,
        _u32(len(meta_blob)), meta_blob, _u32(0), b"\x00" * 5,
        cover, body,
    ])


META = {
    "musicId": 1, "musicName": "测试歌曲", "artist": [["某歌手", 2], ["另一位", 3]],
    "album": "专辑", "bitrate": 320000, "duration": 1000, "format": "mp3",
}


def test_decrypt_round_trip(tmp_path):
    audio = bytes(np.random.default_rng(3).integers(0, 256, 5000, dtype=np.uint8))
    src = tmp_path / "song.ncm"
    src.write_bytes(make_ncm(audio, META, image=b"\x89PNG" + b"x" * 100))
    result = decrypt(src, tmp_path / "out.bin")
    assert result.path.read_bytes() == audio
    assert (result.format, result.title, result.artists, result.album, result.bitrate_kbps) == \
        ("mp3", "测试歌曲", ["某歌手", "另一位"], "专辑", 320)
    assert result.name == "某歌手、另一位 - 测试歌曲"


def test_decrypt_without_metadata_sniffs_wav(tmp_path):
    audio = b"RIFF" + b"\x00" * 4 + b"WAVEfmt " + bytes(2000)
    src = tmp_path / "song.ncm"
    src.write_bytes(make_ncm(audio, None, key_data=b"k" * 40))
    result = decrypt(src, tmp_path / "out")
    assert result.path.read_bytes() == audio
    assert result.format == "wav" and result.title == "" and result.name == ""


def test_rejects_a_file_that_is_not_ncm(tmp_path):
    src = tmp_path / "song.ncm"
    src.write_bytes(b"ID3\x03\x00" + bytes(100))
    with pytest.raises(NcmError, match="文件头"):
        decrypt(src, tmp_path / "out")


@pytest.mark.parametrize("layout", ["single", "padded"])
def test_decrypt_cover_layout_variants(tmp_path, layout):
    """Newer files carry one cover-size field; older ones pad the image."""
    audio = bytes(np.random.default_rng(11).integers(0, 256, 4000, dtype=np.uint8))
    src = tmp_path / "song.ncm"
    src.write_bytes(make_ncm(audio, META, image=b"\xff\xd8\xff" + b"c" * 300, layout=layout))
    result = decrypt(src, tmp_path / "out.bin")
    assert result.path.read_bytes() == audio
    assert (result.format, result.title) == ("mp3", "测试歌曲")


def test_decrypt_tolerates_a_broken_cover_size(tmp_path):
    """A wrong cover size must not hide the audio behind it."""
    audio = b"fLaC" + bytes(np.random.default_rng(12).integers(0, 256, 4000, dtype=np.uint8))
    src = tmp_path / "song.ncm"
    src.write_bytes(make_ncm(audio, None, image=b"\x89PNG" + b"p" * 120,
                             layout="single", claimed_size=1 << 24))
    result = decrypt(src, tmp_path / "out.bin")
    assert result.path.read_bytes() == audio
    assert result.format == "flac"


def test_rejects_a_truncated_file(tmp_path):
    src = tmp_path / "song.ncm"
    src.write_bytes(make_ncm(b"data" * 100, META)[:30])
    with pytest.raises(NcmError):
        decrypt(src, tmp_path / "out")


# ---------------------------------------------------------------------------
# HTTP endpoint


@needs_ffmpeg
def test_convert_endpoint(tmp_path):
    from fastapi.testclient import TestClient

    from kara_align.web.server import create_app

    wav = tmp_path / "tone.wav"
    t = np.arange(22050) / 22050
    sf.write(wav, (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32), 22050, subtype="PCM_16")
    src = tmp_path / "song.ncm"
    src.write_bytes(make_ncm(wav.read_bytes(), META))

    client = TestClient(create_app(tmp_path / "projects"))
    r = client.post("/api/ncm/convert", files={"file": ("song.ncm", src.read_bytes())},
                    data={"format": "mp3", "bitrate": "128", "sample_rate": "44100", "channels": "1"})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("audio/mpeg")
    assert r.headers["x-audio-sample-rate"] == "44100" and r.headers["x-audio-channels"] == "1"
    out = tmp_path / "out.mp3"
    out.write_bytes(r.content)
    info = sf.info(out)
    assert (info.samplerate, info.channels) == (44100, 1)
    assert r.headers["x-ncm-source-format"] == "mp3" and r.headers["x-ncm-source-bitrate"] == "320"
    assert "%E6%B5%8B%E8%AF%95" in r.headers["content-disposition"]  # UTF-8 file name


@needs_ffmpeg
def test_convert_endpoint_validates_choices(tmp_path):
    from fastapi.testclient import TestClient

    from kara_align.web.server import create_app

    client = TestClient(create_app(tmp_path / "projects"))
    ncm = make_ncm(b"fLaC" + bytes(4096), META)
    r = client.post("/api/ncm/convert", files={"file": ("song.ncm", ncm)},
                    data={"format": "ogg"})
    assert r.status_code == 400 and "不支持的输出格式" in r.json()["detail"]
    r = client.post("/api/ncm/convert", files={"file": ("song.mp3", b"ID3")},
                    data={"format": "mp3"})
    assert r.status_code == 400 and ".ncm" in r.json()["detail"]
