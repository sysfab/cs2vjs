"""
Binary KV3 (KeyValues3) codec -- version 5 only.

This is a from-scratch Python port of the *reader* logic in
ValveResourceFormat's `BinaryKV3.cs` (see `ReadBuffer` /
`ParseBinaryKV3` / `ReadValue` / `ReadType`), used here as the format
ground truth per PROBLEM.md. The writer (`write`) is derived as the
byte-exact structural inverse of that reader: it emits the same section
layout, pool interleaving, and alignment rules the reader expects, so that
`read(write(obj)) == obj` for any document built from `kv3.types`.

Scope of the WRITER in this first pass:
    - version 5 only (the version real .vjs_c RED2 blocks use)
    - compression method: Uncompressed only (method 1/Lz4 and 2/Zstd
      compression are a later step -- see module docstring in vjsc/red2.py)
    - no binary-blob blocks (BINARY_BLOB values -- not needed for
      ResourceEditInfo2, which is plain scalars/strings/objects/arrays)
    - no "hardcoded" compact type shortcuts (BOOLEAN_TRUE/FALSE,
      INT64_ZERO/ONE, DOUBLE_ZERO/ONE) -- always uses the general encoding
      for that value type. This is a pure size optimization the reader
      supports as *alternate* spellings of the same value; omitting it
      does not change what a correct reader decodes.
    - no typed/homogeneous arrays (ARRAY_TYPED / ARRAY_TYPE_BYTE_LENGTH /
      ARRAY_TYPE_AUXILIARY_BUFFER) -- every KV3Array is written as the
      generic heterogeneous ARRAY node, which is always valid, just not
      what a real Valve-produced file would necessarily choose.

The READER supports whatever it needs to fully parse a real extracted
RED2 block for validation, including Lz4-compressed buffers (via the
`lz4` package, block-compression API, which is wire-compatible with
K4os.Compression.LZ4's `LZ4Codec.Decode`/`Encode` used by
ValveResourceFormat/Valve's own tools).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

from .types import (
    KV3Array,
    KV3BinaryBlob,
    KV3Bool,
    KV3Double,
    KV3Float,
    KV3Int,
    KV3Null,
    KV3Object,
    KV3String,
    KV3Value,
)

# --- constants -----------------------------------------------------------

MAGIC5 = 0x4B563305  # b"KV3\x05" as a little-endian uint32
TRAILER = 0xFFEEDD00

# "generic" format GUID -- the one real RED2/ResourceEditInfo2 blocks use.
# Raw byte order as it appears on the wire (== .NET `new Guid(byte[16])`
# constructor order), from ValveResourceFormat's KV3IDLookup.Table["generic"].
FORMAT_GUID_GENERIC = bytes(
    [0x7C, 0x16, 0x12, 0x74, 0xE9, 0x06, 0x98, 0x46, 0xAF, 0xF2, 0xE6, 0x3E, 0xB5, 0x90, 0x37, 0xE7]
)


class KV3BinaryNodeType:
    """Mirrors BinaryKV3.NodeType.cs's `KV3BinaryNodeType` byte enum."""

    NULL = 1
    BOOLEAN = 2
    INT64 = 3
    UINT64 = 4
    DOUBLE = 5
    STRING = 6
    BINARY_BLOB = 7
    ARRAY = 8
    OBJECT = 9
    ARRAY_TYPED = 10
    INT32 = 11
    UINT32 = 12
    BOOLEAN_TRUE = 13
    BOOLEAN_FALSE = 14
    INT64_ZERO = 15
    INT64_ONE = 16
    DOUBLE_ZERO = 17
    DOUBLE_ONE = 18
    FLOAT = 19
    INT16 = 20
    UINT16 = 21
    UNKNOWN_22 = 22
    INT32_AS_BYTE = 23
    ARRAY_TYPE_BYTE_LENGTH = 24
    ARRAY_TYPE_AUXILIARY_BUFFER = 25


class KV3Error(ValueError):
    pass


def _align_up(n: int, alignment: int) -> int:
    return (n + alignment - 1) & ~(alignment - 1)


# ==========================================================================
# Reader
# ==========================================================================


@dataclass
class _Pools:
    bytes1: bytes = b""
    bytes2: bytes = b""
    bytes4: bytes = b""
    bytes8: bytes = b""


class _Cursor:
    """A byte string plus a read position that shrinks as you consume it --
    mirrors the C# code's habit of re-slicing `ArraySegment<byte>` as it reads.
    """

    __slots__ = ("data", "pos")

    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def remaining(self) -> int:
        return len(self.data) - self.pos

    def take(self, n: int) -> bytes:
        if self.remaining() < n:
            raise KV3Error(f"buffer underrun: need {n} bytes, have {self.remaining()}")
        chunk = self.data[self.pos : self.pos + n]
        self.pos += n
        return chunk

    def take_i32(self) -> int:
        return struct.unpack_from("<i", self.take(4))[0]


class _ReadContext:
    def __init__(self, version: int):
        self.version = version
        self.types = _Cursor(b"")
        self.object_lengths = _Cursor(b"")
        self.strings: list[str] = []
        # "buffer" is whichever pool set (buffer2, normally) values are
        # currently read from; "aux" is buffer1's leftover pools, used only
        # for ARRAY_TYPE_AUXILIARY_BUFFER (not needed for RED2 -- included
        # for completeness/parity with the reference reader).
        self.b1 = _Cursor(b"")
        self.b2 = _Cursor(b"")
        self.b4 = _Cursor(b"")
        self.b8 = _Cursor(b"")
        self.aux1 = _Cursor(b"")
        self.aux2 = _Cursor(b"")
        self.aux4 = _Cursor(b"")
        self.aux8 = _Cursor(b"")


def _decompress(method: int, raw: bytes, compressed_size: int, uncompressed_size: int) -> bytes:
    if method == 0:  # Uncompressed
        if compressed_size != 0:
            raise KV3Error("uncompressed buffer must report compressed_size == 0")
        return raw[:uncompressed_size]
    if method == 1:  # Lz4 (block API, matches K4os.Compression.LZ4)
        try:
            import lz4.block  # type: ignore[import-untyped]
        except ImportError as e:  # pragma: no cover
            raise KV3Error("reading Lz4-compressed KV3 requires the 'lz4' package") from e
        compressed = raw[:compressed_size]
        out = lz4.block.decompress(compressed, uncompressed_size=uncompressed_size)
        if len(out) != uncompressed_size:
            raise KV3Error(f"LZ4 decompress size mismatch: expected {uncompressed_size}, got {len(out)}")
        return out
    if method == 2:  # Zstd
        try:
            import zstandard  # type: ignore[import-untyped]
        except ImportError as e:  # pragma: no cover
            raise KV3Error("reading Zstd-compressed KV3 requires the 'zstandard' package") from e
        dctx = zstandard.ZstdDecompressor()
        out = dctx.decompress(raw[:compressed_size], max_output_size=uncompressed_size)
        return out
    raise KV3Error(f"unknown compression method: {method}")


def read(data: bytes) -> KV3Value:
    """Parse a Binary KV3 v5 blob (e.g. a RED2 block's raw bytes) into a KV3Value tree."""
    if len(data) < 4:
        raise KV3Error("buffer too short for KV3 magic")

    (magic,) = struct.unpack_from("<I", data, 0)
    if magic != MAGIC5:
        raise KV3Error(f"unsupported/unexpected KV3 magic: {hex(magic)} (only version 5 is supported)")

    pos = 4
    format_guid = data[pos : pos + 16]
    pos += 16

    (compression_method,) = struct.unpack_from("<I", data, pos)
    pos += 4
    dict_id, frame_size = struct.unpack_from("<HH", data, pos)
    pos += 4
    count_bytes1, count_bytes4, count_bytes8, count_types = struct.unpack_from("<iiii", data, pos)
    pos += 16
    count_objects, count_arrays = struct.unpack_from("<HH", data, pos)
    pos += 4
    size_uncompressed_total, size_compressed_total, count_blocks, size_binary_blobs = struct.unpack_from(
        "<iiii", data, pos
    )
    pos += 16
    count_bytes2, _size_block_compressed_sizes = struct.unpack_from("<ii", data, pos)
    pos += 8

    (
        size_uncompressed_buf1,
        size_compressed_buf1,
        size_uncompressed_buf2,
        size_compressed_buf2,
        count_bytes1_b2,
        count_bytes2_b2,
        count_bytes4_b2,
        count_bytes8_b2,
        _unk13,
        count_objects_b2,
        count_arrays_b2,
        _unk16,
    ) = struct.unpack_from("<iiiiiiiiiiii", data, pos)
    pos += 48

    if size_uncompressed_total != size_uncompressed_buf1 + size_uncompressed_buf2:
        raise KV3Error("sizeUncompressedTotal != buffer1 + buffer2 (corrupt header or unsupported variant)")
    if count_blocks != 0:
        raise KV3Error("binary-blob blocks are not supported by this reader yet")

    # --- Buffer 1: strings pool -----------------------------------------
    buf1_compressed_len = size_compressed_buf1 if compression_method != 0 else 0
    buf1_raw = data[pos : pos + (buf1_compressed_len or size_uncompressed_buf1)]
    pos += buf1_compressed_len or size_uncompressed_buf1
    buf1 = _decompress(compression_method, buf1_raw, size_compressed_buf1, size_uncompressed_buf1)

    p1 = _Pools()
    off = 0
    if count_bytes1 > 0:
        p1.bytes1, off = buf1[off : off + count_bytes1], off + count_bytes1
    if count_bytes2 > 0:
        off = _align_up(off, 2)
        p1.bytes2, off = buf1[off : off + count_bytes2 * 2], off + count_bytes2 * 2
    if count_bytes4 > 0:
        off = _align_up(off, 4)
        p1.bytes4, off = buf1[off : off + count_bytes4 * 4], off + count_bytes4 * 4
    if count_bytes8 > 0:
        off = _align_up(off, 8)
        p1.bytes8, off = buf1[off : off + count_bytes8 * 8], off + count_bytes8 * 8
    # NOTE: version 5 deliberately does NOT align(8) when count_bytes8 == 0
    # (unlike versions < 5) -- see BinaryKV3.cs comment. So no `else` here.

    if len(p1.bytes4) < 4:
        raise KV3Error("buffer1 Bytes4 pool must hold at least the string count")
    (count_strings,) = struct.unpack_from("<i", p1.bytes4, 0)
    aux4_after_count = p1.bytes4[4:]

    strings: list[str] = []
    b1_cursor = _Cursor(p1.bytes1)
    for _ in range(count_strings):
        end = b1_cursor.data.index(0, b1_cursor.pos)
        strings.append(b1_cursor.data[b1_cursor.pos : end].decode("utf-8"))
        b1_cursor.pos = end + 1
    if b1_cursor.remaining() != 0:
        raise KV3Error("trailing bytes after strings in buffer1's Bytes1 pool")
    if off != len(buf1):
        raise KV3Error("buffer1 pool layout did not consume the whole buffer")

    ctx = _ReadContext(version=5)
    ctx.strings = strings
    ctx.aux1 = _Cursor(b"")  # fully consumed by strings above
    ctx.aux2 = _Cursor(p1.bytes2)
    ctx.aux4 = _Cursor(aux4_after_count)
    ctx.aux8 = _Cursor(p1.bytes8)

    # --- Buffer 2: object/array/scalar pools + type stream ---------------
    buf2_compressed_len = size_compressed_buf2 if compression_method != 0 else 0
    buf2_raw = data[pos : pos + (buf2_compressed_len or size_uncompressed_buf2)]
    pos += buf2_compressed_len or size_uncompressed_buf2
    buf2 = _decompress(compression_method, buf2_raw, size_compressed_buf2, size_uncompressed_buf2)

    off = count_objects_b2 * 4
    object_lengths = buf2[:off]
    p2 = _Pools()
    if count_bytes1_b2 > 0:
        p2.bytes1, off = buf2[off : off + count_bytes1_b2], off + count_bytes1_b2
    if count_bytes2_b2 > 0:
        off = _align_up(off, 2)
        p2.bytes2, off = buf2[off : off + count_bytes2_b2 * 2], off + count_bytes2_b2 * 2
    if count_bytes4_b2 > 0:
        off = _align_up(off, 4)
        p2.bytes4, off = buf2[off : off + count_bytes4_b2 * 4], off + count_bytes4_b2 * 4
    if count_bytes8_b2 > 0:
        off = _align_up(off, 8)
        p2.bytes8, off = buf2[off : off + count_bytes8_b2 * 8], off + count_bytes8_b2 * 8

    types_bytes = buf2[off : off + count_types]
    off += count_types

    (trailer,) = struct.unpack_from("<I", buf2, off)
    off += 4
    if trailer != TRAILER:
        raise KV3Error(f"missing/incorrect trailer marker: got {hex(trailer)}, expected {hex(TRAILER)}")

    ctx.object_lengths = _Cursor(object_lengths)
    ctx.types = _Cursor(types_bytes)
    ctx.b1 = _Cursor(p2.bytes1)
    ctx.b2 = _Cursor(p2.bytes2)
    ctx.b4 = _Cursor(p2.bytes4)
    ctx.b8 = _Cursor(p2.bytes8)

    root_type, root_flag = _read_type(ctx)
    root = _read_binary_value(ctx, root_type, root_flag)

    for name, cursor in (
        ("types", ctx.types),
        ("object_lengths", ctx.object_lengths),
        ("b1", ctx.b1),
        ("b2", ctx.b2),
        ("b4", ctx.b4),
        ("b8", ctx.b8),
    ):
        if cursor.remaining() != 0:
            raise KV3Error(f"{cursor.remaining()} leftover bytes in '{name}' pool after parsing -- format mismatch")

    return root


def _read_type(ctx: _ReadContext) -> tuple[int, int]:
    databyte = ctx.types.take(1)[0]
    flag = 0
    if databyte & 0x80:
        databyte &= 0x3F
        flag = ctx.types.take(1)[0]
    return databyte, flag


def _read_binary_value(ctx: _ReadContext, datatype: int, flag: int) -> KV3Value:
    value = _read_value(ctx, datatype)
    if flag:
        value.flag = flag
    return value


def _read_value(ctx: _ReadContext, datatype: int) -> KV3Value:
    T = KV3BinaryNodeType
    if datatype == T.NULL:
        return KV3Null()
    if datatype == T.BOOLEAN_TRUE:
        return KV3Bool(True)
    if datatype == T.BOOLEAN_FALSE:
        return KV3Bool(False)
    if datatype == T.INT64_ZERO:
        return KV3Int(0, width=64)
    if datatype == T.INT64_ONE:
        return KV3Int(1, width=64)
    if datatype == T.DOUBLE_ZERO:
        return KV3Double(0.0)
    if datatype == T.DOUBLE_ONE:
        return KV3Double(1.0)
    if datatype == T.BOOLEAN:
        return KV3Bool(ctx.b1.take(1)[0] == 1)
    if datatype == T.INT32_AS_BYTE:
        return KV3Int(ctx.b1.take(1)[0], width=32)
    if datatype == T.INT16:
        return KV3Int(struct.unpack("<h", ctx.b2.take(2))[0], width=16, signed=True)
    if datatype == T.UINT16:
        return KV3Int(struct.unpack("<H", ctx.b2.take(2))[0], width=16, signed=False)
    if datatype == T.INT32:
        return KV3Int(struct.unpack("<i", ctx.b4.take(4))[0], width=32, signed=True)
    if datatype == T.UINT32:
        return KV3Int(struct.unpack("<I", ctx.b4.take(4))[0], width=32, signed=False)
    if datatype == T.FLOAT:
        return KV3Float(struct.unpack("<f", ctx.b4.take(4))[0])
    if datatype == T.INT64:
        return KV3Int(struct.unpack("<q", ctx.b8.take(8))[0], width=64, signed=True)
    if datatype == T.UINT64:
        return KV3Int(struct.unpack("<Q", ctx.b8.take(8))[0], width=64, signed=False)
    if datatype == T.DOUBLE:
        return KV3Double(struct.unpack("<d", ctx.b8.take(8))[0])
    if datatype == T.STRING:
        idx = ctx.b4.take_i32()
        return KV3String("" if idx == -1 else ctx.strings[idx])
    if datatype == T.BINARY_BLOB:
        raise KV3Error("BINARY_BLOB values require the block section, which this reader does not support")
    if datatype == T.ARRAY:
        length = ctx.b4.take_i32()
        items = []
        for _ in range(length):
            item_type, item_flag = _read_type(ctx)
            items.append(_read_binary_value(ctx, item_type, item_flag))
        return KV3Array(items)
    if datatype in (T.ARRAY_TYPED, T.ARRAY_TYPE_BYTE_LENGTH):
        length = ctx.b1.take(1)[0] if datatype == T.ARRAY_TYPE_BYTE_LENGTH else ctx.b4.take_i32()
        sub_type, sub_flag = _read_type(ctx)
        items = [_read_binary_value(ctx, sub_type, sub_flag) for _ in range(length)]
        return KV3Array(items)
    if datatype == T.ARRAY_TYPE_AUXILIARY_BUFFER:
        length = ctx.b1.take(1)[0]
        sub_type, sub_flag = _read_type(ctx)
        ctx.b1, ctx.aux1 = ctx.aux1, ctx.b1
        ctx.b2, ctx.aux2 = ctx.aux2, ctx.b2
        ctx.b4, ctx.aux4 = ctx.aux4, ctx.b4
        ctx.b8, ctx.aux8 = ctx.aux8, ctx.b8
        items = [_read_binary_value(ctx, sub_type, sub_flag) for _ in range(length)]
        ctx.b1, ctx.aux1 = ctx.aux1, ctx.b1
        ctx.b2, ctx.aux2 = ctx.aux2, ctx.b2
        ctx.b4, ctx.aux4 = ctx.aux4, ctx.b4
        ctx.b8, ctx.aux8 = ctx.aux8, ctx.b8
        return KV3Array(items)
    if datatype == T.OBJECT:
        length = ctx.object_lengths.take_i32()
        members: dict[str, KV3Value] = {}
        for _ in range(length):
            item_type, item_flag = _read_type(ctx)
            string_id = ctx.b4.take_i32()
            name = "" if string_id == -1 else ctx.strings[string_id]
            members[name] = _read_binary_value(ctx, item_type, item_flag)
        return KV3Object(members)
    raise KV3Error(f"unknown KV3 node type: {datatype}")


# ==========================================================================
# Writer
# ==========================================================================


class _WriteCtx:
    def __init__(self) -> None:
        self.bytes1 = bytearray()  # buffer2 pool
        self.bytes2 = bytearray()
        self.bytes4 = bytearray()
        self.bytes8 = bytearray()
        self.object_lengths = bytearray()
        self.types = bytearray()
        self.strings: list[str] = []
        self._string_index: dict[str, int] = {}
        self.object_count = 0
        self.array_count = 0

    def intern(self, s: str) -> int:
        idx = self._string_index.get(s)
        if idx is not None:
            return idx
        idx = len(self.strings)
        self.strings.append(s)
        self._string_index[s] = idx
        return idx


def _node_type_for(value: KV3Value) -> int:
    T = KV3BinaryNodeType
    if isinstance(value, KV3Null):
        return T.NULL
    if isinstance(value, KV3Bool):
        return T.BOOLEAN
    if isinstance(value, KV3Int):
        return {
            (16, True): T.INT16,
            (16, False): T.UINT16,
            (32, True): T.INT32,
            (32, False): T.UINT32,
            (64, True): T.INT64,
            (64, False): T.UINT64,
        }[(value.width, value.signed)]
    if isinstance(value, KV3Float):
        return T.FLOAT
    if isinstance(value, KV3Double):
        return T.DOUBLE
    if isinstance(value, KV3String):
        return T.STRING
    if isinstance(value, KV3BinaryBlob):
        raise KV3Error("writing BINARY_BLOB values requires the block section (not implemented yet)")
    if isinstance(value, KV3Array):
        return T.ARRAY
    if isinstance(value, KV3Object):
        return T.OBJECT
    raise KV3Error(f"unknown KV3Value subclass: {type(value)!r}")


def _write_type(ctx: _WriteCtx, value: KV3Value) -> None:
    node_type = _node_type_for(value)
    if value.flag:
        ctx.types.append(node_type | 0x80)
        ctx.types.append(value.flag)
    else:
        ctx.types.append(node_type)
    if isinstance(value, KV3Object):
        ctx.object_count += 1
    elif isinstance(value, KV3Array):
        ctx.array_count += 1


def _write_payload(ctx: _WriteCtx, value: KV3Value) -> None:
    if isinstance(value, KV3Null):
        return
    if isinstance(value, KV3Bool):
        ctx.bytes1.append(1 if value.value else 0)
        return
    if isinstance(value, KV3Int):
        if value.width == 16:
            ctx.bytes2 += struct.pack("<h" if value.signed else "<H", value.value)
        elif value.width == 32:
            ctx.bytes4 += struct.pack("<i" if value.signed else "<I", value.value)
        else:
            ctx.bytes8 += struct.pack("<q" if value.signed else "<Q", value.value)
        return
    if isinstance(value, KV3Float):
        ctx.bytes4 += struct.pack("<f", value.value)
        return
    if isinstance(value, KV3Double):
        ctx.bytes8 += struct.pack("<d", value.value)
        return
    if isinstance(value, KV3String):
        ctx.bytes4 += struct.pack("<i", ctx.intern(value.value))
        return
    if isinstance(value, KV3Array):
        ctx.bytes4 += struct.pack("<i", len(value.items))
        for item in value.items:
            _write_type(ctx, item)
            _write_payload(ctx, item)
        return
    if isinstance(value, KV3Object):
        ctx.object_lengths += struct.pack("<i", len(value.members))
        for name, member in value.members.items():
            _write_type(ctx, member)
            ctx.bytes4 += struct.pack("<i", ctx.intern(name))
            _write_payload(ctx, member)
        return
    raise KV3Error(f"unknown KV3Value subclass: {type(value)!r}")


def _pad(buf: bytearray, alignment: int) -> None:
    pad_len = (-len(buf)) % alignment
    buf.extend(b"\x00" * pad_len)


def write(root: KV3Value, *, format_guid: bytes = FORMAT_GUID_GENERIC) -> bytes:
    """Serialize a KV3Value tree to a Binary KV3 v5 blob (uncompressed).

    This is the byte-exact structural inverse of `read()` for the subset of
    the format described in this module's docstring. `read(write(x)) == x`
    for any `x` built purely from scalars/strings/KV3Array/KV3Object.
    """
    if len(format_guid) != 16:
        raise KV3Error("format_guid must be exactly 16 bytes")

    ctx = _WriteCtx()
    _write_type(ctx, root)
    _write_payload(ctx, root)

    # --- assemble buffer1 (strings pool) ---
    strings_blob = bytearray()
    for s in ctx.strings:
        strings_blob += s.encode("utf-8") + b"\x00"

    buf1 = bytearray()
    buf1 += strings_blob  # Bytes1 region -- always first, never aligned
    # Bytes2 region: unused by this writer (stays empty, so per the
    # reader's "only align/slice if count > 0" rule, no align(2) and no
    # bytes are emitted for it here).
    _pad(buf1, 4)
    buf1 += struct.pack("<i", len(ctx.strings))  # Bytes4 region: just the string count
    # Bytes8 region: unused; version 5 does not align(8) when it's empty
    # (see the reader's comment on this), so nothing further is appended.

    count_bytes1 = len(strings_blob)
    count_bytes2 = 0
    count_bytes4 = 1  # one 4-byte unit: the string count
    count_bytes8 = 0

    # --- assemble buffer2 (object/array/scalar pools + type stream) ---
    buf2 = bytearray()
    buf2 += ctx.object_lengths
    buf2 += ctx.bytes1
    if ctx.bytes2:
        _pad(buf2, 2)
        buf2 += ctx.bytes2
    if ctx.bytes4:
        _pad(buf2, 4)
        buf2 += ctx.bytes4
    if ctx.bytes8:
        _pad(buf2, 8)
        buf2 += ctx.bytes8
    buf2 += ctx.types
    buf2 += struct.pack("<I", TRAILER)  # countBlocks == 0, so this trailer sits right here

    count_bytes1_b2 = len(ctx.bytes1)
    count_bytes2_b2 = len(ctx.bytes2) // 2
    count_bytes4_b2 = len(ctx.bytes4) // 4
    count_bytes8_b2 = len(ctx.bytes8) // 8
    count_objects_b2 = len(ctx.object_lengths) // 4
    count_arrays_b2 = ctx.array_count

    if ctx.object_count > 0xFFFF or ctx.array_count > 0xFFFF:
        raise KV3Error("too many objects/arrays for the u16 header counts (>65535)")

    header = bytearray()
    header += struct.pack("<I", MAGIC5)
    header += format_guid
    header += struct.pack("<I", 0)  # compressionMethod = Uncompressed
    header += struct.pack("<HH", 0, 0)  # compressionDictionaryId, compressionFrameSize
    header += struct.pack("<iiii", count_bytes1, count_bytes4, count_bytes8, len(ctx.types))
    header += struct.pack("<HH", ctx.object_count, ctx.array_count)
    header += struct.pack("<iiii", len(buf1) + len(buf2), 0, 0, 0)  # sizeUncompressedTotal, sizeCompressedTotal, countBlocks, sizeBinaryBlobsBytes
    header += struct.pack("<ii", count_bytes2, 0)  # countBytes2, sizeBlockCompressedSizesBytes
    header += struct.pack(
        "<iiiiiiiiiiii",
        len(buf1), 0,  # sizeUncompressedBuffer1, sizeCompressedBuffer1
        len(buf2), 0,  # sizeUncompressedBuffer2, sizeCompressedBuffer2
        count_bytes1_b2, count_bytes2_b2, count_bytes4_b2, count_bytes8_b2,
        0,  # unk13
        count_objects_b2, count_arrays_b2,
        0,  # unk16
    )

    assert len(header) == 120, f"header size drifted: {len(header)} (expected 120)"

    return bytes(header) + bytes(buf1) + bytes(buf2)
