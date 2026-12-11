"""Ordered JSON-document collections stored in a SQLite table.

A collection row has the item's id as primary key, a ``position`` (insertion
order), ``updated_at``, the whole item as ``data`` and optional indexed columns
copied from the item. Sessions come from ``database.SessionLocal`` at call time,
so tests that swap the database are honoured.
"""

from __future__ import annotations

import copy
import threading
from typing import Callable

from sqlalchemy import func, select

import database
from models import AppMetaDB, utc_now


class DocumentCollection:
    def __init__(self, model, id_key: str, *, columns: Callable[[dict], dict] | None = None,
                 session_factory=None):
        self.model = model
        self.id_key = id_key
        self.columns = columns or (lambda _item: {})
        self._session_factory = session_factory
        self._lock = threading.RLock()

    def _session(self):
        return (self._session_factory or database.SessionLocal)()

    def _id_column(self):
        return getattr(self.model, self.id_key)

    def list(self) -> list[dict]:
        with self._lock, self._session() as db:
            rows = db.scalars(select(self.model).order_by(self.model.position, self._id_column()))
            return [copy.deepcopy(row.data) for row in rows]

    def get(self, item_id: str) -> dict | None:
        with self._lock, self._session() as db:
            row = db.get(self.model, item_id)
            return copy.deepcopy(row.data) if row is not None else None

    def require(self, item_id: str, label: str = "item") -> dict:
        item = self.get(item_id)
        if item is None:
            raise KeyError(f"Unknown {label}: {item_id}")
        return item

    def find_one(self, **filters) -> dict | None:
        """First item whose indexed columns equal ``filters``."""
        with self._lock, self._session() as db:
            query = select(self.model)
            for name, value in filters.items():
                query = query.where(getattr(self.model, name) == value)
            row = db.scalars(query.order_by(self.model.position).limit(1)).first()
            return copy.deepcopy(row.data) if row is not None else None

    def put(self, item: dict) -> dict:
        item_id = item.get(self.id_key)
        if not item_id:
            raise ValueError(f"item has no '{self.id_key}'")
        data = copy.deepcopy(item)
        with self._lock, self._session() as db:
            row = db.get(self.model, item_id)
            if row is None:
                position = int(db.scalar(select(func.coalesce(func.max(self.model.position), -1))) + 1)
                row = self.model(**{self.id_key: item_id}, position=position)
                db.add(row)
            row.data = data
            row.updated_at = utc_now()
            for name, value in self.columns(data).items():
                setattr(row, name, value)
            db.commit()
        return copy.deepcopy(data)

    def delete(self, item_id: str) -> bool:
        with self._lock, self._session() as db:
            row = db.get(self.model, item_id)
            if row is None:
                return False
            db.delete(row)
            db.commit()
            return True

    def is_empty(self) -> bool:
        with self._session() as db:
            return db.scalar(select(func.count()).select_from(self.model)) == 0


def get_meta(key: str, session_factory=None):
    with (session_factory or database.SessionLocal)() as db:
        row = db.get(AppMetaDB, key)
        return row.value if row is not None else None


def set_meta(key: str, value, session_factory=None):
    with (session_factory or database.SessionLocal)() as db:
        row = db.get(AppMetaDB, key)
        if row is None:
            db.add(AppMetaDB(key=key, value=value, updated_at=utc_now()))
        else:
            row.value, row.updated_at = value, utc_now()
        db.commit()
