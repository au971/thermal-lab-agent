"""Instrument profile storage: the ``instrument_profiles`` table.

Profiles can contain serial numbers and site-specific addresses; they live in
the (gitignored) Lab OS database like every other installation record.
"""
from __future__ import annotations

from document_store import DocumentCollection
from models import InstrumentProfileDB


def profile_collection(session_factory=None) -> DocumentCollection:
    return DocumentCollection(InstrumentProfileDB, "profile_id", session_factory=session_factory)
