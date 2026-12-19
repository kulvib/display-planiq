"""Content-free visual challenge for the actual fullscreen Shout surface.

Executed by the existing unprivileged kiosk capture worker. Only the match
against the synthetic challenge and nonuniformity leave the worker. No
screenshot, colors, arbitrary image hashes or decoded user content.
"""
import re

WIDTH = 480
HEIGHT = 270
BITS = 24
MAX_RAW_BYTES = 1024 * 1024


def packed_rgb(data, *, offset, stride):
    """Normalize one bounded 480x270 RGB plane using negotiated layout."""
    row_bytes = WIDTH * 3
    if (not isinstance(data, bytes) or not 0 < len(data) <= MAX_RAW_BYTES
            or type(offset) is not int or type(stride) is not int
            or not 0 <= offset <= 65536 or not row_bytes <= stride <= row_bytes + 256
            or offset + (HEIGHT - 1) * stride + row_bytes > len(data)):
        raise ValueError("Invalid visual RGB plane layout")
    return b"".join(data[offset + y * stride:offset + y * stride + row_bytes]
                    for y in range(HEIGHT))


def valid_marker(marker):
    return isinstance(marker, str) and re.fullmatch(r"[01]{24}", marker) is not None


def measure_pixels(pixels, *, width, height, stride, channels, marker):
    if (not valid_marker(marker) or (width, height) != (WIDTH, HEIGHT)
            or channels not in (3, 4) or not width * channels <= stride <= width * channels + 64
            or not (height - 1) * stride + width * channels <= len(pixels) <= height * stride):
        raise ValueError("Invalid visual challenge capture geometry")
    return measure_scaled_pixels(pixels,width=width,height=height,stride=stride,
                                 channels=channels,marker=marker)


def measure_scaled_pixels(pixels, *, width, height, stride, channels, marker, pointer_marker=None):
    """Match the same challenge on a proportionally scaled browser surface."""
    if (not valid_marker(marker) or (pointer_marker is not None and
            (not valid_marker(pointer_marker) or pointer_marker == marker)) or type(width) is not int or type(height) is not int
            or not 192 <= width <= 512 or not 64 <= height <= 512
            or channels not in (3,4) or not width*channels <= stride <= width*channels+64
            or not (height-1)*stride+width*channels <= len(pixels) <= height*stride):
        raise ValueError("Invalid scaled visual challenge geometry")
    def rgb(x, y):
        at = y * stride + x * channels
        return tuple(pixels[at:at+3])
    def bit(pixel):
        r, g, b = pixel
        if g < 95 and r > 115 and r - b > 80:
            return "0"
        if g < 95 and b > 115 and b - r > 80:
            return "1"
        return None
    # Match the entire random code at both ends of the fullscreen window.
    # The ordinary centered Shout label is intentionally outside these bands.
    def match(expected, rows):
        actual = []
        for i in range(BITS):
            x = (2 * i + 1) * width // (2 * BITS)
            values = [bit(rgb(x + dx, y)) for y in rows for dx in (-2,0,2)]
            if values[0] is None or any(v != values[0] for v in values):
                return False
            actual.append(values[0])
        return "".join(actual) == expected
    low = [255,255,255]
    high = [0,0,0]
    for y in range(4,height,8):
        for x in range(4,width,8):
            for i, v in enumerate(rgb(x,y)):
                low[i] = min(low[i],v)
                high[i] = max(high[i],v)
    result = {"marker_visible": match(marker, (height//8, 7*height//8)),
              "nonuniform": any(b-a >= 24 for a,b in zip(low,high,strict=True))}
    if pointer_marker is not None:
        result["pointer_marker_visible"] = match(pointer_marker, (3*height//8, 5*height//8))
    return result


def measure_jpeg(frame, marker):
    # GdkPixbuf is provided by the system GTK stack; import lazily so ordinary
    # Remote Desktop capture has no additional initialization dependency.
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf
    if not isinstance(frame, bytes) or not 0 < len(frame) <= 1024*1024:
        raise ValueError("Invalid bounded visual challenge JPEG")
    loader = GdkPixbuf.PixbufLoader.new_with_type("jpeg")
    loader.write(frame)
    loader.close()
    pixbuf = loader.get_pixbuf()
    if pixbuf is None or pixbuf.get_bits_per_sample() != 8:
        raise ValueError("Visual challenge image could not be decoded")
    return measure_pixels(pixbuf.get_pixels(), width=pixbuf.get_width(),
        height=pixbuf.get_height(), stride=pixbuf.get_rowstride(),
        channels=pixbuf.get_n_channels(), marker=marker)
