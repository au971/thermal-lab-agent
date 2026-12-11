"""Agent-facing capability SDK for lab protocols.

Protocols are plain Python executed by the backend inside a restricted
namespace. They talk to devices only through ``lab`` (LabSession); they may
import a few pure modules (math, statistics, random, json, time, datetime,
numpy) but not hardware libraries, files or processes.
"""

from lab_sdk.errors import (
    ProtocolAbort, ProtocolBudgetExceeded, ProtocolCancelled, ProtocolError,
)
from lab_sdk.runner import run_protocol
from lab_sdk.session import LabSession
from lab_sdk.validator import validate_protocol

__all__ = [
    "LabSession",
    "ProtocolAbort",
    "ProtocolBudgetExceeded",
    "ProtocolCancelled",
    "ProtocolError",
    "run_protocol",
    "validate_protocol",
]
