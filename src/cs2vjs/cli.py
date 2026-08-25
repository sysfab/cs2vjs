"""
Click entry points for `cs2vjs`.

Kept intentionally thin: argument parsing and output formatting only.
Anything that touches bytes, files, or makes a decision lives in
`cs2vjs.lib` instead (see lib/__init__.py) so it stays testable and reusable
outside of Click.
"""

from __future__ import annotations

import sys
from pathlib import Path

import click

from .lib import container as vjs
from .lib import pack as packlib
from .lib.scaffold import scaffold_project


@click.group()
def main() -> None:
    """cs2vjs -- tools for CS2 point_script .vjs_c/.vts_c files (experimental, reverse-engineered)."""


@main.command()
@click.argument("directory", type=click.Path(path_type=Path), default=".")
@click.option("--name", "project_name", default=None, help="Project name (defaults to directory name).")
@click.option("--force", is_flag=True, help="Write into a non-empty directory anyway.")
@click.option(
    "--devenv/--no-devenv",
    "devenv_flag",
    default=None,
    help="Force writing (or skipping) devenv.nix/devenv.yaml/.envrc. "
    "Default: auto-detect a `devenv` install on this system.",
)
@click.option(
    "--typings/--no-typings",
    "copy_typings",
    default=True,
    help="Auto-copy point_script.d.ts from a local CS2 install into src/. Default: on.",
)
def init(
    directory: Path,
    project_name: str | None,
    force: bool,
    devenv_flag: bool | None,
    copy_typings: bool,
) -> None:
    """Scaffold a new TypeScript project for a CS2 point_script."""
    directory = Path(directory)
    name = project_name or directory.resolve().name

    try:
        result = scaffold_project(
            directory, name, force=force, with_devenv=devenv_flag, copy_typings=copy_typings
        )
    except FileExistsError as e:
        raise click.ClickException(str(e))

    written = result.written
    used_devenv = any(p.name == "devenv.nix" for p in written)

    click.echo(f"Scaffolded '{name}' in {directory.resolve()}")
    for p in written:
        click.echo(f"  wrote {p}")
    click.echo()

    if result.typings_copied:
        click.secho("found a local CS2 install -- copied point_script.d.ts into src/", fg="green")
    elif copy_typings:
        if result.cs2_found_but_no_typings:
            click.secho(
                "found a CS2 install, but not the Workshop Tools content "
                "(point_script.d.ts wasn't there).",
                fg="yellow",
            )
            click.echo(
                "  install it via Steam (Library -> Counter-Strike 2 -> gear icon -> "
                "Manage -> DLC/Tools, or just launch Hammer once), then re-run with --force,"
            )
            click.echo(
                "  or copy point_script.d.ts into src/ by hand -- see README.md for the path."
            )
        else:
            click.secho("no local CS2 install found -- skipping point_script.d.ts", fg="yellow")
            click.echo(
                "  drop point_script.d.ts into src/ yourself (see README.md for where CS2 keeps "
                "it), or re-run this command later once CS2 + Workshop Tools are installed."
            )
        click.echo()

    if used_devenv:
        click.secho("detected devenv on this system -- wrote devenv.nix", fg="cyan")
        click.echo("Next steps:")
        click.echo(f"  cd {directory}")
        click.echo("  devenv shell   # or: direnv allow")
        click.echo("  npm install")
        click.echo("  devenv shell build   # or: npm run build")
    else:
        click.echo("Next steps:")
        click.echo(f"  cd {directory}")
        click.echo("  npm install")
        click.echo("  npm run build")


@main.command()
@click.argument("js_file", type=click.Path(exists=True, path_type=Path))
@click.option("-o", "--output", type=click.Path(path_type=Path), default=None, help="Output .vjs_c path.")
@click.option(
    "--search-path",
    "search_path",
    default=None,
    help="Addon search path stored in RED2, e.g. 'csgo_addons/my_addon'. "
    "Default: 'csgo_addons/<js_file stem>'.",
)
@click.option(
    "--relative-path",
    "relative_path",
    default=None,
    help="Script path stored in RED2 as m_RelativeFilename, e.g. 'scripts/my_script.js'. "
    "Default: 'scripts/<js_file name>'.",
)
@click.option(
    "--red2-from",
    "red2_from",
    type=click.Path(exists=True, path_type=Path),
    default=None,
    help="Borrow the RED2 blob from a real compiled file instead of generating one.",
)
@click.option(
    "--no-red2",
    "no_red2",
    is_flag=True,
    help="Leave RED2 empty instead of generating or borrowing one (old default behavior).",
)
def pack(
    js_file: Path,
    output: Path | None,
    search_path: str | None,
    relative_path: str | None,
    red2_from: Path | None,
    no_red2: bool,
) -> None:
    """Pack a plain .js file into a .vjs_c container (EXPERIMENTAL)."""
    click.secho(
        "warning: this packer is a reverse-engineered, unofficial reimplementation.\n",
        fg="yellow",
        err=True,
    )

    try:
        result = packlib.pack_file(
            js_file,
            output=output,
            search_path=search_path,
            relative_path=relative_path,
            red2_from=red2_from,
            no_red2=no_red2,
        )
    except (packlib.Red2OptionError, packlib.Red2SourceError) as e:
        raise click.ClickException(str(e))

    click.echo(result.red2.message)
    if result.red2.warning:
        click.secho(result.red2.warning, fg="yellow", err=True)

    click.echo(f"wrote {result.output_path} ({result.total_bytes} bytes)")


@main.command()
@click.argument("vjs_file", type=click.Path(exists=True, path_type=Path))
@click.option("-o", "--output", type=click.Path(path_type=Path), default=None, help="Output .js path.")
@click.option("--dump-red2", type=click.Path(path_type=Path), default=None, help="Also write raw RED2 bytes here.")
def unpack(vjs_file: Path, output: Path | None, dump_red2: Path | None) -> None:
    """Extract the DATA (source) block from a .vjs_c/.vts_c file."""
    raw = vjs_file.read_bytes()
    try:
        c = vjs.parse(raw)
    except vjs.ParseError as e:
        raise click.ClickException(f"parse failed: {e}")

    data_blk = c.get("DATA")
    if data_blk is None:
        raise click.ClickException("no DATA block found")

    out_path = output or vjs_file.with_suffix(".js")
    out_path.write_bytes(data_blk.data)
    click.echo(f"wrote {out_path} ({len(data_blk.data)} bytes)")

    if dump_red2:
        red2_blk = c.get("RED2")
        if red2_blk is None:
            click.echo("no RED2 block present, nothing to dump", err=True)
        else:
            dump_red2.write_bytes(red2_blk.data)
            click.echo(f"wrote {dump_red2} ({len(red2_blk.data)} bytes)")


@main.command()
@click.argument("vjs_file", type=click.Path(exists=True, path_type=Path))
def inspect(vjs_file: Path) -> None:
    """Print header + block directory info for a .vjs_c/.vts_c file, no extraction."""
    raw = vjs_file.read_bytes()
    try:
        c = vjs.parse(raw)
    except vjs.ParseError as e:
        raise click.ClickException(f"parse failed: {e}")

    click.echo(f"file: {vjs_file}  ({len(raw)} bytes)")
    click.echo(f"magic:   {hex(c.magic)}")
    click.echo(f"version: {c.version}")
    click.echo(f"blocks:  {len(c.blocks)}")
    for b in c.blocks:
        preview = ""
        if b.tag == b"DATA":
            try:
                preview = b.data[:60].decode("utf-8", errors="replace")
            except Exception:
                preview = "<non-utf8>"
        click.echo(f"  {b.tag!r:8} size={len(b.data):>8}  {preview}")


@main.command("round-trip")
@click.argument("vjs_file", type=click.Path(exists=True, path_type=Path))
def round_trip(vjs_file: Path) -> None:
    """Parse then re-pack a .vjs_c and diff against the original -- sanity check for the codec."""
    raw = vjs_file.read_bytes()
    c = vjs.parse(raw)
    repacked = vjs.pack(c)

    if repacked == raw:
        click.secho("byte-identical round trip \u2713", fg="green")
    else:
        click.secho(
            f"round trip differs: original={len(raw)} bytes, repacked={len(repacked)} bytes",
            fg="red",
        )
        n = min(len(raw), len(repacked))
        first_diff = next((i for i in range(n) if raw[i] != repacked[i]), n)
        click.echo(f"first differing byte at offset {first_diff}")
        sys.exit(1)


if __name__ == "__main__":
    main()
