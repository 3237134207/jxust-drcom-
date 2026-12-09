# -*- coding: utf-8 -*-
"""生成 exe / 快捷方式用的 app.ico：绿色圆点（和托盘图标同一套配色），纯标准库。"""

import struct
import sys
from pathlib import Path

# Windows 的 CI 控制台是 cp1252，直接 print 中文会 UnicodeEncodeError
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

COLORS = {
    "online": (0x40, 0xB0, 0x3F),   # RGB 绿
}
SIZES = (16, 24, 32, 48, 64, 128, 256)


def _dib(size: int, rgb: tuple[int, int, int]) -> bytes:
    r, g, b = rgb
    cx = (size - 1) / 2.0
    rad = size / 2.0 - max(size * 0.06, 0.6)
    rad2 = rad * rad
    # XOR 位图：32bpp，自下而上
    rows = []
    for y in range(size - 1, -1, -1):
        row = bytearray()
        for x in range(size):
            dx, dy = x - cx, y - cx
            if dx * dx + dy * dy <= rad2:
                row += bytes((b, g, r, 255))
            else:
                row += b"\x00\x00\x00\x00"
        rows.append(bytes(row))
    xor = b"".join(rows)
    # AND 掩码：1bpp，每行按 4 字节对齐，全 0（不透明交给 alpha）
    mask_row = ((size + 31) // 32) * 4
    and_mask = b"\x00" * (mask_row * size)
    header = struct.pack(
        "<IiiHHIIiiII",
        40,          # biSize
        size,        # biWidth
        size * 2,    # biHeight（XOR + AND 合起来）
        1,           # biPlanes
        32,          # biBitCount
        0,           # biCompression = BI_RGB
        len(xor) + len(and_mask),
        0, 0, 0, 0,
    )
    return header + xor + and_mask


def build(path: Path, rgb=COLORS["online"]) -> Path:
    images = [_dib(s, rgb) for s in SIZES]
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = len(header) + 16 * len(images)
    entries = b""
    for size, data in zip(SIZES, images):
        entries += struct.pack("<BBBBHHII",
                               size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    path.write_bytes(header + entries + b"".join(images))
    return path


if __name__ == "__main__":
    out = build(Path(__file__).resolve().parent / "app.ico")
    print("icon written:", out, out.stat().st_size, "bytes", "sizes:", SIZES)