"""Mutagraph: mutation testing for graph guard rules.

Public surface is intentionally small; everything the CLI does is importable
so the package can be driven from a notebook or another tool.

    from mutagraph.runner import run_mutation_campaign

The package never opens a source store for writing: work happens on a
``relate clone`` working copy that is removed again when the run ends.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.0"
