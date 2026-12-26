# png

Use when a Blood program has PNG file bytes in memory and needs RGBA8 pixels back, or has RGBA8 pixels in memory and needs deterministic PNG bytes out — pure, dependency-free, typed failures on unsupported or malformed input.

**Status:** v0.3.0 (pre-1.0, API may change).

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
    DuplicateChunk { tag: u32 }
    MissingPlte
    BadPlteLen { len: u32 }
    BadTrnsLen { len: u32 }
    BadTrnsValue { value: u32 }
    TrnsNotAllowed { color_type: u8 }
    PlteNotAllowed { color_type: u8 }
    BadPaletteIndex { index: u16 }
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
pub fn encode(img: Image) -> Vec<u8>
pub fn Image.pixel(img: Image, x: u64, y: u64) -> [u8; 4] fails { Error }
```

### Encoding (`encode`)

`encode(img: Image) -> Vec<u8>` writes a complete, valid PNG file from an RGBA8 `Image`: 8-byte signature, one 13-byte IHDR (bit depth 8, colour type 6 RGBA, compression 0, filter method 0, interlace 0), one IDAT carrying a zlib stream (`std.compress.deflate.deflate_zlib`) over filter-0/None scanlines, and an empty IEND. Every chunk is big-endian framed with a CRC-32 over type+payload (`std.hash.crc32_from`); the IDAT zlib stream carries its own Adler-32 trailer.

- **Deterministic and total:** the same `Image` always produces byte-identical output; `encode` has no `fails`, no `needs`, and never traps.
- **Round-trip:** `decode(encode(img))` reproduces `img` exactly when `img` is in contract (`w`/`h` in `1..=u32::MAX`, `rgba.len() == w * h * 4`, payload at most 256 MiB).
- **Out-of-contract values are still total:** zero or >`u32` dimensions, or a pixel count over the 256 MiB ceiling, encode a valid 1x1 fully transparent image; missing pixel bytes are written as 0; trailing extra `rgba` bytes are ignored.
- **Chunk order:** signature, IHDR, single IDAT, IEND, with no trailing bytes after IEND.

## Supported formats

Non-interlaced PNG only, filter methods 0–4 (None, Sub, Up, Average, Paeth).

| Colour type | Name | Bit depths | Alpha / tRNS |
| --- | --- | --- | --- |
| 0 | Greyscale | 1, 2, 4, 8 | Optional tRNS of exactly 2 bytes: big-endian sample value compared with the raw (unscaled) sample; a match gets alpha 0, all others 255. Values above the bit-depth maximum fail `.BadTrnsValue`. Scaled to 8 bits (`0/255`, `v*85`, `v*17`, `v`) and repeated into R, G, B. |
| 2 | Truecolour (RGB) | 8 | Optional tRNS of exactly 6 bytes: three big-endian 16-bit samples (each 0–255, high byte zero) forming an RGB key; exact matches get alpha 0, near misses stay 255. The high byte must be zero (`.BadTrnsValue`). |
| 3 | Indexed palette | 1, 2, 4, 8 | `PLTE` required (length divisible by 3, 3–768 bytes, 1–256 RGB entries). Optional tRNS of 1..=palette entries alpha bytes; entries past the chunk and a missing tRNS default to alpha 255. An empty or longer-than-palette tRNS fails `.BadTrnsLen` (never clamped); an index outside the palette fails `.BadPaletteIndex`. |
| 4 | Greyscale + alpha | 8 | Alpha passes through; grey is repeated into R, G, B. tRNS is forbidden (`.TrnsNotAllowed`) and PLTE is forbidden (`.PlteNotAllowed`). |
| 6 | RGBA | 8 | Passes through unchanged. tRNS is forbidden (`.TrnsNotAllowed`). |

Rules shared by all types:

- **Sub-byte packing:** samples narrower than 8 bits are packed MSB-first within each byte; row stride is `ceil(w * pixel_bits / 8)`. Unfilter bpp is `max(1, ceil(pixel_bits / 8))`, so it is 1 byte for all sub-byte rows.
- **PLTE on truecolour:** colour types 2 and 6 may carry a valid PLTE as a suggested palette; it is validated for length then ignored. Duplicate PLTE or tRNS chunks fail `.DuplicateChunk`.
- **Result:** always row-major packed RGBA8, `w * h * 4` bytes.

Explicitly unsupported PNG features (typed failures, never silent wrong pixels):

- 16-bit bit depths (`.UnsupportedBitDepth`), and bit depth/colour-type combinations outside the table above (`.UnsupportedBitDepth` / `.UnsupportedColorType`).
- Colour types other than 0, 2, 3, 4, 6 (`.UnsupportedColorType`).
- Adam7 interlacing (`.Interlaced`).
- Non-zero compression or filter method fields (`.UnsupportedCompression`, `.UnsupportedFilterMethod`).
- Missing PLTE for type 3 (`.MissingPlte`), malformed PLTE (`.BadPlteLen`), PLTE on types 0/4 (`.PlteNotAllowed`), malformed or forbidden tRNS (`.BadTrnsLen`, `.BadTrnsValue`, `.TrnsNotAllowed`), palette index out of range (`.BadPaletteIndex`).
- Unknown critical chunks (`.UnsupportedChunk`); bad CRC, zlib/Adler-32, filter bytes, raw size, dimensions (`.BadCrc`, `.BadDeflate`, `.BadFilter`, `.BadRawSize`, `.InvalidDimensions`, `.TooLarge`).
- Colour management, gamma, ICC profiles, animation (APNG): ancillary metadata is ignored, animation chunks are not interpreted.

Guarantees:

- **Pure codec:** `decode` and `Image.pixel` have no `needs` and no dependencies; inputs are bytes, outputs are owned values (no paths, no file access, no services).
- **Validated framing:** 8-byte signature; big-endian chunk length/type; per-chunk CRC-32 over type+payload (`std.hash.crc32`); IHDR length 13; concatenated IDAT payloads; IEND required.
- **Validated compression:** zlib stream decoded through `std.compress.deflate.inflate_zlib`, bounded to the declared scanline size, including its Adler-32 checksum; any failure maps to `.BadDeflate`.
- **Filters 0–4:** None, Sub, Up, Average, Paeth with bpp = `max(1, ceil(pixel_bits/8))` (channels for 8-bit types, 1 for sub-byte), and stride = `ceil(w * pixel_bits / 8)`; out-of-range filter bytes fail `.BadFilter`.
- **Typed failures, no traps:** every index and size is checked before use; malformed or unsupported bytes return an `Error` variant instead of trapping.
- **Bounded memory:** decoded raw scanline input and decoded RGBA8 output are each capped at 256 MiB (`.TooLarge`); deflate output is capped at the exact declared raw size.
- **Chunk policy:** unknown ancillary chunks (lowercase first letter) are skipped; PLTE and tRNS are captured and validated per the table; unknown critical chunks fail `.UnsupportedChunk`; bytes trailing IEND are ignored.

## Non-goals

No streaming/partial decode, no APNG, no 16-bit support, no Adam7, no colour management, no filesystem or image-resizing helpers. The encoder emits only non-interlaced 8-bit RGBA (colour type 6) with filter 0 and a single IDAT — no palette/greyscale/16-bit encoding and no adaptive filter selection (inputs with alpha are preserved verbatim; consumers needing smaller files can re-encode externally). Other conversions (resize, channel swizzle, alpha compositing) belong in consumers.

## Named second consumer

The skiesabove native terrain renderer (Blood port of `server/terrain.mjs`'s `decodePng`, 8-bit RGB/RGBA non-interlaced) uses `png.decode` for terrain tiles and day-horizon captures, uploading `Image.rgba` directly as RGBA8 texture data. The Plasma gpu3d pipeline uses `png.encode` to turn headless GPU render readback (`Image.rgba`) into deterministic PNG evidence bytes. Other Blood tile/icon consumers (e.g. palette and greyscale PNG assets) use the same decode facade. Any Blood app loading PNG assets or writing RGBA8 PNG evidence can use the same facade.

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
        let encoded = encode(img)
        let again = decode(encoded) ?? {
            std.sys.Stdio.eprintln("re-decode failed")
            return 1
        }
        let same = again.w == img.w && again.h == img.h && again.rgba.len() == img.rgba.len() && std.hash.fnv1a(again.rgba) == hash
        let line = "decoded ${img.w}x${img.h} rgba=${img.rgba.len()}B fnv1a=$hash pixel(0,0)=${p[0]},${p[1]},${p[2]},${p[3]} encoded=${encoded.len()}B roundtrip=$same\n"
        std.sys.Stdio.write_out(std.bytes.of_str(line)) ?? return 2
        0
    }
}
```

Run it with:

```sh
blood run png.main
# decoded 1280x800 rgba=4096000B fnv1a=3576679157122750227 pixel(0,0)=155,183,209,255 encoded=130382B roundtrip=true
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
- palette (colour type 3) at 1/2/4/8-bit with odd width 5 and filters 0–4, with and without tRNS (alpha 0, partial, full-length, and default 255 entries);
- greyscale (colour type 0) at 1/2/4/8-bit with scaling and odd-width packing, plus 4-bit and 8-bit tRNS keys;
- grey+alpha (colour type 4) 8-bit passthrough, and RGB (colour type 2) tRNS keys with near-miss checks;
- PLTE on truecolour accepted and ignored;
- `Image.pixel` interior reads and `.OutOfBounds` failures;
- typed failures for bad signature, signature-only input, truncation, bad CRC, bad zlib, bad Adler-32, bad filter byte, raw-size mismatch, missing IHDR/IDAT/IEND, oversized dimensions, 16-bit depth, unsupported depth/colour-type combinations, interlacing, missing/malformed/forbidden PLTE and tRNS, tRNS value overflow, out-of-range palette index, duplicate PLTE/tRNS, and unknown critical chunks;
- encoder round-trips: 1x1, 16x16 gradient, 3x5 and 5x3 odd sizes, alpha values 0/64/128/255, deterministic 64x64 pattern, thin 1x1024 and 1024x1 images, and existing RGB/RGBA/palette+tRNS/grey+tRNS/grey+alpha fixtures plus the 1280x800 `browser-day.png` fixture (RGBA bytes and FNV-1a preserved);
- encoder framing: signature, IHDR dimensions/depth/colour type/compression/filter/interlace fields, IHDR/IDAT/IEND CRC-32 recomputation, IDAT zlib header check, IEND empty payload and `0xAE426082` CRC, no trailing bytes, and corrupted-payload CRC rejection;
- encoder determinism (two encodes byte-equal), out-of-contract empty/oversized dimensions falling back to a valid 1x1 transparent PNG, and short/long `rgba` padding/ignoring.

Fixtures are committed under `tests/fixtures/`; `tests/fixtures/NOTES.md` records provenance and hashes, `tests/fixtures/expectations.json` carries independent RGBA expectations (full hex for small fixtures), and `scripts/gen_fixtures.py` regenerates the deterministic PNGs and computes expected RGBA values with an independent Python decoder. Tests are the only place that uses `std.sys.Fs` (to read committed fixture bytes through `provide { std.sys.Host }`); the codec itself is `needs`-free.
