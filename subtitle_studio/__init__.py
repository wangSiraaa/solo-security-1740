"""Restricted declarative grid-font importer and safe subtitle compositor."""

from .errors import (
    BudgetExceeded,
    CanvasOverflow,
    CycleDetected,
    PackageFormatError,
    PackageQuotaError,
    StaleAdmissionError,
    StudioError,
    LicenseError,
)
from .studio import FontStudio
from .engine import BUILTIN_FALLBACK_ARTIST

# Descriptive aliases for integrators looking for an importer/compositor.
FontImporter = FontStudio
SubtitleCompositor = FontStudio
from .profiles import LayoutProfile, MachinePolicy

__all__ = [
    "FontStudio",
    "FontImporter",
    "SubtitleCompositor",
    "LayoutProfile",
    "MachinePolicy",
    "BUILTIN_FALLBACK_ARTIST",
    "StudioError",
    "PackageFormatError",
    "PackageQuotaError",
    "StaleAdmissionError",
    "LicenseError",
    "BudgetExceeded",
    "CanvasOverflow",
    "CycleDetected",
]

__version__ = "1.0.0"
