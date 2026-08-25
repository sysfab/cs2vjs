"""
cs2vjs.lib -- all non-CLI logic: the .vjs_c container codec, project
scaffolding, CS2 typings discovery, the Binary KV3 v5 codec, and RED2/
ResourceEditInfo2 generation.

cli.py should only parse arguments and format output; anything that reads
or writes bytes, walks the filesystem, or makes a decision belongs here
instead, so it can be tested and reused without going through Click.
"""

from __future__ import annotations
