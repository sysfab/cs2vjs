"""
Build a real Binary KV3 v5 RED2 block (`ResourceEditInfo2`) for a compiled
`.vjs_c`, instead of leaving RED2 empty.

The schema below is not guessed -- it's the exact tree produced by decoding
a real, Valve-compiled RED2 block with `kv3.binary.read()` (see PROBLEM.md,
"The real `ResourceEditInfo2` schema (confirmed, not guessed)"). This module
only assembles that tree from a script's dependency info and hands it to
`kv3.binary.write()`; it has no JavaScript-parsing knowledge of its own --
callers (the bundler/packer) are responsible for figuring out *what* the
script depends on and passing that in as plain `InputDependency` entries.

Two things this module deliberately does NOT do yet (see PROBLEM.md "Open
questions"):

* Compression. `kv3.binary.write()` only emits `compressionMethod = 0`
  (uncompressed). The real sample uses LZ4 (method 1). This is
  format-legal KV3 v5 and round-trips through our own reader, but has not
  been validated against CS2's own resource loader.
* In-game validation. Nothing produced by this module has been confirmed
  to load in CS2 yet.
"""

from __future__ import annotations

import zlib
from dataclasses import dataclass

from ..kv3 import binary as kv3_binary
from ..kv3.types import KV3Int, KV3Object, kv3_object


def file_crc32(data: bytes) -> int:
    """`m_nFileCRC` as CS2 stores it -- plain CRC-32 (zlib's algorithm).

    Confirmed against the real sample: `zlib.crc32(extracted.js's bytes)`
    equals the `m_nFileCRC` (3187202527) found in `extracted.vjs_c`'s RED2
    block for `scripts/movement_hub.js`.
    """
    return zlib.crc32(data) & 0xFFFFFFFF


@dataclass
class InputDependency:
    """One entry of `m_InputDependencies`.

    A real single-file point_script has *two* of these (confirmed from the
    sample, not obvious from PROBLEM.md's original task description): the
    `.js` source itself, and the compiled `.vjs` output it produces --
    typically `optional=True, file_exists=False, file_crc=0` for the latter,
    since it doesn't exist yet at compile time.
    """

    relative_filename: str
    search_path: str
    file_crc: int = 0
    optional: bool = False
    file_exists: bool = True
    is_game_file: bool = False

    def to_kv3(self) -> KV3Object:
        return kv3_object(
            {
                "m_RelativeFilename": self.relative_filename,
                "m_SearchPath": self.search_path,
                # Written as a plain uint32 for every entry. The real sample
                # has one entry encoded as int64(0) instead -- per PROBLEM.md
                # that's a Valve-writer size-optimization (the INT64_ZERO
                # compact node type) picked because the *value* was zero,
                # not because the field's type changes per entry. A real
                # reader (ours included) accepts uint32 here regardless.
                "m_nFileCRC": KV3Int(self.file_crc, width=32, signed=False),
                "m_bOptional": self.optional,
                "m_bFileExists": self.file_exists,
                "m_bIsGameFile": self.is_game_file,
            }
        )


# --- fixed sub-structures --------------------------------------------------
# Confirmed identical in the real sample; not derived from the script being
# compiled, just constant CS2 JavaScript-pipeline metadata. Kept private so
# build_red2()'s public surface stays "give me dependencies, get back bytes".


def _argument_dependencies() -> list[KV3Object]:
    return [
        kv3_object(
            {
                "m_ParameterName": "___OverrideInputData___",
                "m_ParameterType": "BinaryBlobArg",
                "m_nFingerprint": KV3Int(0, width=64),
                "m_nFingerprintDefault": KV3Int(0, width=64),
            }
        )
    ]


def _special_dependencies() -> list[KV3Object]:
    return [
        kv3_object(
            {
                "m_String": "JavaScript Compiler Version",
                "m_CompilerIdentifier": "CompileJavaScript",
                "m_nFingerprint": KV3Int(4, width=32, signed=False),
                "m_nUserData": KV3Int(0, width=64),
            }
        ),
        kv3_object(
            {
                "m_String": "Panorama Preprocessor Presence/Version",
                "m_CompilerIdentifier": "CompileJavaScript",
                "m_nFingerprint": KV3Int(0, width=64),
                "m_nUserData": KV3Int(0, width=64),
            }
        ),
    ]


def build_resource_edit_info2(input_dependencies: list[InputDependency]) -> KV3Object:
    """Build the `ResourceEditInfo2` KV3 tree (not yet serialized to bytes)."""
    return kv3_object(
        {
            "m_InputDependencies": [d.to_kv3() for d in input_dependencies],
            "m_AdditionalInputDependencies": [],
            "m_ArgumentDependencies": _argument_dependencies(),
            "m_SpecialDependencies": _special_dependencies(),
            "m_SpecialInputDependencies": [],
            "m_AdditionalRelatedFiles": [],
            "m_ChildResourceList": [],
            "m_WeakReferenceList": [],
            "m_SearchableUserData": {"IsChildResource": KV3Int(0, width=64)},
            "m_SubassetReferences": None,
            "m_SubassetDefinitions": None,
        }
    )


def build_red2(
    *,
    js_relative_filename: str,
    js_source: bytes,
    search_path: str,
    vjs_relative_filename: str | None = None,
) -> bytes:
    """Build a complete RED2 block (KV3 v5 header + `ResourceEditInfo2`
    payload) for a single-file point_script.

    Args:
        js_relative_filename: path of the script source relative to the
            addon's content root, e.g. ``"scripts/my_script.js"``.
        js_source: the script's raw bytes, used only to compute
            ``m_nFileCRC`` (via `file_crc32`).
        search_path: the addon's search path, e.g.
            ``"csgo_addons/my_addon"``.
        vjs_relative_filename: path of the *compiled* `.vjs` output. Default:
            `js_relative_filename` with its extension swapped to `.vjs`.

    Returns:
        The raw RED2 block bytes -- ready to drop straight into a `.vjs_c`
        container's ``RED2`` block (see `container.Block`).
    """
    if vjs_relative_filename is None:
        vjs_relative_filename = js_relative_filename.rsplit(".", 1)[0] + ".vjs"

    dependencies = [
        InputDependency(
            relative_filename=js_relative_filename,
            search_path=search_path,
            file_crc=file_crc32(js_source),
            optional=False,
            file_exists=True,
            is_game_file=False,
        ),
        InputDependency(
            relative_filename=vjs_relative_filename,
            search_path=search_path,
            file_crc=0,
            optional=True,
            file_exists=False,
            is_game_file=False,
        ),
    ]

    tree = build_resource_edit_info2(dependencies)
    return kv3_binary.write(tree)
