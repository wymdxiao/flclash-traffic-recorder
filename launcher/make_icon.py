"""Draw a multi-resolution, 32-bit Windows traffic monitor icon using the standard library."""

import math
import struct
from pathlib import Path


SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
TRACE = ((0.16, 0.59), (0.34, 0.59), (0.47, 0.31),
         (0.59, 0.69), (0.71, 0.43), (0.83, 0.43))


def distance(x, y, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = max(0, min(1, ((x - a[0]) * dx + (y - a[1]) * dy) / (dx * dx + dy * dy)))
    return math.hypot(x - a[0] - t * dx, y - a[1] - t * dy)


def color(x, y):
    # A rounded enamel tile, shaded from teal to midnight blue.
    dx, dy = abs(x - 0.5) - 0.27, abs(y - 0.5) - 0.27
    edge = math.hypot(max(dx, 0), max(dy, 0)) + min(max(dx, dy), 0) - 0.20
    if edge > 0:
        return None
    if edge > -0.024:
        return (46, 117, 128)
    if math.hypot(x - 0.83, y - 0.43) <= 0.055:
        return (255, 206, 108)
    if any(distance(x, y, a, b) <= 0.041 for a, b in zip(TRACE, TRACE[1:])):
        return (152, 255, 225)
    light = (1 - y) * (1 - 0.65 * x)
    return (int(12 + 12 * light), int(32 + 55 * light), int(56 + 38 * light))


def bitmap(size):
    grid = 4 if size <= 48 else 2
    offsets = [(n + 0.5) / grid for n in range(grid)]
    pixels = bytearray()
    mask = bytearray(((size + 31) // 32) * 4 * size)
    for row in range(size):
        y = size - 1 - row  # DIB and AND mask are both bottom-up.
        for x in range(size):
            samples = [rgb for oy in offsets for ox in offsets
                       if (rgb := color((x + ox) / size, (y + oy) / size)) is not None]
            if samples:
                r, g, b = (round(sum(channel) / len(samples)) for channel in zip(*samples))
                pixels.extend((b, g, r, round(255 * len(samples) / (grid * grid))))
            else:
                pixels.extend(bytes(4))
                mask[row * (len(mask) // size) + x // 8] |= 0x80 >> (x % 8)
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, len(pixels), 0, 0, 0, 0)
    return header + pixels + mask


def main():
    entries = bytearray()
    images = bytearray()
    start = 6 + 16 * len(SIZES)
    for size in SIZES:
        data = bitmap(size)
        entries.extend(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32,
                                   len(data), start + len(images)))
        images.extend(data)
    Path(__file__).with_name("app.ico").write_bytes(struct.pack("<HHH", 0, 1, len(SIZES)) + entries + images)


if __name__ == "__main__":
    main()
