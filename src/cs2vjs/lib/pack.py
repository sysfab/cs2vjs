"""
Business logic behind `cs2vjs pack`: deciding what RED2 blob to embed
(generate one, borrow one from a real file, or leave it empty) and
assembling the final .vjs_c container.

Kept separate from cli.py so this is testable/reusable without Click, and
separate from container.py/vjsc/red2.py so each stays focused on one job:
container.py only knows the block-container format, red2.py only knows how
to build a ResourceEditInfo2 payload, and this module just wires the two
together based on user-facing options.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import container as vjs
from .vjsc.red2 import build_red2


class Red2OptionError(ValueError):
    """Raised when the requested RED2 source options are invalid (e.g. conflicting flags)."""


class Red2SourceError(ValueError):
    """Raised when a requested RED2 source (e.g. --red2-from donor file) can't be used."""


@dataclass
class Red2Resolution:
    blob: bytes
    """The resolved RED2 payload bytes (possibly empty)."""
    message: str
    """Human-readable summary of what was done, for CLI/log output."""
    warning: str | None = None
    """Optional caveat the caller should surface to the user."""


@dataclass
class PackResult:
    output_path: Path
    total_bytes: int
    red2: Red2Resolution


def resolve_red2(
    *,
    js_file: Path,
    js_bytes: bytes,
    search_path: str | None = None,
    relative_path: str | None = None,
    red2_from: Path | None = None,
    no_red2: bool = False,
) -> Red2Resolution:
    """Decide what RED2 blob to embed, per the --red2-from/--no-red2/generate options.

    Exactly one of: borrow (`red2_from`), suppress (`no_red2`), or generate
    (the default) applies.
    """
    if red2_from is not None and no_red2:
        raise Red2OptionError("--red2-from and --no-red2 are mutually exclusive")

    if red2_from is not None:
        donor = vjs.parse(red2_from.read_bytes())
        blk = donor.get("RED2")
        if blk is None:
            raise Red2SourceError(f"{red2_from} has no RED2 block to borrow")
        return Red2Resolution(
            blob=blk.data,
            message=f"reusing {len(blk.data)}-byte RED2 block from {red2_from}",
        )

    if no_red2:
        return Red2Resolution(
            blob=b"",
            message="--no-red2 given: RED2 block will be written empty.",
            warning="CS2 is known to reject this ('Invalid script. No valid imports found').",
        )

    resolved_search_path = search_path or f"csgo_addons/{js_file.stem}"
    resolved_relative_path = relative_path or f"scripts/{js_file.name}"
    blob = build_red2(
        js_relative_filename=resolved_relative_path,
        js_source=js_bytes,
        search_path=resolved_search_path,
    )
    return Red2Resolution(
        blob=blob,
        message=(
            f"generated {len(blob)}-byte RED2 block "
            f"({resolved_relative_path} @ {resolved_search_path})"
        ),
        warning=(
            "generated RED2 is uncompressed Binary KV3 v5 (the real sample uses LZ4)"
        ),
    )


def pack_file(
    js_file: Path,
    *,
    output: Path | None = None,
    search_path: str | None = None,
    relative_path: str | None = None,
    red2_from: Path | None = None,
    no_red2: bool = False,
) -> PackResult:
    """Pack a plain .js file into a .vjs_c container, writing it to disk.

    Raises Red2OptionError / Red2SourceError if the RED2 options can't be
    resolved; those messages are meant to be shown to the user as-is.
    """
    js_bytes = js_file.read_bytes()
    js_source = js_bytes.decode("utf-8")

    red2 = resolve_red2(
        js_file=js_file,
        js_bytes=js_bytes,
        search_path=search_path,
        relative_path=relative_path,
        red2_from=red2_from,
        no_red2=no_red2,
    )

    raw = vjs.pack_js_source(js_source, red2_blob=red2.blob)
    out_path = output or js_file.with_suffix(".vjs_c")
    _ = out_path.write_bytes(raw)

    return PackResult(output_path=out_path, total_bytes=len(raw), red2=red2)
