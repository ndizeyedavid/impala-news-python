"""Tests for app.services.mp3 (port of backend/src/lib/mp3.js)."""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

# Allow `uv run pytest` from the project root without an installed package/conftest.
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from app.services.mp3 import (
    frame_length,
    join_mp3,
    strip_mp3_wrapper,
)

# --------------------------------------------------------------------------
# Synthetic MPEG frames
# --------------------------------------------------------------------------

BITRATES_V1 = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0]
BITRATES_V2 = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0]
SAMPLE_RATES = {
    3: [44100, 48000, 32000],  # MPEG-1
    2: [22050, 24000, 16000],  # MPEG-2
    0: [11025, 12000, 8000],  # MPEG-2.5
}
LAYER_III = 1


def header(
    *,
    version: int = 3,
    layer: int = LAYER_III,
    bitrate_index: int = 9,
    sample_rate_index: int = 0,
    padding: int = 0,
) -> bytes:
    """4-byte MPEG audio frame header (sync 11 bits, no CRC)."""
    b0 = 0xFF
    b1 = 0xE0 | (version << 3) | (layer << 1) | 0x01
    b2 = (bitrate_index << 4) | (sample_rate_index << 2) | (padding << 1)
    return bytes([b0, b1, b2, 0x00])


def frame_size(
    version: int = 3,
    bitrate_index: int = 9,
    sample_rate_index: int = 0,
    padding: int = 0,
) -> int:
    bitrate = (BITRATES_V1 if version == 3 else BITRATES_V2)[bitrate_index] * 1000
    sample_rate = SAMPLE_RATES[version][sample_rate_index]
    return ((144 if version == 3 else 72) * bitrate) // sample_rate + padding


def make_frame(
    *,
    version: int = 3,
    bitrate_index: int = 9,
    sample_rate_index: int = 0,
    padding: int = 0,
    body: bytes | None = None,
    fill: int = 0x55,
) -> bytes:
    size = frame_size(version, bitrate_index, sample_rate_index, padding)
    hdr = header(
        version=version,
        bitrate_index=bitrate_index,
        sample_rate_index=sample_rate_index,
        padding=padding,
    )
    if body is None:
        payload = bytes([fill]) * (size - 4)
    else:
        payload = body.ljust(size - 4, b"\x00")[: size - 4]
    return hdr + payload


def synchsafe(n: int) -> bytes:
    return bytes([(n >> 21) & 0x7F, (n >> 14) & 0x7F, (n >> 7) & 0x7F, n & 0x7F])


def id3v2(body: bytes = b"TIT2\x00\x00\x00\x02hi", flags: int = 0) -> bytes:
    return b"ID3\x03\x00" + bytes([flags]) + synchsafe(len(body)) + body


def id3v2_with_footer(body: bytes = b"TIT2\x00\x00\x00\x02hi") -> bytes:
    # 10-byte header + body + 10-byte footer ("3DI" + version + flags + size)
    footer = b"3DI\x03\x00\x00" + synchsafe(len(body))
    return id3v2(body, flags=0x10) + footer


ID3V1 = b"TAG" + b"\x00" * 125  # 128 bytes


# 128 kbps, 44.1 kHz MPEG-1 Layer III: floor(144 * 128000 / 44100) = 417 bytes
PLAIN = make_frame(fill=0x55)  # 417 bytes
PLAIN2 = make_frame(fill=0x66)  # 417 bytes
XING_FRAME = make_frame(body=b"\x00\x00\x00\x00\x00\x00Xing\x00\x00\x00\x0f")
INFO_FRAME = make_frame(body=b"Info" + b"\x00" * 12)
VBRI_FRAME = make_frame(body=b"VBRI" + b"\x00" * 26)
PADDED_XING = make_frame(padding=1, body=b"Xing" + b"\x00" * 10)  # 418 bytes


# --------------------------------------------------------------------------
# frame_length
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("version", "bitrate_index", "sample_rate_index", "padding", "expected"),
    [
        # MPEG-1 Layer III
        (3, 9, 0, 0, 417),  # 128 kbps @ 44.1 kHz
        (3, 9, 0, 1, 418),  # padding bit adds one byte
        (3, 14, 0, 0, 1044),  # 320 kbps @ 44.1 kHz
        (3, 14, 0, 1, 1045),
        (3, 9, 1, 0, 384),  # 128 kbps @ 48 kHz
        (3, 9, 2, 0, 576),  # 128 kbps @ 32 kHz
        (3, 1, 0, 0, 104),  # 32 kbps @ 44.1 kHz
        # MPEG-2 Layer III uses the smaller 72 multiplier and the v2 bitrate table
        (2, 8, 1, 0, 192),  # 64 kbps @ 24 kHz
        (2, 8, 1, 1, 193),
        (2, 14, 0, 0, 522),  # 160 kbps @ 22.05 kHz
        # MPEG-2.5 Layer III
        (0, 8, 2, 0, 576),  # 64 kbps @ 8 kHz
        (0, 8, 0, 0, 417),  # 64 kbps @ 11.025 kHz
    ],
)
def test_frame_length_valid_headers(
    version: int,
    bitrate_index: int,
    sample_rate_index: int,
    padding: int,
    expected: int,
) -> None:
    buf = make_frame(
        version=version,
        bitrate_index=bitrate_index,
        sample_rate_index=sample_rate_index,
        padding=padding,
    )
    assert len(buf) == expected
    assert frame_length(buf, 0) == expected


def test_frame_length_reads_header_at_offset() -> None:
    buf = b"\x00" * 7 + PLAIN
    assert frame_length(buf, 7) == 417
    assert frame_length(buf, 6) == 0


def test_frame_length_too_short_or_out_of_range() -> None:
    assert frame_length(b"", 0) == 0
    assert frame_length(b"\xff", 0) == 0
    assert frame_length(b"\xff\xfb\x90", 0) == 0  # only 3 bytes available
    assert frame_length(b"\xff\xfb\x90\x00", 0) == 417
    assert frame_length(b"\xff\xfb\x90\x00", 1) == 0
    assert frame_length(b"\xff\xfb\x90\x00", 5) == 0
    assert frame_length(PLAIN, len(PLAIN) - 3) == 0


def test_frame_length_negative_offset_is_invalid() -> None:
    # JS reads `undefined` for negative indices -> not a sync byte -> 0
    assert frame_length(PLAIN, -1) == 0
    assert frame_length(PLAIN, -417) == 0


@pytest.mark.parametrize(
    "raw",
    [
        b"\xfe\xfb\x90\x00",  # first byte is not 0xFF
        b"\x00\xfb\x90\x00",
        b"\xff\xdb\x90\x00",  # second byte does not continue the 11-bit sync
        b"\xff\x7b\x90\x00",
        header(version=1),  # reserved MPEG version
        header(layer=0),  # reserved layer
        header(layer=2),  # Layer II
        header(layer=3),  # Layer I
        header(bitrate_index=0),  # free bitrate
        header(bitrate_index=15),  # bad bitrate
        header(bitrate_index=0, version=2),  # free bitrate, MPEG-2 table
        header(bitrate_index=15, version=0),  # bad bitrate, MPEG-2.5 table
        header(sample_rate_index=3),  # reserved sample-rate index
        header(sample_rate_index=3, version=2),
        header(sample_rate_index=3, version=0),
    ],
)
def test_frame_length_invalid_headers(raw: bytes) -> None:
    assert frame_length(raw, 0) == 0
    assert frame_length(raw + b"\x00" * 500, 0) == 0


# --------------------------------------------------------------------------
# strip_mp3_wrapper
# --------------------------------------------------------------------------


def test_strip_plain_audio_is_unchanged() -> None:
    audio = PLAIN + PLAIN2
    assert strip_mp3_wrapper(audio) == audio


def test_strip_empty_input() -> None:
    assert strip_mp3_wrapper(b"") == b""


def test_strip_removes_id3v2() -> None:
    assert strip_mp3_wrapper(id3v2() + PLAIN) == PLAIN


def test_strip_removes_id3v2_with_footer() -> None:
    tag = id3v2_with_footer()
    assert len(tag) == 10 + 10 + 10  # header + body + footer
    assert strip_mp3_wrapper(tag + PLAIN) == PLAIN


def test_strip_does_not_treat_footer_as_extra_tag_when_flag_clear() -> None:
    # Same bytes as the footer case but footer flag clear: the 10 "footer"
    # bytes are junk before the first frame and are skipped by the sync search.
    tag_without_flag = id3v2() + b"3DI\x03\x00\x00" + synchsafe(10)
    assert strip_mp3_wrapper(tag_without_flag + PLAIN) == PLAIN


def test_strip_removes_stacked_id3v2_tags() -> None:
    first = id3v2(b"AAAA")
    second = id3v2(b"BBBBBBBB", flags=0x10) + b"3DI\x03\x00\x00" + synchsafe(8)
    third = id3v2(b"")
    assert strip_mp3_wrapper(first + second + third + PLAIN + PLAIN2) == PLAIN + PLAIN2


def test_strip_removes_id3v1_at_back() -> None:
    assert strip_mp3_wrapper(PLAIN + ID3V1) == PLAIN
    assert strip_mp3_wrapper(PLAIN + PLAIN2 + ID3V1) == PLAIN + PLAIN2


def test_strip_removes_both_id3v2_and_id3v1() -> None:
    assert strip_mp3_wrapper(id3v2() + PLAIN + ID3V1) == PLAIN


def test_strip_keeps_tag_bytes_that_are_not_at_the_very_end() -> None:
    # "TAG" followed by 125 bytes then more audio: not an ID3v1 trailer
    data = PLAIN + ID3V1 + b"\x00"
    assert strip_mp3_wrapper(data) == data


def test_strip_does_not_treat_short_trailing_tag_as_id3v1() -> None:
    # Only 100 bytes in total (< 128) even though they start with "TAG"; there
    # is no frame, so everything is junk anyway. With a real frame in front:
    tiny = b"TAG" + b"\x00" * 50
    assert strip_mp3_wrapper(tiny) == b""
    data = PLAIN + tiny
    assert strip_mp3_wrapper(data) == data


def test_strip_skips_junk_before_first_frame() -> None:
    junk = b"\x00\x01junk-bytes\xff\x00\xff\xff\x00"
    assert strip_mp3_wrapper(junk + PLAIN + PLAIN2) == PLAIN + PLAIN2


def test_strip_all_junk_returns_empty() -> None:
    assert strip_mp3_wrapper(b"\x00" * 1000) == b""


def test_strip_only_id3v2_returns_empty() -> None:
    assert strip_mp3_wrapper(id3v2(b"some metadata")) == b""


def test_strip_id3v2_size_past_end_returns_empty() -> None:
    # Claims 1000 bytes of tag body but the buffer ends right after the header
    bogus = b"ID3\x03\x00\x00" + synchsafe(1000) + b"short"
    assert strip_mp3_wrapper(bogus + PLAIN) == b""


def test_strip_truncated_id3_header_is_not_a_tag() -> None:
    assert strip_mp3_wrapper(b"ID3\x03\x00") == b""
    # 9 bytes: "ID3" + 6 bytes; one short of a 10-byte tag header
    assert strip_mp3_wrapper(b"ID3\x03\x00\x00\x00\x00\x00\x00") == b""


@pytest.mark.parametrize("vbr_frame", [XING_FRAME, INFO_FRAME, VBRI_FRAME], ids=["Xing", "Info", "VBRI"])
def test_strip_drops_vbr_header_first_frame(vbr_frame: bytes) -> None:
    assert strip_mp3_wrapper(vbr_frame + PLAIN) == PLAIN
    assert strip_mp3_wrapper(vbr_frame + PLAIN + PLAIN2) == PLAIN + PLAIN2


def test_strip_drops_padded_vbr_header_frame_with_its_full_length() -> None:
    assert len(PADDED_XING) == 418
    assert strip_mp3_wrapper(PADDED_XING + PLAIN) == PLAIN


def test_strip_drops_only_the_first_frame() -> None:
    # A second VBR frame is left alone (the JS code does not loop).
    assert strip_mp3_wrapper(XING_FRAME + INFO_FRAME + PLAIN) == INFO_FRAME + PLAIN


def test_strip_only_drops_vbr_when_it_is_the_first_frame() -> None:
    # "Xing" inside the second frame: the first frame has no VBR header, so
    # nothing is dropped.
    data = PLAIN + XING_FRAME
    assert strip_mp3_wrapper(data) == data


def test_strip_vbr_signature_beyond_first_200_bytes_is_ignored() -> None:
    # Frame is 417 bytes; the scan only looks at the first min(frame, 200) bytes.
    late = make_frame(body=b"\x00" * 250 + b"Xing")
    data = late + PLAIN
    assert strip_mp3_wrapper(data) == data


def test_strip_vbr_signature_at_edge_of_200_byte_window_is_seen() -> None:
    # Payload starts at offset 4. "Xing" at 4 + 192 = 196 occupies bytes
    # 196..199, all inside the 200-byte head -> dropped.
    edge = make_frame(body=b"\x00" * 192 + b"Xing")
    assert strip_mp3_wrapper(edge + PLAIN) == PLAIN
    # At 4 + 193 = 197 it occupies 197..200; the "g" at offset 200 falls just
    # outside the head, so the regex does not match and the frame is kept.
    outside = make_frame(body=b"\x00" * 193 + b"Xing")
    assert strip_mp3_wrapper(outside + PLAIN) == outside + PLAIN


def test_strip_keeps_vbr_frame_that_is_truncated() -> None:
    # frame_length says 417 bytes but only 100 are present: the header cannot
    # be dropped because start + first > end.
    truncated = XING_FRAME[:100]
    assert strip_mp3_wrapper(truncated) == truncated


def test_strip_vbr_lookalike_words_are_not_dropped() -> None:
    # The regex is a plain substring search: "Xing" anywhere in the head counts,
    # even inside a comment-like payload, but "xing" lowercase does not.
    lower = make_frame(body=b"xing-info-vbri")
    assert strip_mp3_wrapper(lower + PLAIN) == lower + PLAIN
    upper = make_frame(body=b"reXingered")
    assert strip_mp3_wrapper(upper + PLAIN) == PLAIN


def test_strip_junk_scan_finds_embedded_sync_inside_junk() -> None:
    # A false sync (0xFF 0xFB 0x90 0x00) inside the junk is a "valid" frame
    # header to the scanner, so stripping starts there, not at the later frame.
    junk = b"junk" + header() + b"\x00" * 10
    out = strip_mp3_wrapper(junk + PLAIN)
    assert out == junk[4:] + PLAIN


def test_strip_combined_everything() -> None:
    data = (
        id3v2(b"first tag")
        + id3v2(b"second", flags=0x10)
        + b"3DI\x03\x00\x00"
        + synchsafe(6)
        + b"junk"
        + XING_FRAME
        + PLAIN
        + PLAIN2
        + ID3V1
    )
    assert strip_mp3_wrapper(data) == PLAIN + PLAIN2


# --------------------------------------------------------------------------
# join_mp3
# --------------------------------------------------------------------------


def test_join_single_part_is_returned_verbatim() -> None:
    tagged = id3v2() + XING_FRAME + PLAIN + ID3V1
    assert join_mp3([tagged]) == tagged
    assert isinstance(join_mp3([tagged]), bytes)


def test_join_empty_list_returns_empty_bytes() -> None:
    assert join_mp3([]) == b""
    assert isinstance(join_mp3([]), bytes)


def test_join_single_empty_part() -> None:
    assert join_mp3([b""]) == b""


def test_join_multiple_parts_strips_each() -> None:
    first = id3v2() + XING_FRAME + PLAIN + ID3V1
    second = INFO_FRAME + PLAIN2
    assert join_mp3([first, second]) == PLAIN + PLAIN2


def test_join_multiple_parts_with_empty_and_junk_parts() -> None:
    first = id3v2() + XING_FRAME + PLAIN
    assert join_mp3([first, b"", b"pure junk", PLAIN2 + ID3V1, b""]) == PLAIN + PLAIN2


def test_join_all_empty_parts_returns_empty() -> None:
    assert join_mp3([b"", ID3V1, b"junk", id3v2()]) == b""


def test_join_two_empty_parts_returns_empty() -> None:
    assert join_mp3([b"", b""]) == b""


def test_join_single_unwrapped_part() -> None:
    assert join_mp3([PLAIN]) == PLAIN


def test_join_does_not_mutate_input_list() -> None:
    parts = [id3v2() + PLAIN, PLAIN2]
    assert join_mp3(parts) == PLAIN + PLAIN2
    assert parts == [id3v2() + PLAIN, PLAIN2]


# --------------------------------------------------------------------------
# Cross-check against the JS module with node
# --------------------------------------------------------------------------

NODE = shutil.which("node")
MP3_JS = Path(__file__).resolve().parents[2] / "backend" / "src" / "lib" / "mp3.js"
requires_node = pytest.mark.skipif(
    NODE is None or not MP3_JS.exists(),
    reason="node and backend/src/lib/mp3.js are needed for the JS parity check",
)


def _js_call(payload: dict) -> bytes:
    script = f"""
import {{ stripMp3Wrapper, joinMp3 }} from {json.dumps(MP3_JS.as_uri())};
let raw = "";
for await (const c of process.stdin) raw += c;
const req = JSON.parse(raw);
const b = (s) => Buffer.from(s, "base64");
const out = req.fn === "stripMp3Wrapper"
  ? stripMp3Wrapper(b(req.buf)).toString("base64")
  : joinMp3(req.parts.map(b)).toString("base64");
process.stdout.write(out);
"""
    res = subprocess.run(
        [NODE, "--input-type=module", "-e", script],
        input=json.dumps(payload).encode("utf-8"),
        capture_output=True,
        check=True,
    )
    return base64.b64decode(res.stdout.decode("ascii"))


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


STRIP_CASES: list[tuple[str, bytes]] = [
    ("empty", b""),
    ("plain", PLAIN),
    ("two-plain-frames", PLAIN + PLAIN2),
    ("id3v2", id3v2() + PLAIN),
    ("id3v2-footer", id3v2_with_footer() + PLAIN),
    ("id3v2-stacked", id3v2(b"a") + id3v2(b"bb") + PLAIN),
    ("id3v1", PLAIN + ID3V1),
    ("id3v2-and-id3v1", id3v2() + PLAIN + PLAIN2 + ID3V1),
    ("junk-prefix", b"\x00junk\xff\x00" + PLAIN),
    ("junk-only", b"\x01\x02\x03" * 100),
    ("id3-only", id3v2(b"metadata only")),
    ("id3v2-huge-size", b"ID3\x03\x00\x00" + synchsafe(500) + b"xx" + PLAIN),
    ("short-id3", b"ID3\x03\x00" + PLAIN),
    ("xing", XING_FRAME + PLAIN),
    ("info", INFO_FRAME + PLAIN + PLAIN2),
    ("vbri", VBRI_FRAME + PLAIN),
    ("padded-xing", PADDED_XING + PLAIN),
    ("xing-twice", XING_FRAME + INFO_FRAME + PLAIN),
    ("xing-late", make_frame(body=b"\x00" * 250 + b"Xing") + PLAIN),
    ("xing-edge-inside", make_frame(body=b"\x00" * 192 + b"Xing") + PLAIN),
    ("xing-edge-outside", make_frame(body=b"\x00" * 193 + b"Xing") + PLAIN),
    ("xing-truncated", XING_FRAME[:100]),
    ("xing-lowercase", make_frame(body=b"xing") + PLAIN),
    ("padded-info", make_frame(padding=1, body=b"Info" + b"\x00" * 8) + PLAIN2),
    (
        "mpeg2-frame-junk",
        b"xx" + make_frame(version=2, bitrate_index=8, sample_rate_index=1) + PLAIN,
    ),
    (
        "mpeg25-frame-junk",
        b"xx" + make_frame(version=0, bitrate_index=8, sample_rate_index=2) + PLAIN,
    ),
    (
        "everything",
        id3v2(b"one")
        + id3v2(b"two", flags=0x10)
        + b"3DI\x03\x00\x00"
        + synchsafe(3)
        + b"junk"
        + VBRI_FRAME
        + PLAIN
        + PLAIN2
        + ID3V1,
    ),
]


@requires_node
@pytest.mark.parametrize(("name", "data"), STRIP_CASES, ids=[c[0] for c in STRIP_CASES])
def test_strip_matches_js(name: str, data: bytes) -> None:
    js_out = _js_call({"fn": "stripMp3Wrapper", "buf": _b64(data)})
    assert strip_mp3_wrapper(data) == js_out


JOIN_CASES: list[tuple[str, list[bytes]]] = [
    ("empty", []),
    ("single-empty", [b""]),
    ("single-tagged", [id3v2() + XING_FRAME + PLAIN + ID3V1]),
    ("single-plain", [PLAIN]),
    ("two-plain", [PLAIN, PLAIN2]),
    ("two-tagged", [id3v2() + XING_FRAME + PLAIN + ID3V1, INFO_FRAME + PLAIN2]),
    ("one-empty-part", [PLAIN, b""]),
    ("one-junk-part", [b"junk", id3v2() + PLAIN, ID3V1]),
    ("all-empty-ish", [b"", ID3V1, id3v2(), b"junk"]),
    ("three-moody", [XING_FRAME + PLAIN, b"nonsense", PLAIN2 + ID3V1]),
]


@requires_node
@pytest.mark.parametrize(("name", "parts"), JOIN_CASES, ids=[c[0] for c in JOIN_CASES])
def test_join_matches_js(name: str, parts: list[bytes]) -> None:
    js_out = _js_call({"fn": "joinMp3", "parts": [_b64(p) for p in parts]})
    assert join_mp3(parts) == js_out
