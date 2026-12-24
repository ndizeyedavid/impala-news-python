"""MP3 frame helpers, ported 1:1 from ``backend/src/lib/mp3.js``.

Joining MP3 files end to end only gives a valid MP3 if each piece is first
reduced to its bare audio frames. Every file the voice service returns starts
with an ID3 tag and an "Info"/"Xing" header frame that announces that one
piece's length. Left in the middle of a joined file, those make strict players
(iPhones, Safari) stop early or refuse to play at all.

Public functions:

* ``frame_length(buf, at) -> int`` -- byte length of the Layer III frame
  starting at ``at``, or ``0`` if there is no valid header there.
* ``strip_mp3_wrapper(buf) -> bytes`` -- one MP3 file reduced to its audio
  frames: no ID3v2/ID3v1 tags, no leading junk, no Xing/Info/VBRI header frame.
* ``join_mp3(parts) -> bytes`` -- join several MP3 files into one valid MP3.
  A single part is returned verbatim (its wrapper is *not* stripped); multiple
  parts are stripped and concatenated; an empty list yields ``b""``.
"""

from __future__ import annotations

import re

# kbit/s by header index, MPEG-1 Layer III and MPEG-2/2.5 Layer III
_BITRATES = {
    "v1": [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0],
    "v2": [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0],
}

# Index 3 is reserved (JS reads `undefined` there, which is falsy -> no frame);
# a trailing 0 keeps that lookup in bounds and yields the same result.
_SAMPLE_RATES = {
    3: [44100, 48000, 32000, 0],  # MPEG-1
    2: [22050, 24000, 16000, 0],  # MPEG-2
    0: [11025, 12000, 8000, 0],  # MPEG-2.5
}

_VBR_HEADER_RE = re.compile(r"Xing|Info|VBRI")


def frame_length(buf: bytes, at: int) -> int:
    """Length in bytes of the Layer III frame starting at ``at``, or 0 if none."""
    if at < 0 or at + 4 > len(buf):
        return 0
    if buf[at] != 0xFF or (buf[at + 1] & 0xE0) != 0xE0:
        return 0
    version = (buf[at + 1] >> 3) & 3  # 3 = MPEG-1, 2 = MPEG-2, 0 = MPEG-2.5
    layer = (buf[at + 1] >> 1) & 3  # 1 = Layer III
    if version == 1 or layer != 1:
        return 0
    bitrate = (_BITRATES["v1"] if version == 3 else _BITRATES["v2"])[(buf[at + 2] >> 4) & 15] * 1000
    sample_rate = _SAMPLE_RATES[version][(buf[at + 2] >> 2) & 3]
    if not bitrate or not sample_rate:
        return 0
    padding = (buf[at + 2] >> 1) & 1
    return ((144 if version == 3 else 72) * bitrate) // sample_rate + padding


def strip_mp3_wrapper(buf: bytes) -> bytes:
    """One MP3 file reduced to its audio frames: no tags, no length header."""
    buf = bytes(buf)
    start = 0
    end = len(buf)

    # ID3v2 tag(s) at the front: "ID3", version, flags, then a 28-bit size
    while start + 10 <= end and buf[start] == 0x49 and buf[start + 1] == 0x44 and buf[start + 2] == 0x33:
        size = (
            ((buf[start + 6] & 0x7F) << 21)
            | ((buf[start + 7] & 0x7F) << 14)
            | ((buf[start + 8] & 0x7F) << 7)
            | (buf[start + 9] & 0x7F)
        )
        # +10 bytes for the footer when the footer flag (0x10) is set
        start += 10 + size + (10 if (buf[start + 5] & 0x10) else 0)

    # ID3v1 tag at the back: the last 128 bytes, starting "TAG"
    if end - start >= 128 and buf[end - 128 : end - 125] == b"TAG":
        end -= 128

    # skip any junk before the first real frame
    while start < end and not frame_length(buf, start):
        start += 1

    # a first frame carrying "Xing"/"Info" (or "VBRI") holds no sound, only the
    # length of this one piece: drop it
    first = frame_length(buf, start)
    if first and start + first <= end:
        head = buf[start : start + min(first, 200)].decode("latin1")
        if _VBR_HEADER_RE.search(head):
            start += first

    return buf[start:end] if start < end else b""


def join_mp3(parts: list[bytes]) -> bytes:
    """Join several MP3 files into one valid MP3."""
    if len(parts) == 1:
        return bytes(parts[0])
    return b"".join(strip_mp3_wrapper(part) for part in parts)
