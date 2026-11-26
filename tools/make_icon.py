"""Generates a crisp multi-resolution Windows .ico (16, 32, 48, 64, 128, 256px) for OpenMixer Potato."""
import os
import struct
import zlib

os.makedirs("assets", exist_ok=True)


def make_png(size: int) -> bytes:
    w = h = size
    pixels = bytearray(w * h * 4)

    def set_px(x, y, r, g, b, a=255):
        if 0 <= x < w and 0 <= y < h:
            idx = (y * w + x) * 4
            pixels[idx] = r
            pixels[idx + 1] = g
            pixels[idx + 2] = b
            pixels[idx + 3] = a

    def fill_rect(x0, y0, x1, y1, r, g, b, a=255):
        for yy in range(max(0, int(y0)), min(h, int(y1))):
            for xx in range(max(0, int(x0)), min(w, int(x1))):
                set_px(xx, yy, r, g, b, a)

    def fill_circle(cx, cy, rad, r, g, b, a=255):
        r2 = rad * rad
        for yy in range(max(0, int(cy - rad - 1)), min(h, int(cy + rad + 2))):
            for xx in range(max(0, int(cx - rad - 1)), min(w, int(cx + rad + 2))):
                if (xx - cx) ** 2 + (yy - cy) ** 2 <= r2:
                    set_px(xx, yy, r, g, b, a)

    # Rounded dark slate console background
    rad = size * 0.18
    for y in range(h):
        for x in range(w):
            # Rounded corner check
            inside = True
            if x < rad and y < rad:
                inside = (x - rad) ** 2 + (y - rad) ** 2 <= rad * rad
            elif x >= w - rad and y < rad:
                inside = (x - (w - rad - 1)) ** 2 + (y - rad) ** 2 <= rad * rad
            elif x < rad and y >= h - rad:
                inside = (x - rad) ** 2 + (y - (h - rad - 1)) ** 2 <= rad * rad
            elif x >= w - rad and y >= h - rad:
                inside = (x - (w - rad - 1)) ** 2 + (y - (h - rad - 1)) ** 2 <= rad * rad
            if inside:
                # Subtle slate gradient
                t = y / float(h)
                r = int(46 - t * 14)
                g = int(62 - t * 18)
                b = int(78 - t * 20)
                # Border highlight
                edge = x < max(1, size // 24) or x >= w - max(1, size // 24) or y < max(1, size // 24) or y >= h - max(1, size // 24)
                if edge:
                    set_px(x, y, 88, 114, 140, 255)
                else:
                    set_px(x, y, r, g, b, 255)

    # Top orange accent bar (echoing the OPEN badge)
    fill_rect(size * 0.14, size * 0.12, size * 0.86, size * 0.21, 217, 83, 47, 255)

    # 3 Voicemeeter glowing fader tracks + mint/coral bars + circular thumbs
    cols = [
        (0.27, 0.45, (99, 219, 164)),  # Mint fader 1
        (0.50, 0.34, (234, 91, 79)),   # Coral boosted fader 2
        (0.73, 0.56, (99, 219, 164)),  # Mint fader 3
    ]
    y_top = size * 0.28
    y_bot = size * 0.86
    bar_w = max(1.5, size * 0.055)
    thumb_r = max(2.2, size * 0.095)

    for cx_f, val_f, (cr, cg, cb) in cols:
        cx = size * cx_f
        ky = size * val_f
        # Dark recessed groove
        fill_rect(cx - bar_w, y_top, cx + bar_w, y_bot, 18, 27, 36, 255)
        # Glowing level bar
        fill_rect(cx - bar_w * 0.72, ky, cx + bar_w * 0.72, y_bot - 1, cr, cg, cb, 255)
        # Circular glowing thumb
        fill_circle(cx, ky, thumb_r, cr, cg, cb, 255)
        fill_circle(cx, ky, thumb_r * 0.68, 42, 57, 72, 255)

    raw = bytearray()
    for y in range(h):
        raw.append(0)
        raw.extend(pixels[y * w * 4: (y + 1) * w * 4])

    def chunk(ctype, data):
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )


sizes = [16, 32, 48, 64, 128, 256]
pngs = [make_png(s) for s in sizes]

ico = bytearray()
ico.extend(struct.pack("<HHH", 0, 1, len(sizes)))  # ICONDIR
offset = 6 + 16 * len(sizes)
for s, data in zip(sizes, pngs):
    w_byte = 0 if s >= 256 else s
    h_byte = 0 if s >= 256 else s
    ico.extend(struct.pack("<BBBBHHII", w_byte, h_byte, 0, 0, 1, 32, len(data), offset))
    offset += len(data)
for data in pngs:
    ico.extend(data)

out_path = os.path.join("assets", "openmixer.ico")
with open(out_path, "wb") as f:
    f.write(ico)
print(f"Created {out_path} ({len(ico)} bytes)")
