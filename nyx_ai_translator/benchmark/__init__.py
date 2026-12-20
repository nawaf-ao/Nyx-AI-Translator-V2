"""Private real-corrections benchmark (Phase 23 R5).

The code ships with Nyx; the data never does. Items are built from private,
already-paid evidence (accepted corrections and audited good cues) into a
folder the user chooses, outside the distributable.
"""

from .dataset import SCHEMA, BenchmarkItem, import_benchmark, load_items, verify_benchmark

__all__ = ["SCHEMA", "BenchmarkItem", "import_benchmark", "load_items", "verify_benchmark"]
