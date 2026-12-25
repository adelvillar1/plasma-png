#!/usr/bin/env python3
"""Generate deterministic PNG fixtures and independent expected outputs.

Run from the repo root:  python3 scripts/gen_fixtures.py
The encoder and the independent decoder below are written as inverses of each
other; expectations printed at the end are embedded in tests/png_tests.blood.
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


def encode_png(w, h, color_type, rows, filters, extra_chunks=(), bit_depth=8, interlace=0, post=b""):
    """rows: list of raw scanline bytes (no filter byte). filters: list of filter ids per row."""
    bpp = {0: 1, 2: 3, 3: 1, 6: 4}[color_type]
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


# ---------------- independent decoder (expectations only) ----------------

def decode_png(data):
    if len(data) < 8 or data[:8] != SIG:
        raise ValueError("signature")
    pos = 8
    idat = bytearray()
    w = h = ct = None
    saw_iend = False
    while pos + 8 <= len(data):
        (clen,) = struct.unpack(">I", data[pos:pos + 4])
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + clen]
        (crc,) = struct.unpack(">I", data[pos + 8 + clen:pos + 12 + clen])
        assert crc == (zlib.crc32(tag + body) & 0xFFFFFFFF), "crc"
        if tag == b"IHDR":
            w, h, bd, ct, cm, fm, il = struct.unpack(">IIBBBBB", body)
            assert bd == 8 and ct in (2, 6) and cm == 0 and fm == 0 and il == 0
        elif tag == b"IDAT":
            idat += body
        elif tag == b"IEND":
            saw_iend = True
            break
        pos += 12 + clen
    assert saw_iend
    raw = zlib.decompress(bytes(idat))
    ch = 3 if ct == 2 else 4
    stride = w * ch
    assert len(raw) == h * (stride + 1)
    out = bytearray(h * stride)
    for y in range(h):
        base = y * (stride + 1)
        f = raw[base]
        line = raw[base + 1:base + 1 + stride]
        assert 0 <= f <= 4
        for i in range(stride):
            a = out[y * stride + i - ch] if i >= ch else 0
            b = out[(y - 1) * stride + i] if y > 0 else 0
            c = out[(y - 1) * stride + i - ch] if (y > 0 and i >= ch) else 0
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
    if ct == 2:
        rgba = bytearray()
        for i in range(0, len(out), 3):
            rgba += bytes([out[i], out[i + 1], out[i + 2], 255])
        return w, h, bytes(rgba)
    return w, h, bytes(out)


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

    # generated supported fixtures
    put("rgb-filters-8x8.png", encode_png(8, 8, 2, rgb_pixels(8, 8), [y % 5 for y in range(8)]))
    put("rgba-filters-8x8.png", encode_png(8, 8, 6, rgba_pixels(8, 8), [y % 5 for y in range(8)]))
    for f in range(5):
        put(f"rgb-filter{f}.png", encode_png(4, 4, 2, rgb_pixels(4, 4), [f] * 4))
    put("rgba-filter4.png", encode_png(4, 4, 6, rgba_pixels(4, 4), [4] * 4))

    # unsupported but structurally valid PNGs
    grey_rows = [bytes([(x * 40 + y * 20) & 255 for x in range(4)]) for y in range(4)]
    put("unsupported-grey.png", encode_png(4, 4, 0, grey_rows, [0] * 4))
    put("unsupported-16bit.png", encode_png(4, 4, 2, [b"\x00" * 24 for _ in range(4)], [0] * 4, bit_depth=16))
    put("unsupported-interlaced.png", encode_png(4, 4, 2, rgb_pixels(4, 4), [0] * 4, interlace=1))
    plte = b"\x10\x20\x30\x40\x50\x60\x70\x80\x90"
    put("unsupported-palette.png", encode_png(4, 4, 3, [bytes([0, 1, 2, 0]) for _ in range(4)], [0] * 4,
                                             extra_chunks=[chunk(b"PLTE", plte)]))
    put("unsupported-plte-rgb.png", encode_png(4, 4, 2, rgb_pixels(4, 4), [0] * 4,
                                               extra_chunks=[chunk(b"PLTE", plte)]))
    put("unsupported-trns.png", encode_png(4, 4, 2, rgb_pixels(4, 4), [0] * 4,
                                           extra_chunks=[chunk(b"tRNS", b"\x00\x05\x00\x0b\x00\x17")]))

    # malformed but parseable/Crc-valid structures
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
        (cl, ) = struct.unpack(">I", enc[pos:pos + 4])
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
            "rgba_hex": rgba.hex() if w * h <= 16 else None,
            "pixel_0_0": list(rgba[0:4]),
            "pixel_last": list(rgba[(w * h - 1) * 4:(w * h) * 4]),
        }
    print(json.dumps(report, indent=2))

    notes = ["# Fixture provenance", ""]
    notes.append("Generated by `scripts/gen_fixtures.py` (deterministic pixel pattern + Python zlib).")
    notes.append("Expected RGBA values were computed by the script's independent Python decoder.")
    notes.append("")
    notes.append("| fixture | bytes | sha256 | dimensions | rgba bytes | FNV-1a 64 of RGBA |")
    notes.append("| --- | --- | --- | --- | --- | --- |")
    for name in supported:
        r = report[name]
        notes.append(f"| {name} | {r['raw_bytes']} | `{r['sha256']}` | {r['w']}x{r['h']} | {r['rgba_len']} | `{r['fnv1a64']}` |")
    notes.append("")
    notes.append("Real fixtures copied from `/Users/alejandrodelvillar/Projects/skiesabove/native/out/verify/`")
    notes.append("(browser-day.png, native-day.png; 1280x800, 8-bit RGB, non-interlaced), unchanged.")
    notes.append("Unsupported/malformed fixtures are generated by the same script and are documented by name in tests.")
    with open(os.path.join(OUT, "NOTES.md"), "w") as fh:
        fh.write("\n".join(notes) + "\n")
    with open(os.path.join(OUT, "expectations.json"), "w") as fh:
        json.dump(report, fh, indent=2)
        fh.write("\n")


if __name__ == "__main__":
    main()
