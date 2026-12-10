"""DBChangeLab source analysis: finds how application code uses databases.

A pure library: it reads a directory, never executes code, never opens network or database
connections, and returns a :class:`ScanResult` of evidence-backed facts.
"""

from dbchangelab_analysis.inventory import InventoryLimits
from dbchangelab_analysis.model import (
    Certainty,
    Component,
    ComponentKind,
    Fact,
    FileStatus,
    Operation,
    ScanResult,
    TargetKind,
)
from dbchangelab_analysis.scanner import (
    ANALYZER_VERSION,
    ScanCancelled,
    ScanMonitor,
    ScanOptions,
    scan_directory,
)

__all__ = [
    "ANALYZER_VERSION",
    "Certainty",
    "Component",
    "ComponentKind",
    "Fact",
    "FileStatus",
    "InventoryLimits",
    "Operation",
    "ScanCancelled",
    "ScanMonitor",
    "ScanOptions",
    "ScanResult",
    "TargetKind",
    "scan_directory",
]
