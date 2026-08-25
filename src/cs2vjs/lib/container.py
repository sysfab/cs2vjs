"""
.vjs_c / .vts_c container codec.

Format (little-endian), as reverse-engineered from a real extracted .vjs_c file:

Header (16 bytes)
    uint32 file_size
    uint32 magic       = 0x0004000c
    uint32 version     = 8
    uint32 block_count

Block directory (12 bytes per block), immediately after the header:
    char[4] tag       (e.g. b"RED2", b"DATA")
    uint32  offset     -- RELATIVE TO THE POSITION OF THIS OFFSET FIELD ITSELF
    uint32  size

    absolute_data_position = position_of_offset_field + offset

Block payloads, concatenated in directory order.

Blocks observed in the wild:
    RED2 -- Valve binary KV3 blob, specifically version 5.
    DATA -- your script source, raw UTF-8 text (often minified).

This module is a best-effort reimplementation validated against exactly one
real-world sample. Treat it as experimental -- confirm round-trips against
your own files before trusting it for anything you can't afford to lose.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

MAGIC = 0x0004000C
VERSION = 8
HEADER_SIZE = 16
DIR_ENTRY_SIZE = 12


@dataclass
class Block:
    tag: bytes
    data: bytes = b""


@dataclass
class VjsContainer:
    blocks: list[Block] = field(default_factory=list)
    version: int = VERSION
    magic: int = MAGIC

    def get(self, tag: str) -> Block | None:
        wanted = tag.encode("ascii")
        for b in self.blocks:
            if b.tag == wanted:
                return b
        return None

    @property
    def data_text(self) -> str:
        """Convenience: decode the DATA block as UTF-8 source text."""
        blk = self.get("DATA")
        if blk is None:
            raise ValueError("container has no DATA block")
        return blk.data.decode("utf-8")


class ParseError(ValueError):
    pass


def parse(raw: bytes) -> VjsContainer:
    if len(raw) < HEADER_SIZE:
        raise ParseError(f"file too short for header: {len(raw)} bytes")

    file_size, magic, version, block_count = struct.unpack_from("<IIII", raw, 0)

    if file_size != len(raw):
        raise ParseError(
            f"file_size field ({file_size}) does not match actual file size " +
            f"({len(raw)}) -- file may be truncated or corrupt"
        )
    if magic != MAGIC:
        raise ParseError(f"unexpected magic: {hex(magic)} (expected {hex(MAGIC)})")

    blocks: list[Block] = []
    pos = HEADER_SIZE
    for i in range(block_count):
        if pos + DIR_ENTRY_SIZE > len(raw):
            raise ParseError(f"block directory entry {i} runs past end of file")

        tag = raw[pos : pos + 4]
        offset_field_pos = pos + 4
        offset, size = struct.unpack_from("<II", raw, offset_field_pos)
        abs_pos = offset_field_pos + offset

        if abs_pos < 0 or abs_pos + size > len(raw):
            raise ParseError(
                f"block {i} ({tag!r}) payload [{abs_pos}:{abs_pos + size}] " +
                f"is out of bounds for a {len(raw)}-byte file"
            )

        blocks.append(Block(tag=tag, data=raw[abs_pos : abs_pos + size]))
        pos += DIR_ENTRY_SIZE

    return VjsContainer(blocks=blocks, version=version, magic=magic)


def pack(container: VjsContainer) -> bytes:
    block_count = len(container.blocks)
    dir_start = HEADER_SIZE
    payload_start = dir_start + DIR_ENTRY_SIZE * block_count

    dir_bytes = b""
    payload_bytes = b""
    running_payload_pos = payload_start

    for i, blk in enumerate(container.blocks):
        if len(blk.tag) != 4:
            raise ValueError(f"block tag must be exactly 4 bytes, got {blk.tag!r}")

        entry_pos = dir_start + i * DIR_ENTRY_SIZE
        offset_field_pos = entry_pos + 4
        offset = running_payload_pos - offset_field_pos

        dir_bytes += blk.tag + struct.pack("<II", offset, len(blk.data))
        payload_bytes += blk.data
        running_payload_pos += len(blk.data)

    body = dir_bytes + payload_bytes
    file_size = HEADER_SIZE + len(body)
    header = struct.pack(
        "<IIII", file_size, container.magic, container.version, block_count
    )
    return header + body


def pack_js_source(
    js_source: str, red2_blob: bytes = b"", *, magic: int = MAGIC, version: int = VERSION
) -> bytes:
    """Convenience wrapper: build a two-block (RED2, DATA) container from JS text."""
    container = VjsContainer(
        blocks=[
            Block(tag=b"RED2", data=red2_blob),
            Block(tag=b"DATA", data=js_source.encode("utf-8")),
        ],
        magic=magic,
        version=version,
    )
    return pack(container)
