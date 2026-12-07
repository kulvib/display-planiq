"""Strict bounded decoder; actual browser capture is exercised in CDP tests."""
import base64
from pathlib import Path
import struct
import sys
import zlib

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "client/runtime"))
from clientflow_runtime import browser_pixels as pixels


def chunk(kind, raw):
    return struct.pack(">I", len(raw)) + kind + raw + struct.pack(">I", zlib.crc32(kind + raw))


def png(*, uniform=False, width=128, height=72, filter_byte=0, extra=b""):
    first = bytes((0, 0, 0)) * (width // 2)
    second = bytes((0, 0, 0) if uniform else (200, 200, 200)) * (width - width // 2)
    scan = (bytes([filter_byte]) + first + second) * height + extra
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) \
        + chunk(b"IDAT", zlib.compress(scan)) + chunk(b"IEND", b"")


CLIP = {"width": 1920, "height": 1080}


def test_decoder_observes_actual_pixels_not_just_png_header():
    assert pixels.observe_png(base64.b64encode(png()).decode(), CLIP) == {
        "sample_width":128, "sample_height":72, "viewport_width":1920,
        "viewport_height":1080, "nonuniform":True}
    assert pixels.observe_png(base64.b64encode(png(uniform=True)).decode(), CLIP)["nonuniform"] is False


@pytest.mark.parametrize("raw", [b"", png()[:-1], png()+b"extra", png(width=513),
    png(width=32, height=18), png(height=128), png(filter_byte=5), png(extra=b"x")])
def test_bad_truncated_oversized_wrong_geometry_or_extra_data_cannot_pass(raw):
    with pytest.raises((ValueError, zlib.error)):
        pixels.observe_png(base64.b64encode(raw).decode(), CLIP)


def test_tampered_crc_and_invalid_viewport_are_denied():
    raw = bytearray(png())
    raw[29] ^= 1
    with pytest.raises(ValueError):
        pixels.observe_png(base64.b64encode(raw).decode(), CLIP)
    view = {"pageX":0, "pageY":0, "clientWidth":1920, "clientHeight":1080, "scale":1}
    assert pixels.clip_for_viewport({"cssVisualViewport":view})["scale"] == 128/1920
    for changes in ({"clientWidth":0},{"clientHeight":True},{"scale":2},{"pageX":float("inf")}):
        with pytest.raises(ValueError):
            pixels.clip_for_viewport({"cssVisualViewport":{**view, **changes}})


def test_bounded_png_matches_same_visual_challenge_not_generic_nonuniformity():
    marker="010011100101010110101001"
    width,height=480,202
    row=b"".join(bytes((192,32,32) if bit=="0" else (32,32,192))*20 for bit in marker)
    def encode(scan):
        raw=b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",struct.pack(">IIBBBBB",width,height,8,2,0,0,0)) \
            +chunk(b"IDAT",zlib.compress(scan))+chunk(b"IEND",b"")
        return base64.b64encode(raw).decode()
    clip={"width":2560,"height":1080}
    matching=pixels.observe_png(encode((b"\x00"+row)*height),clip,marker=marker)
    assert matching["marker_visible"] is True and matching["nonuniform"] is True
    assert not pixels.observe_png(encode((b"\x00"+row)*height),clip,marker="1"*24)["marker_visible"]
    mixed=(b"\x00"+row)*(height//2)+(b"\x00"+bytes((192,32,32))*width)*(height-height//2)
    assert not pixels.observe_png(encode(mixed),clip,marker=marker)["marker_visible"]
