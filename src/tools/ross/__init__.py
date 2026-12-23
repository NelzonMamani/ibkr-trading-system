"""Expose the repository's Ross commands when src/tools owns the tools package."""

from pathlib import Path

# Resolve this one subpackage only. Do not alter sys.path or shadow sibling tools.
__path__ = [str(Path(__file__).resolve().parents[3] / "tools" / "ross")]
