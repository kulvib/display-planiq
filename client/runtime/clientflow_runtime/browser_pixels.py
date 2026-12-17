"""Bounded RGB/RGBA PNG observation of a Chrome compositor surface.

No screenshot, digest, text or colour values leave this process. This is a
software surface observation, not a physical monitor or content semantics proof.
"""
from __future__ import annotations

import base64
import math
import struct
import zlib

MAX_DIMENSION = 512
MAX_PNG_BYTES = 1100000
MAX_BASE64_BYTES = 4 * ((MAX_PNG_BYTES + 2) // 3)
SAMPLE_DIMENSION = 128


def require(condition):
    if not condition:
        raise ValueError("Invalid bounded browser surface")


def clip_for_viewport(metrics):
    viewport = metrics["cssVisualViewport"]
    x, y, width, height, scale = (viewport[k] for k in
        ("pageX", "pageY", "clientWidth", "clientHeight", "scale"))
    require(all(type(v) in (int, float) and math.isfinite(v)
                for v in (x, y, width, height, scale)))
    require(0 <= x <= 10000000 and 0 <= y <= 10000000
            and 32 <= width <= 16384 and 32 <= height <= 16384
            and width == int(width) and height == int(height) and scale == 1)
    ratio = min(1.0, SAMPLE_DIMENSION / max(width, height))
    return {"x": x, "y": y, "width": int(width), "height": int(height), "scale": ratio}


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    return a if pa <= pb and pa <= pc else b if pb <= pc else c


def observe_png(encoded, clip, *, marker=None, previous_marker=None):
    # The previous marker is diagnostic only and never replaces the expected one.
    if previous_marker is not None:
        from .remote_desktop_visual_pattern import valid_marker
        require(marker is not None and valid_marker(previous_marker) and previous_marker != marker)
    """Strictly decode the bounded screenshot; optionally match a visual challenge."""
    if marker is not None:
        from .remote_desktop_visual_pattern import valid_marker, measure_scaled_pixels
        require(valid_marker(marker))
    require(isinstance(encoded, str) and 0 < len(encoded) <= MAX_BASE64_BYTES)
    raw = base64.b64decode(encoded, validate=True)
    require(len(raw) <= MAX_PNG_BYTES and raw.startswith(b"\x89PNG\r\n\x1a\n"))
    offset = 8
    header = None
    compressed = bytearray()
    ended = False
    data_ended = False
    while offset + 12 <= len(raw):
        length, kind = struct.unpack_from(">I4s", raw, offset)
        require(length <= MAX_PNG_BYTES and offset + 12 + length <= len(raw))
        data = raw[offset + 8:offset + 8 + length]
        crc = struct.unpack_from(">I", raw, offset + 8 + length)[0]
        require(zlib.crc32(kind + data) == crc)
        offset += length + 12
        if header is None:
            require(kind == b"IHDR" and length == 13)
            width, height, depth, colour, compression, filtering, interlace = struct.unpack(">IIBBBBB", data)
            require(16 <= width <= MAX_DIMENSION and 16 <= height <= MAX_DIMENSION
                    and depth == 8 and colour in (2, 6) and compression == filtering == interlace == 0)
            header = (width, height, 3 if colour == 2 else 4)
        elif kind == b"IDAT":
            require(not data_ended)
            compressed.extend(data)
        elif kind == b"IEND":
            require(length == 0 and bool(compressed) and offset == len(raw))
            ended = True
            break
        else:
            require(bool(kind[0] & 32))  # unknown critical chunk is not supported
            data_ended = data_ended or bool(compressed)
    require(ended and header is not None)
    width, height, channels = header
    require(abs(width * clip["height"] - height * clip["width"])
            <= 2 * max(clip["width"], clip["height"]))
    target = min(480 if marker is not None else SAMPLE_DIMENSION,
                 max(clip["width"], clip["height"]))
    require(target - 1 <= max(width, height) <= min(MAX_DIMENSION, 4 * target + 1))
    stride = width * channels
    expected = height * (stride + 1)
    decompressor = zlib.decompressobj()
    scan = decompressor.decompress(compressed, expected + 1)
    require(len(scan) == expected and decompressor.eof and not decompressor.unused_data
            and not decompressor.unconsumed_tail)
    previous = bytearray(stride)
    low = [255, 255, 255]
    high = [0, 0, 0]
    challenge_pixels = bytearray() if marker is not None else None
    for i in range(height):
        start = i * (stride + 1)
        method = scan[start]
        require(method <= 4)
        row = bytearray(scan[start + 1:start + 1 + stride])
        for j in range(stride):
            a = row[j - channels] if j >= channels else 0
            b = previous[j]
            c = previous[j - channels] if j >= channels else 0
            predict = (0, a, b, (a + b) // 2, _paeth(a, b, c))[method]
            row[j] = (row[j] + predict) & 255
            if j % channels < 3:
                channel = j % channels
                low[channel] = min(low[channel], row[j])
                high[channel] = max(high[channel], row[j])
            else:
                require(row[j] == 255)  # transparent pixels do not prove visible content
        if challenge_pixels is not None:
            challenge_pixels.extend(row)
        previous = row
    result = {"sample_width": width, "sample_height": height,
              "viewport_width": clip["width"], "viewport_height": clip["height"],
              "nonuniform": any(b - a >= 16 for a, b in zip(low, high, strict=True))}
    if challenge_pixels is not None:
        result.update(measure_scaled_pixels(challenge_pixels,width=width,height=height,
                      stride=stride,channels=channels,marker=marker))
        if previous_marker is not None:
            result["previous_marker_visible"] = measure_scaled_pixels(challenge_pixels,
                width=width,height=height,stride=stride,channels=channels,
                marker=previous_marker)["marker_visible"]
    return result
