#!/usr/bin/env python3
"""Generate deterministic PNG fixtures and independent expected outputs.

Run from the repo root:  python3 scripts/gen_fixtures.py

The encoder and the independent decoder below are written as inverses of each
other over the PNG spec (no PIL; Python stdlib struct + zlib only). The script
writes committed fixtures, `tests/fixtures/expectations.json`, and
`tests/fixtures/NOTES.md`; expectations are computed by decoding the emitted
fixture bytes with the independent decoder, never by trusting encoder state.
"""
import hashlib
import json
import os
import shutil
import struct
import zlib

SIG = b"\x89PNG\r\n\x1a\n"
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests", "fixtures")


def chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def filter_row(prev, cur, bpp, f):
    out = bytearray(len(cur))
    for i in range(len(cur)):
        a = cur[i - bpp] if i >= bpp else 0
        b = prev[i] if prev else 0
        c = prev[i - bpp] if (prev and i >= bpp) else 0
        if f == 0:
            v = cur[i]
        elif f == 1:
            v = cur[i] - a
        elif f == 2:
            v = cur[i] - b
        elif f == 3:
            v = cur[i] - ((a + b) >> 1)
        elif f == 4:
            v = cur[i] - paeth(a, b, c)
        else:
            raise ValueError(f)
        out[i] = v & 255
    return bytes(out)


def bpp_for(color_type, bit_depth):
    """PNG filter distance: max(1, ceil(bits_per_pixel / 8))."""
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color_type, 1)
    bits = channels * bit_depth
    return max(1, (bits + 7) // 8)


def encode_png(w, h, color_type, rows, filters, extra_chunks=(), bit_depth=8, interlace=0, post=b""):
    """rows: list of raw scanline bytes (no filter byte). filters: list of filter ids per row."""
    bpp = bpp_for(color_type, bit_depth)
    raw = bytearray()
    prev = None
    for y, cur in enumerate(rows):
        f = filters[y]
        raw.append(f)
        raw += filter_row(prev, cur, bpp, f)
        prev = cur
    ihdr = struct.pack(">IIBBBBB", w, h, bit_depth, color_type, 0, 0, interlace)
    parts = [SIG, chunk(b"IHDR", ihdr)]
    parts += list(extra_chunks)
    parts.append(chunk(b"IDAT", zlib.compress(bytes(raw), 9)))
    parts.append(chunk(b"IEND", b""))
    parts.append(post)
    return b"".join(parts)


def pack_samples(samples, depth):
    """MSB-first packing of sub-byte samples; unused low bits in the last byte are 0."""
    if depth == 8:
        return bytes(samples)
    out = bytearray()
    acc = 0
    nbits = 0
    mask = (1 << depth) - 1
    for v in samples:
        acc = (acc << depth) | (v & mask)
        nbits += depth
        while nbits >= 8:
            nbits -= 8
            out.append((acc >> nbits) & 0xFF)
    if nbits > 0:
        out.append((acc << (8 - nbits)) & 0xFF)
    return bytes(out)


def sample_rows(values, depth):
    return [pack_samples(row, depth) for row in values]


def rgb_pixels(w, h):
    rows = []
    for y in range(h):
        row = bytearray()
        for x in range(w):
            row += bytes([
                (x * 31 + y * 17 + 5) & 255,
                (x * 7 + y * 53 + 11) & 255,
                (x * 13 + y * 29 + 23) & 255,
            ])
        rows.append(bytes(row))
    return rows


def rgba_pixels(w, h):
    rows = []
    for y in range(h):
        row = bytearray()
        for x in range(w):
            row += bytes([
                (x * 31 + y * 17 + 5) & 255,
                (x * 7 + y * 53 + 11) & 255,
                (x * 13 + y * 29 + 23) & 255,
                (40 + x * 9 + y * 21) & 255,
            ])
        rows.append(bytes(row))
    return rows


def grey_pixels(w, h, depth):
    """Deterministic greyscale sample rows packed at `depth` (1/2/4/8)."""
    limit = 1 << depth
    rows = []
    for y in range(h):
        vals = []
        for x in range(w):
            if depth == 8:
                vals.append((x * 37 + y * 53 + 11) & 255)
            else:
                vals.append((x * 3 + y * 5 + 1) % limit)
        rows.append(vals)
    return rows


def grey_alpha_pixels(w, h):
    rows = []
    for y in range(h):
        row = bytearray()
        for x in range(w):
            g = (x * 37 + y * 53 + 9) & 255
            a = (x * 29 + y * 17 + 60) & 255
            if (x + y) % 5 == 0:
                a = 0
            elif (x + y) % 5 == 2:
                a = 255
            row += bytes([g, a])
        rows.append(bytes(row))
    return rows


def rgb_trns_pixels(w, h, key=(0x12, 0x34, 0x56)):
    rows = []
    for y in range(h):
        row = bytearray()
        for x in range(w):
            k = (x * 3 + y * 5) % 4
            if k == 0:
                px = key
            elif k == 1:
                px = (key[0], key[1], (key[2] + 1) & 255)
            elif k == 2:
                px = (key[0], (key[1] + 1) & 255, key[2])
            else:
                px = (
                    (x * 31 + y * 17 + 5) & 255,
                    (x * 7 + y * 53 + 11) & 255,
                    (x * 13 + y * 29 + 23) & 255,
                )
            row += bytes(px)
        rows.append(bytes(row))
    return rows


# ---------------- independent decoder (expectations only) ----------------

def decode_png(data):
    """Independent pure-Python PNG decoder for the supported subset.

    Validates framing/CRC/PLTE/tRNS rules, inflates, unfilters with the PNG
    bpp rule, and expands to RGBA8: colour types 0/2/3/4/6 at supported depths.
    """
    if len(data) < 8 or data[:8] != SIG:
        raise ValueError("signature")
    pos = 8
    idat = bytearray()
    w = h = ct = bd = None
    palette = None
    trns = None
    saw_iend = False
    while pos + 12 <= len(data):
        (clen,) = struct.unpack(">I", data[pos:pos + 4])
        tag = data[pos + 4:pos + 8]
        if pos + 12 + clen > len(data):
            raise ValueError("truncated")
        body = data[pos + 8:pos + 8 + clen]
        (crc,) = struct.unpack(">I", data[pos + 8 + clen:pos + 12 + clen])
        assert crc == (zlib.crc32(tag + body) & 0xFFFFFFFF), "crc"
        if tag == b"IHDR":
            w, h, bd, ct, cm, fm, il = struct.unpack(">IIBBBBB", body)
            assert ct in (0, 2, 3, 4, 6)
            assert cm == 0 and fm == 0 and il == 0
            allowed = {0: (1, 2, 4, 8), 2: (8,), 3: (1, 2, 4, 8), 4: (8,), 6: (8,)}
            assert bd in allowed[ct]
        elif tag == b"PLTE":
            assert palette is None, "duplicate PLTE"
            assert len(body) % 3 == 0 and 0 < len(body) <= 768
            palette = body
        elif tag == b"tRNS":
            assert trns is None, "duplicate tRNS"
            trns = body
        elif tag == b"IDAT":
            idat += body
        elif tag == b"IEND":
            saw_iend = True
            break
        else:
            assert tag[0] & 0x20, "unknown critical chunk"
        pos += 12 + clen
    assert saw_iend and w and h and len(idat) > 0

    # chunk presence / tRNS rules
    if ct == 3:
        assert palette is not None, "missing PLTE"
        palette_entries = len(palette) // 3
        if trns is not None:
            assert 0 < len(trns) <= palette_entries, "tRNS length"
    elif ct == 0:
        assert palette is None, "PLTE forbidden for greyscale"
        if trns is not None:
            assert len(trns) == 2, "tRNS length"
            assert struct.unpack(">H", trns)[0] <= (1 << bd) - 1, "tRNS value"
    elif ct == 2:
        if trns is not None:
            assert len(trns) == 6, "tRNS length"
            for at in (0, 2, 4):
                assert struct.unpack(">H", trns[at:at + 2])[0] <= 255, "tRNS value"
    elif ct == 4:
        assert palette is None, "PLTE forbidden for grey+alpha"
        assert trns is None, "tRNS forbidden for grey+alpha"
    else:
        assert trns is None, "tRNS forbidden for RGBA"

    raw = zlib.decompress(bytes(idat))
    bits = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ct] * bd
    stride = (w * bits + 7) // 8
    bpp = max(1, (bits + 7) // 8)
    assert len(raw) == h * (stride + 1), "raw size"
    out = bytearray(h * stride)
    for y in range(h):
        base = y * (stride + 1)
        f = raw[base]
        assert 0 <= f <= 4, "filter"
        line = raw[base + 1:base + 1 + stride]
        for i in range(stride):
            a = out[y * stride + i - bpp] if i >= bpp else 0
            b = out[(y - 1) * stride + i] if y > 0 else 0
            c = out[(y - 1) * stride + i - bpp] if (y > 0 and i >= bpp) else 0
            v = line[i]
            if f == 1:
                v += a
            elif f == 2:
                v += b
            elif f == 3:
                v += (a + b) >> 1
            elif f == 4:
                v += paeth(a, b, c)
            out[y * stride + i] = v & 255

    def sample(row_base, x):
        if bd == 8:
            return out[row_base + x]
        bit = x * bd
        byte_at = row_base + bit // 8
        shift = 8 - bd - (bit % 8)
        return (out[byte_at] >> shift) & ((1 << bd) - 1)

    rgba = bytearray()
    if ct == 6:
        rgba = bytearray(out)
    elif ct == 2:
        key = None if trns is None else struct.unpack(">HHH", trns)
        assert key is None or all(v <= 255 for v in key)
        for i in range(0, len(out), 3):
            r, g, b = out[i], out[i + 1], out[i + 2]
            alpha = 0 if key is not None and (r, g, b) == key else 255
            rgba += bytes([r, g, b, alpha])
    elif ct == 4:
        for i in range(0, len(out), 2):
            g, a = out[i], out[i + 1]
            rgba += bytes([g, g, g, a])
    elif ct == 0:
        key = None if trns is None else struct.unpack(">H", trns)[0]
        assert key is None or key <= (1 << bd) - 1
        factor = {1: 255, 2: 85, 4: 17, 8: 1}[bd]
        for y in range(h):
            for x in range(w):
                s = sample(y * stride, x)
                g = s * factor
                alpha = 0 if key is not None and s == key else 255
                rgba += bytes([g, g, g, alpha])
    else:
        entries = len(palette) // 3
        alphas = trns if trns is not None else b""
        for y in range(h):
            for x in range(w):
                idx = sample(y * stride, x)
                assert idx < entries, "palette index"
                r, g, b = palette[idx * 3:idx * 3 + 3]
                alpha = alphas[idx] if idx < len(alphas) else 255
                rgba += bytes([r, g, b, alpha])
    return w, h, bytes(rgba)


def fnv1a64(b):
    h = 0xCBF29CE484222325
    for x in b:
        h ^= x
        h = (h * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h


def sha256(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def main():
    os.makedirs(OUT, exist_ok=True)
    made = {}

    def put(name, data):
        with open(os.path.join(OUT, name), "wb") as fh:
            fh.write(data)
        made[name] = data

    # Remove stale fixtures that named features now supported.
    for stale in ("unsupported-grey.png", "unsupported-palette.png",
                  "unsupported-plte-rgb.png", "unsupported-trns.png"):
        p = os.path.join(OUT, stale)
        if os.path.exists(p):
            os.remove(p)

    # ---- supported: RGB / RGBA (unchanged fixtures) ----
    put("rgb-filters-8x8.png", encode_png(8, 8, 2, rgb_pixels(8, 8), [y % 5 for y in range(8)]))
    put("rgba-filters-8x8.png", encode_png(8, 8, 6, rgba_pixels(8, 8), [y % 5 for y in range(8)]))
    for f in range(5):
        put(f"rgb-filter{f}.png", encode_png(4, 4, 2, rgb_pixels(4, 4), [f] * 4))
    put("rgba-filter4.png", encode_png(4, 4, 6, rgba_pixels(4, 4), [4] * 4))

    # ---- supported: palette (colour type 3), depths 1/2/4/8 ----
    filters5 = [0, 1, 2, 3, 4]
    pal4 = [
        (16, 32, 48), (224, 64, 80), (48, 192, 96), (112, 128, 240),
        (255, 255, 0), (0, 170, 136), (170, 85, 17), (34, 51, 68),
    ]
    plte4 = b"".join(bytes(c) for c in pal4)
    idx4 = [
        [0, 1, 2, 3, 0],
        [4, 5, 4, 1, 6],
        [7, 2, 7, 3, 5],
        [1, 1, 0, 4, 2],
        [3, 6, 5, 7, 4],
    ]
    put("palette-4bit.png", encode_png(
        5, 5, 3, sample_rows(idx4, 4), filters5, bit_depth=4,
        extra_chunks=[chunk(b"PLTE", plte4)]))
    trns4 = bytes([0, 128, 255, 64, 255])
    put("palette-4bit-trns.png", encode_png(
        5, 5, 3, sample_rows(idx4, 4), filters5, bit_depth=4,
        extra_chunks=[chunk(b"PLTE", plte4), chunk(b"tRNS", trns4)]))

    pal8 = [
        (5, 10, 15), (250, 20, 30), (20, 240, 40),
        (40, 50, 250), (240, 230, 10), (120, 60, 180),
    ]
    plte8 = b"".join(bytes(c) for c in pal8)
    idx8 = [
        [0, 1, 2, 3, 0],
        [4, 5, 4, 1, 2],
        [3, 3, 0, 5, 1],
        [2, 4, 5, 0, 3],
        [1, 5, 2, 4, 0],
    ]
    put("palette-8bit.png", encode_png(
        5, 5, 3, sample_rows(idx8, 8), filters5,
        extra_chunks=[chunk(b"PLTE", plte8)]))
    trns8 = bytes([0, 128, 255, 200, 64, 180])
    put("palette-8bit-trns.png", encode_png(
        5, 5, 3, sample_rows(idx8, 8), filters5,
        extra_chunks=[chunk(b"PLTE", plte8), chunk(b"tRNS", trns8)]))

    pal1 = [(10, 20, 30), (240, 200, 160)]
    idx1 = [
        [0, 1, 0, 1, 0],
        [1, 1, 0, 0, 1],
        [0, 0, 0, 1, 1],
        [1, 0, 1, 0, 1],
        [0, 1, 1, 1, 0],
    ]
    put("palette-1bit.png", encode_png(
        5, 5, 3, sample_rows(idx1, 1), filters5, bit_depth=1,
        extra_chunks=[chunk(b"PLTE", b"".join(bytes(c) for c in pal1))]))

    pal2 = [(0, 0, 0), (85, 0, 0), (0, 170, 0), (0, 0, 255)]
    idx2 = [
        [0, 1, 2, 3, 0],
        [3, 2, 1, 0, 3],
        [1, 1, 2, 2, 0],
        [0, 3, 0, 3, 1],
        [2, 0, 1, 3, 2],
    ]
    put("palette-2bit.png", encode_png(
        5, 5, 3, sample_rows(idx2, 2), filters5, bit_depth=2,
        extra_chunks=[chunk(b"PLTE", b"".join(bytes(c) for c in pal2))]))

    # ---- supported: greyscale (colour type 0), depths 1/2/4/8 (+ tRNS) ----
    g1 = [
        [0, 1, 0, 1, 0],
        [1, 0, 0, 1, 1],
        [0, 0, 1, 0, 1],
        [1, 1, 1, 0, 0],
        [0, 1, 1, 0, 1],
    ]
    put("grey-1bit.png", encode_png(5, 5, 0, sample_rows(g1, 1), filters5, bit_depth=1))

    g2 = [
        [0, 1, 2, 3, 0],
        [3, 2, 1, 0, 3],
        [0, 3, 1, 2, 1],
        [2, 0, 3, 1, 0],
        [1, 2, 0, 3, 2],
    ]
    put("grey-2bit.png", encode_png(5, 5, 0, sample_rows(g2, 2), filters5, bit_depth=2))

    g4 = [
        [0, 1, 2, 4, 8],
        [15, 14, 12, 11, 7],
        [3, 5, 6, 9, 10],
        [13, 11, 8, 4, 2],
        [1, 15, 0, 7, 14],
    ]
    put("grey-4bit.png", encode_png(5, 5, 0, sample_rows(g4, 4), filters5, bit_depth=4))

    g8 = [
        [0, 1, 17, 85, 170],
        [255, 254, 200, 100, 50],
        [12, 34, 56, 78, 90],
        [123, 145, 167, 189, 210],
        [231, 219, 187, 133, 42],
    ]
    put("grey-8bit.png", encode_png(5, 5, 0, sample_rows(g8, 8), filters5))

    g4t = [
        [5, 1, 5, 4, 8],
        [15, 5, 12, 11, 7],
        [3, 5, 6, 9, 10],
        [13, 11, 8, 4, 5],
        [1, 15, 5, 7, 14],
    ]
    put("grey-4bit-trns.png", encode_png(
        5, 5, 0, sample_rows(g4t, 4), filters5, bit_depth=4,
        extra_chunks=[chunk(b"tRNS", struct.pack(">H", 5))]))

    g8t = [
        [0, 123, 17, 85, 170],
        [255, 123, 200, 123, 50],
        [12, 34, 56, 78, 90],
        [123, 145, 167, 189, 210],
        [231, 219, 187, 133, 123],
    ]
    put("grey-8bit-trns.png", encode_png(
        5, 5, 0, sample_rows(g8t, 8), filters5,
        extra_chunks=[chunk(b"tRNS", struct.pack(">H", 123))]))

    # ---- supported: grey+alpha (colour type 4, depth 8) ----
    put("grey-alpha-8bit.png", encode_png(5, 5, 4, grey_alpha_pixels(5, 5), filters5))

    # ---- supported: RGB tRNS key (colour type 2, depth 8) and ignored PLTE ----
    rgb_key = (0x12, 0x34, 0x56)
    put("rgb-trns.png", encode_png(
        5, 5, 2, rgb_trns_pixels(5, 5, rgb_key), filters5,
        extra_chunks=[chunk(b"tRNS", struct.pack(">HHH", *rgb_key))]))
    put("rgb-with-plte.png", encode_png(
        5, 5, 2, rgb_pixels(5, 5), filters5,
        extra_chunks=[chunk(b"PLTE", plte8[:18])]))

    # ---- rejection fixtures ----
    put("unsupported-16bit.png", encode_png(4, 4, 2, [b"\x00" * 24 for _ in range(4)], [0] * 4, bit_depth=16))
    put("unsupported-interlaced.png", encode_png(4, 4, 2, rgb_pixels(4, 4), [0] * 4, interlace=1))
    put("unsupported-color-type.png", encode_png(
        4, 4, 5, [b"\x00" * 4 for _ in range(4)], [0] * 4))
    put("unsupported-bitdepth-rgb4.png", encode_png(
        4, 4, 2, [b"\x00" * 6 for _ in range(4)], [0] * 4, bit_depth=4))

    idx8_rows = sample_rows(idx8, 8)
    put("bad-palette-missing-plte.png", encode_png(5, 5, 3, idx8_rows, filters5))
    put("bad-plte-len.png", encode_png(
        5, 5, 3, idx8_rows, filters5,
        extra_chunks=[chunk(b"PLTE", b"\x01\x02\x03\x04")]))
    put("bad-plte-grey.png", encode_png(
        5, 5, 0, sample_rows(g8, 8), filters5,
        extra_chunks=[chunk(b"PLTE", b"\x01\x02\x03\x04\x05\x06")]))
    put("duplicate-plte.png", encode_png(
        5, 5, 3, idx8_rows, filters5,
        extra_chunks=[chunk(b"PLTE", plte8[:6]), chunk(b"PLTE", plte8[:6])]))
    put("bad-trns-rgba.png", encode_png(
        5, 5, 6, rgba_pixels(5, 5), filters5,
        extra_chunks=[chunk(b"tRNS", b"\x00\x01" * 3)]))
    put("bad-trns-grey-alpha.png", encode_png(
        5, 5, 4, grey_alpha_pixels(5, 5), filters5,
        extra_chunks=[chunk(b"tRNS", b"\x00\x01")]))
    put("bad-trns-rgb-len.png", encode_png(
        5, 5, 2, rgb_pixels(5, 5), filters5,
        extra_chunks=[chunk(b"tRNS", b"\x00\x01\x00\x02")]))
    put("bad-trns-palette-long.png", encode_png(
        5, 5, 3, idx8_rows, filters5,
        extra_chunks=[chunk(b"PLTE", plte8[:6]), chunk(b"tRNS", b"\x00\x40\xff")]))
    put("bad-trns-palette-empty.png", encode_png(
        5, 5, 3, idx8_rows, filters5,
        extra_chunks=[chunk(b"PLTE", plte8[:6]), chunk(b"tRNS", b"")]))
    put("duplicate-trns.png", encode_png(
        5, 5, 2, rgb_pixels(5, 5), filters5,
        extra_chunks=[chunk(b"tRNS", struct.pack(">HHH", 1, 2, 3)),
                      chunk(b"tRNS", struct.pack(">HHH", 1, 2, 3))]))
    put("bad-trns-value-grey.png", encode_png(
        5, 5, 0, sample_rows(g1, 1), filters5, bit_depth=1,
        extra_chunks=[chunk(b"tRNS", struct.pack(">H", 2))]))
    put("bad-trns-value-rgb.png", encode_png(
        5, 5, 2, rgb_pixels(5, 5), filters5,
        extra_chunks=[chunk(b"tRNS", struct.pack(">HHH", 0x12, 0x100, 0x56))]))
    bad_index_rows = [[0, 1, 3, 2, 0]] + idx2[1:]
    put("bad-palette-index.png", encode_png(
        5, 5, 3, sample_rows(bad_index_rows, 2), filters5, bit_depth=2,
        extra_chunks=[chunk(b"PLTE", b"".join(bytes(c) for c in pal2[:2]))]))

    # ---- malformed but parseable/CRC-valid structures (unchanged) ----
    good = encode_png(4, 4, 2, rgb_pixels(4, 4), [0] * 4)
    # bad-crc: corrupt IHDR CRC byte
    bad_crc = bytearray(good)
    bad_crc[29] ^= 0xFF
    put("bad-crc.png", bytes(bad_crc))
    # bad-filter: valid zlib stream whose first filter byte is 9
    bad_raw = bytearray()
    bad_raw.append(9)
    bad_raw += bytes(12)
    for _ in range(3):
        bad_raw.append(0)
        bad_raw += bytes(12)
    bad_filter = SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(bytes(bad_raw), 9)) + chunk(b"IEND", b"")
    put("bad-filter.png", bad_filter)
    # bad-zlib: IDAT body replaced with garbage, CRC recomputed
    garbage = b"\x78\x9c\x00\x01\x02\x03" + b"\xff" * 8
    bad_zlib = SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0)) + \
        chunk(b"IDAT", garbage) + chunk(b"IEND", b"")
    put("bad-zlib.png", bad_zlib)
    # bad-rawsize: valid zlib stream with one scanline missing
    short_raw = b"".join(bytes([0]) + bytes(12) for _ in range(3))
    bad_rawsize = SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(short_raw, 9)) + chunk(b"IEND", b"")
    put("bad-rawsize.png", bad_rawsize)
    # too-large: dimensions whose scanline buffer exceeds the 256 MiB ceiling
    too_large = SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", 100000, 100000, 8, 2, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(b"", 9)) + chunk(b"IEND", b"")
    put("too-large.png", too_large)
    # bad-adler: flip the last byte of the zlib Adler-32 trailer, recompute chunk CRC
    enc = encode_png(4, 4, 2, rgb_pixels(4, 4), [0] * 4)
    pos = 8
    parts = []
    while pos + 8 <= len(enc):
        (cl,) = struct.unpack(">I", enc[pos:pos + 4])
        tag = enc[pos + 4:pos + 8]
        body = bytearray(enc[pos + 8:pos + 8 + cl])
        if tag == b"IDAT":
            body[-1] ^= 0xFF
        parts.append(chunk(tag, bytes(body)))
        if tag == b"IEND":
            break
        pos += 12 + cl
    put("bad-adler.png", SIG + b"".join(parts))
    # missing-iend / missing-idat
    ihdr_chunk = chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
    idat_chunk = chunk(b"IDAT", zlib.compress(bytes(b"".join(bytes([0]) + r for r in [b"\x00" * 12] * 4)), 9))
    put("missing-iend.png", SIG + ihdr_chunk + idat_chunk)
    put("missing-idat.png", SIG + ihdr_chunk + chunk(b"IEND", b""))
    # truncated chunk header: SIG + IHDR + 5 bytes
    put("truncated.png", good[:33 + 8 + 5])

    # real fixtures: copy from skiesabove verification output
    real_src = "/Users/alejandrodelvillar/Projects/skiesabove/native/out/verify"
    for name in ("browser-day.png", "native-day.png"):
        shutil.copyfile(os.path.join(real_src, name), os.path.join(OUT, name))
        made[name] = open(os.path.join(OUT, name), "rb").read()

    # expectations for supported fixtures
    supported = [
        "rgb-filters-8x8.png",
        "rgba-filters-8x8.png",
        "rgb-filter0.png",
        "rgb-filter1.png",
        "rgb-filter2.png",
        "rgb-filter3.png",
        "rgb-filter4.png",
        "rgba-filter4.png",
        "palette-1bit.png",
        "palette-2bit.png",
        "palette-4bit.png",
        "palette-4bit-trns.png",
        "palette-8bit.png",
        "palette-8bit-trns.png",
        "grey-1bit.png",
        "grey-2bit.png",
        "grey-4bit.png",
        "grey-8bit.png",
        "grey-4bit-trns.png",
        "grey-8bit-trns.png",
        "grey-alpha-8bit.png",
        "rgb-trns.png",
        "rgb-with-plte.png",
        "browser-day.png",
        "native-day.png",
    ]
    report = {}
    for name in supported:
        w, h, rgba = decode_png(made[name])
        report[name] = {
            "w": w,
            "h": h,
            "raw_bytes": len(made[name]),
            "sha256": hashlib.sha256(made[name]).hexdigest(),
            "rgba_len": len(rgba),
            "fnv1a64": f"0x{fnv1a64(rgba):016x}",
            "rgba_hex": rgba.hex() if w * h <= 25 else None,
            "pixel_0_0": list(rgba[0:4]),
            "pixel_last": list(rgba[(w * h - 1) * 4:(w * h) * 4]),
        }
    print(json.dumps(report, indent=2))

    notes = ["# Fixture provenance", ""]
    notes.append("All fixtures are generated by `scripts/gen_fixtures.py` (Python stdlib only — `struct` + `zlib`;")
    notes.append("no PIL). The script writes the PNG bytes, decodes each supported fixture with its own")
    notes.append("independent pure-Python decoder (independent of the Blood codec), and writes")
    notes.append("`expectations.json` + this table. Expected RGBA values below are computed by that decoder.")
    notes.append("")
    notes.append("Regenerate from the repo root:")
    notes.append("")
    notes.append("```sh")
    notes.append("python3 scripts/gen_fixtures.py")
    notes.append("```")
    notes.append("")
    notes.append("Fixture families:")
    notes.append("")
    notes.append("- `rgb-*`, `rgba-*`: filters 0–4, 4x4 and 8x8 (colour types 2 and 6, depth 8).")
    notes.append("- `palette-*`: colour type 3 at depths 1/2/4/8, width 5 (odd width for sub-byte packing),")
    notes.append("  rows cycle filters 0–4; `*-trns` variants cover alpha 0/partial and default 255 for entries past tRNS.")
    notes.append("- `grey-*`: colour type 0 at depths 1/2/4/8, width 5, filters 0–4; `*-trns` carry 2-byte sample keys.")
    notes.append("- `grey-alpha-8bit`: colour type 4, depth 8.")
    notes.append("- `rgb-trns`: colour type 2 with a 6-byte RGB transparency key (exact hits and near-misses).")
    notes.append("- `rgb-with-plte`: colour type 2 carrying a valid PLTE, which is ignored per PNG spec.")
    notes.append("")
    notes.append("| fixture | bytes | sha256 | dimensions | rgba bytes | FNV-1a 64 of RGBA |")
    notes.append("| --- | --- | --- | --- | --- | --- |")
    for name in supported:
        r = report[name]
        notes.append(f"| {name} | {r['raw_bytes']} | `{r['sha256']}` | {r['w']}x{r['h']} | {r['rgba_len']} | `{r['fnv1a64']}` |")
    notes.append("")
    notes.append("Real fixtures copied from `/Users/alejandrodelvillar/Projects/skiesabove/native/out/verify/`")
    notes.append("(browser-day.png, native-day.png; 1280x800, 8-bit RGB, non-interlaced), unchanged.")
    notes.append("Unsupported/malformed/rejection fixtures are generated by the same script and are documented by name in tests.")
    with open(os.path.join(OUT, "NOTES.md"), "w") as fh:
        fh.write("\n".join(notes) + "\n")
    with open(os.path.join(OUT, "expectations.json"), "w") as fh:
        json.dump(report, fh, indent=2)
        fh.write("\n")


if __name__ == "__main__":
    main()
