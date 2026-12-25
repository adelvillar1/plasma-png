# png

Use when a Blood program has PNG file bytes in memory and needs RGBA8 pixels back — pure, dependency-free, typed failures on unsupported or malformed input.

**Status:** v0.1.0 (pre-1.0, API may change).

## Contract

```blood
namespace png

@derive(Eq)
pub struct Image {
    pub w: u64
    pub h: u64
    pub rgba: Vec<u8>
}

@derive(Copy, Eq, Show)
pub enum Error {
    BadSignature
    Truncated { at: u64 }
    BadCrc { at: u64 }
    BadIhdr { len: u32 }
    UnsupportedBitDepth { depth: u8 }
    UnsupportedColorType { color_type: u8 }
    UnsupportedCompression { method: u8 }
    UnsupportedFilterMethod { method: u8 }
    Interlaced
    UnsupportedChunk { tag: u32 }
    MissingIhdr
    MissingIdat
    MissingIend
    InvalidDimensions { w: u32, h: u32 }
    TooLarge
    BadDeflate
    BadRawSize { got: u64, want: u64 }
    BadFilter { filter: u8 }
    OutOfBounds { x: u64, y: u64 }
}

pub fn decode(bytes: [u8]) -> Image fails { Error }
pub fn Image.pixel(img: Image, x: u64, y: u64) -> [u8; 4] fails { Error }
```

Guarantees:

- **Pure codec:** `decode` and `Image.pixel` have no `needs` and no dependencies; inputs are bytes, outputs are owned values (no paths, no file access, no services).
- **Validated framing:** 8-byte signature; big-endian chunk length/type; per-chunk CRC-32 over type+payload (`std.hash.crc32`); IHDR length 13; concatenated IDAT payloads; IEND required.
- **Validated compression:** zlib stream decoded through `std.compress.deflate.inflate_zlib`, bounded to the declared scanline size, including its Adler-32 checksum; any failure maps to `.BadDeflate`.
- **Filters 0–4:** None, Sub, Up, Average, Paeth with `bpp = channels` (3 for RGB, 4 for RGBA); out-of-range filter bytes fail `.BadFilter`.
- **Colour handling:** 8-bit colour type 2 (RGB) expands to RGBA8 with alpha `255`; 8-bit colour type 6 (RGBA) passes through unchanged. Result is row-major packed RGBA8, `w * h * 4` bytes.
- **Typed failures, no traps:** every index and size is checked before use; malformed or unsupported bytes return an `Error` variant instead of trapping.
- **Bounded memory:** raw scanline buffers above 256 MiB (`h * (1 + w * channels)` bytes) fail `.TooLarge`; deflate output is capped at the exact declared raw size.
- **Chunk policy:** unknown ancillary chunks (lowercase first letter) are skipped; unknown critical chunks, `PLTE`, and `tRNS` fail `.UnsupportedChunk`; bytes trailing IEND are ignored.

Explicitly unsupported PNG features (typed failures, never silent wrong pixels):

- 16-bit and sub-byte bit depths (`.UnsupportedBitDepth`), including 1/2/4-bit palette and grey.
- Colour types other than 2 and 6: greyscale (0), palette (3), greyscale+alpha (4) — `.UnsupportedColorType`.
- Adam7 interlacing (`.Interlaced`).
- `PLTE` and `tRNS` chunks in truecolour streams (`.UnsupportedChunk`); a palette PNG already fails on its colour type.
- Non-zero compression method or filter method (`.UnsupportedCompression`, `.UnsupportedFilterMethod`).
- Colour management, gamma, ICC profiles, animation (APNG): ancillary metadata is ignored, animation chunks are not interpreted.

## Non-goals

No PNG encoding, no streaming/partial decode, no APNG, no palette or greyscale or 16-bit support, no Adam7, no colour management, no filesystem or image-resizing helpers. Other conversions (resize, channel swizzle, alpha compositing) belong in consumers.

## Named second consumer

The skiesabove native terrain renderer (Blood port of `server/terrain.mjs`'s `decodePng`, 8-bit RGB/RGBA non-interlaced) uses `png.decode` for terrain tiles and day-horizon captures, uploading `Image.rgba` directly as RGBA8 texture data. Any Blood app loading PNG assets or tiles can use the same facade.

## Example

`examples/decode_fixture.blood` is runnable in this repo:

```blood
namespace png

fn main() -> u8 {
    provide { std.sys.Host } {
        let bytes = std.sys.Fs.read("tests/fixtures/browser-day.png") ?? {
            std.sys.Stdio.eprintln("cannot read tests/fixtures/browser-day.png")
            return 1
        }
        let img = decode(bytes) ?? {
            std.sys.Stdio.eprintln("decode failed")
            return 1
        }
        let p = img.pixel(0, 0) ?? [0, 0, 0, 0]
        let hash = std.hash.fnv1a(img.rgba)
        let line = "decoded ${img.w}x${img.h} rgba=${img.rgba.len()}B fnv1a=$hash pixel(0,0)=${p[0]},${p[1]},${p[2]},${p[3]}\n"
        std.sys.Stdio.write_out(std.bytes.of_str(line)) ?? return 2
        0
    }
}
```

Run it with:

```sh
blood run png.main
# decoded 1280x800 rgba=4096000B fnv1a=3576679157122750227 pixel(0,0)=155,183,209,255
```

## Testing

```sh
blood check .
blood test .
```

Tests live in `tests/png_tests.blood` and cover:

- exact RGBA equality for 4x4 RGB fixtures for each filter 0–4 and a 4x4 RGBA filter-4 fixture;
- 8x8 RGB and RGBA fixtures whose rows cycle filters 0–4 (FNV-1a 64 of decoded RGBA plus sampled pixels);
- two real 1280x800 RGB PNG fixtures (`browser-day.png`, `native-day.png`, copied unchanged from `skiesabove/native/out/verify/`) checked by dimensions, FNV-1a 64 of the full RGBA buffer, and sampled pixels;
- `Image.pixel` interior reads and `.OutOfBounds` failures;
- typed failures for bad signature, signature-only input, truncation, bad CRC, bad zlib, bad Adler-32, bad filter byte, raw-size mismatch, missing IHDR/IDAT/IEND, oversized dimensions, 16-bit depth, interlacing, greyscale, palette, PLTE and tRNS.

Fixtures are committed under `tests/fixtures/`; `tests/fixtures/NOTES.md` records provenance and hashes, and `scripts/gen_fixtures.py` regenerates the deterministic PNGs and computes expected RGBA values with an independent Python decoder. Tests are the only place that uses `std.sys.Fs` (to read committed fixture bytes through `provide { std.sys.Host }`); the codec itself is `needs`-free.
