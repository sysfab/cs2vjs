"""
Pure-Python object model for a KeyValues3 (KV3) document.

This module has zero knowledge of the binary v5 wire format -- it's just a
typed tree you build up (or that a binary reader hands you back), matching
the shape used by ValveResourceFormat's `KVObject` / `KVValue`:

    KV3Object({
        "m_InputDependencies": KV3Array([
            KV3Object({
                "m_RelativeFilename": KV3String("scripts/foo.js"),
                "m_bOptional": KV3Bool(False),
            }),
        ]),
    })

`kv3_value()` converts plain Python values (dict/list/str/bool/int/float/
bytes/None) into this tree automatically, since most callers (e.g.
`vjsc/red2.py`) will find it more convenient to build native Python
structures than to spell out every wrapper type by hand.

Integers default to signed 32-bit (`KV3BinaryNodeType.INT32`), matching what
ValveResourceFormat's binary writer would pick for a plain `int` -- pass an
explicit `width`/`signed` if a field needs to round-trip as INT64/UINT32/etc.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Union

# --- flags -------------------------------------------------------------
# Mirrors ValveResourceFormat's KVFlag enum (Serialization/KeyValues/KVFlag.cs).
# Only None/Resource/ResourceName/Panorama are common in practice; the rest
# are included for completeness when reading real files.
FLAG_NONE = 0
FLAG_RESOURCE = 1
FLAG_RESOURCE_NAME = 2
FLAG_PANORAMA = 8
FLAG_SOUND_EVENT = 16
FLAG_SUB_CLASS = 32
FLAG_ENTITY_NAME = 64


@dataclass
class KV3Value:
    """Base class for every node in a KV3 tree. Not instantiated directly."""

    flag: int = field(default=FLAG_NONE, kw_only=True)


@dataclass
class KV3Null(KV3Value):
    pass


@dataclass
class KV3Bool(KV3Value):
    value: bool


@dataclass
class KV3Int(KV3Value):
    """A whole number. `width` is 16/32/64 bits; `signed` picks INT vs UINT."""

    value: int
    width: int = 32
    signed: bool = True

    def __post_init__(self) -> None:
        if self.width not in (16, 32, 64):
            raise ValueError(f"KV3Int width must be 16, 32, or 64, got {self.width}")


@dataclass
class KV3Float(KV3Value):
    """32-bit float (KV3BinaryNodeType.FLOAT). Use KV3Double for 64-bit."""

    value: float


@dataclass
class KV3Double(KV3Value):
    value: float


@dataclass
class KV3String(KV3Value):
    value: str


@dataclass
class KV3BinaryBlob(KV3Value):
    value: bytes


@dataclass
class KV3Array(KV3Value):
    items: list[KV3Value] = field(default_factory=list)


@dataclass
class KV3Object(KV3Value):
    """An ordered string-keyed map -- KV3's "object"/collection node."""

    members: dict[str, KV3Value] = field(default_factory=dict)


# What kv3_value() accepts as shorthand for a KV3Value tree.
PyValue = Union[
    None,
    bool,
    int,
    float,
    str,
    bytes,
    list["PyValue"],
    dict[str, "PyValue"],
    KV3Value,
]


def kv3_value(value: PyValue) -> KV3Value:
    """Convert a plain Python value (or an already-built KV3Value) into a KV3Value tree.

    NOTE: `bool` must be checked before `int` -- in Python, `bool` is a
    subclass of `int`, so `isinstance(True, int)` is also true.
    """
    if isinstance(value, KV3Value):
        return value
    if value is None:
        return KV3Null()
    if isinstance(value, bool):
        return KV3Bool(value)
    if isinstance(value, int):
        return KV3Int(value)
    if isinstance(value, float):
        return KV3Double(value)
    if isinstance(value, str):
        return KV3String(value)
    if isinstance(value, (bytes, bytearray)):
        return KV3BinaryBlob(bytes(value))
    if isinstance(value, list):
        return KV3Array([kv3_value(v) for v in value])
    if isinstance(value, dict):
        return KV3Object({k: kv3_value(v) for k, v in value.items()})
    raise TypeError(f"cannot convert {type(value)!r} to a KV3Value")


def kv3_object(members: dict[str, PyValue]) -> KV3Object:
    """Convenience wrapper: kv3_object({...}) instead of kv3_value({...})."""
    result = kv3_value(members)
    assert isinstance(result, KV3Object)
    return result


def to_python(value: KV3Value) -> Any:
    """Inverse of kv3_value(): unwrap a KV3Value tree back to plain Python.

    Useful for tests/debugging (e.g. printing what a real RED2 block decoded
    to) without having to match on every KV3Value subclass by hand.
    """
    if isinstance(value, KV3Null):
        return None
    if isinstance(value, (KV3Bool, KV3Int, KV3Float, KV3Double, KV3String)):
        return value.value
    if isinstance(value, KV3BinaryBlob):
        return value.value
    if isinstance(value, KV3Array):
        return [to_python(v) for v in value.items]
    if isinstance(value, KV3Object):
        return {k: to_python(v) for k, v in value.members.items()}
    raise TypeError(f"unknown KV3Value subclass: {type(value)!r}")
