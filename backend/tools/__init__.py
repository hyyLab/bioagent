"""Importing this package registers every whitelisted tool."""
from backend.tools import registry as _registry_module  # noqa: F401
from backend.tools import planning, qc, deseq2, plots, enrichment, pubmed, galaxy, review  # noqa: F401
from backend.tools.registry import registry

__all__ = ["registry"]
