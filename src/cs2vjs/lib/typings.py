"""
Locates a local Counter-Strike 2 install and copies the official
`point_script.d.ts` (+ Valve's matching `tsconfig.json`) out of it, so
scaffolded projects get real editor tooling instead of `any`-typed globals.

Valve ships these two files at:
    <CS2 content>/csgo/maps/editor/zoo/scripts/point_script.d.ts
    <CS2 content>/csgo/maps/editor/zoo/scripts/tsconfig.json

That path only exists if the "Counter-Strike 2 Workshop Tools" content
(Hammer / Tools Mode) has been installed via Steam -- a plain CS2 install
alone does not include it. We treat "found CS2 but not the file" and
"no CS2 at all" as distinct, more helpful cases.

Steam library discovery is intentionally low-tech: parse `libraryfolders.vdf`
for `"path"` entries with a regex rather than pulling in a full VDF parser
dependency for one file.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

APP_ID = "730"  # Counter-Strike 2 (and CS:GO before it) on Steam
REL_SCRIPTS_DIR = Path("content/csgo/maps/editor/zoo/scripts")
DTS_NAME = "point_script.d.ts"
TSCONFIG_NAME = "tsconfig.json"


@dataclass
class FoundTypings:
    dts_path: Path
    tsconfig_path: Path | None
    cs2_root: Path


def _candidate_steam_roots() -> list[Path]:
    """Default Steam install locations to probe, before even reading libraryfolders.vdf."""
    home = Path.home()
    roots = [
        # Windows
        Path("C:/Program Files (x86)/Steam"),
        Path("C:/Program Files/Steam"),
        # macOS
        home / "Library/Application Support/Steam",
        # Linux (native + common package managers)
        home / ".steam/steam",
        home / ".steam/root",
        home / ".local/share/Steam",
        # Linux (Flatpak)
        home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
        # Linux (Snap)
        home / "snap/steam/common/.local/share/Steam",
    ]
    return [r for r in roots if r.exists()]


def _parse_library_folders(steam_root: Path) -> list[Path]:
    """Extract every `"path"` entry from steamapps/libraryfolders.vdf, if present."""
    vdf_path = steam_root / "steamapps" / "libraryfolders.vdf"
    if not vdf_path.is_file():
        return []

    try:
        text = vdf_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    # Lines look like: "path"		"D:\\SteamLibrary"
    paths = re.findall(r'"path"\s*"([^"]+)"', text)
    return [Path(p.replace("\\\\", "\\")) for p in paths]


def _all_library_roots() -> list[Path]:
    seen: list[Path] = []
    for steam_root in _candidate_steam_roots():
        if steam_root not in seen:
            seen.append(steam_root)
        for lib in _parse_library_folders(steam_root):
            if lib not in seen:
                seen.append(lib)
    return seen


def find_cs2_install() -> Path | None:
    """Return the CS2 install dir (.../common/Counter-Strike Global Offensive), if any."""
    for lib_root in _all_library_roots():
        candidate = lib_root / "steamapps" / "common" / "Counter-Strike Global Offensive"
        if candidate.is_dir():
            return candidate
    return None


def find_point_script_dts() -> FoundTypings | None:
    """Locate point_script.d.ts (and its sibling tsconfig.json) inside a CS2 install.

    Returns None if no CS2 install is found *or* it's found but doesn't have
    the Workshop Tools content installed (caller should distinguish those
    with find_cs2_install() if it wants a more specific message).
    """
    cs2_root = find_cs2_install()
    if cs2_root is None:
        return None

    scripts_dir = cs2_root / REL_SCRIPTS_DIR
    dts_path = scripts_dir / DTS_NAME
    if not dts_path.is_file():
        return None

    tsconfig_path = scripts_dir / TSCONFIG_NAME
    return FoundTypings(
        dts_path=dts_path,
        tsconfig_path=tsconfig_path if tsconfig_path.is_file() else None,
        cs2_root=cs2_root,
    )


def copy_typings_into(found: FoundTypings, src_dir: Path) -> list[Path]:
    """Copy point_script.d.ts (and tsconfig.json, if found) into a project's src/ dir.

    We copy tsconfig.json under a different name (tsconfig.valve-reference.json)
    since the project already has its own tsconfig.json at the project root and
    we don't want to silently clobber it -- Valve's copy is left as a reference.
    """
    src_dir.mkdir(parents=True, exist_ok=True)

    written: list[Path] = []

    dts_dest = src_dir / DTS_NAME
    dts_dest.write_bytes(found.dts_path.read_bytes())
    written.append(dts_dest)

    if found.tsconfig_path is not None:
        ref_dest = src_dir / "tsconfig.valve-reference.json"
        ref_dest.write_bytes(found.tsconfig_path.read_bytes())
        written.append(ref_dest)

    return written
