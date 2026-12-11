"""SQLAlchemy ORM models.

Every timestamp column holds an ISO-8601 UTC string with milliseconds
(``2026-12-09T14:55:34.357+00:00``); ``utc_now`` makes one and ``local_display``
renders one for people.
"""

import json
from datetime import datetime, timezone

from sqlalchemy import DDL, JSON, Column, Float, Index, Integer, String, Text, event
from database import Base


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def local_display(value):
    """``YYYY-MM-DD HH:MM:SS`` in the machine's local time, or None."""
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return str(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone().strftime("%Y-%m-%d %H:%M:%S")


class ExperimentRunDB(Base):
    __tablename__ = "experiment_runs"

    run_id = Column(String(36), primary_key=True)
    request_id = Column(String(100), unique=True)
    status = Column(String(24), nullable=False, index=True)
    created_at = Column(String(40), nullable=False, index=True)
    state = Column(JSON, nullable=False)

class ExperimentBatchDB(Base):
    __tablename__ = "experiment_batches"

    batch_id = Column(String(36), primary_key=True)
    run_id = Column(String(36), nullable=False, index=True)


class CampaignDB(Base):
    __tablename__ = "campaigns"

    campaign_id = Column(String(64), primary_key=True)
    status = Column(String(24), nullable=False, index=True)
    created_at = Column(String(40), nullable=False, index=True)
    state = Column(JSON, nullable=False)


class RunEventDB(Base):
    """Append-only event history of experiment runs and campaigns.

    The run/campaign ``state`` JSON carries no events; this table is the only
    record. A trigger refuses UPDATE; rows are deleted only together with their
    owner.
    """

    __tablename__ = "run_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    owner_kind = Column(String(16), nullable=False)  # "run" | "campaign"
    owner_id = Column(String(64), nullable=False)
    at = Column(String(40), nullable=False)
    type = Column(String(80), nullable=False)
    detail = Column(JSON, nullable=False)

    __table_args__ = (Index("ix_run_events_owner", "owner_kind", "owner_id", "id"),)


event.listen(RunEventDB.__table__, "after_create", DDL(
    "CREATE TRIGGER IF NOT EXISTS run_events_append_only BEFORE UPDATE ON run_events "
    "BEGIN SELECT RAISE(ABORT, 'run_events is append-only'); END"))


class ThermalProfileDB(Base):
    """Calibrated thermal plant profiles used by the temperature controller."""

    __tablename__ = "thermal_profiles"

    name = Column(String(120), primary_key=True)
    status = Column(String(24), nullable=True, index=True)
    updated_at = Column(String(40), nullable=False)
    data = Column(JSON, nullable=False)


class ThermalRunHistoryDB(Base):
    """Per-run outcome records the agent learns from (newest last)."""

    __tablename__ = "thermal_run_history"

    id = Column(Integer, primary_key=True, autoincrement=True)
    run_id = Column(String(64), nullable=True, index=True)
    created_at = Column(String(40), nullable=False, index=True)
    data = Column(JSON, nullable=False)


class DeviceBindingDB(Base):
    """Installation DC device bindings (bundled runtimes and approved drivers)."""

    __tablename__ = "device_bindings"

    binding_id = Column(String(120), primary_key=True)
    role = Column(String(40), nullable=True, index=True)
    device_id = Column(String(120), nullable=True, index=True)
    position = Column(Integer, nullable=False, default=0)
    updated_at = Column(String(40), nullable=False)
    data = Column(JSON, nullable=False)


class DeviceLeaseDB(Base):
    """Exclusive device leases (see ``services.leases``)."""

    __tablename__ = "device_leases"

    resource = Column(String(120), primary_key=True)
    owner = Column(String(120), nullable=False, index=True)
    kind = Column(String(40), nullable=False)
    acquired_at = Column(String(40), nullable=False)
    heartbeat_at = Column(String(40), nullable=False)
    expires_at = Column(String(40), nullable=False)
    expires_epoch = Column(Float, nullable=False, index=True)
    ttl_sec = Column(Float, nullable=False)
    note = Column(Text, nullable=True)


class AppMetaDB(Base):
    """Small installation facts (e.g. one-time seeding markers)."""

    __tablename__ = "app_meta"

    key = Column(String(80), primary_key=True)
    value = Column(JSON, nullable=True)
    updated_at = Column(String(40), nullable=False)


class InstrumentProfileDB(Base):
    """Instrument profiles with their embedded driver/HIL/approval state."""

    __tablename__ = "instrument_profiles"

    profile_id = Column(String(120), primary_key=True)
    position = Column(Integer, nullable=False, default=0)
    updated_at = Column(String(40), nullable=False)
    data = Column(JSON, nullable=False)


class AgentEventDB(Base):
    """Durable backend -> agent event queue (run events, review requests)."""

    __tablename__ = "agent_events"

    id = Column(Integer, primary_key=True, autoincrement=True)
    kind = Column(String(40), nullable=False, index=True)
    session_id = Column(String(100), nullable=True, index=True)
    status = Column(String(16), nullable=False, index=True)
    handled = Column(Integer, nullable=False, default=0)
    expects_response = Column(Integer, nullable=False, default=0)
    created_at = Column(String(40), nullable=False)
    updated_at = Column(String(40), nullable=True)
    payload = Column(JSON, nullable=False)
    response = Column(JSON, nullable=True)
    note = Column(Text, nullable=True)

    __table_args__ = (Index("ix_agent_events_status_id", "status", "id"),)


class LabNoteDB(Base):
    """One entry of the lab notebook: what was expected, seen and concluded."""

    __tablename__ = "lab_notes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    created_at = Column(String(40), nullable=False, index=True)
    updated_at = Column(String(40), nullable=True)
    source = Column(String(20), nullable=False, default="agent")
    title = Column(String(200), nullable=True)
    hypothesis = Column(Text, nullable=True)
    expected = Column(Text, nullable=True)
    observed = Column(Text, nullable=True)
    conclusion = Column(Text, nullable=True)
    failure_reason = Column(Text, nullable=True)
    confidence = Column(Float, nullable=True)
    tags = Column(JSON, nullable=False, default=list)
    run_id = Column(String(100), nullable=True, index=True)
    campaign_id = Column(String(100), nullable=True, index=True)
    session_id = Column(String(100), nullable=True)
    data = Column(JSON, nullable=True)


class PlanDB(Base):
    __tablename__ = "plans"

    id = Column(Integer, primary_key=True, index=True)
    plan_id = Column(String(50), unique=True, index=True)
    name = Column(String(100), index=True)
    status = Column(String(50), default="created")
    parameters = Column(Text, default="{}")
    curve_data_path = Column(String(255), nullable=True)
    image_path = Column(String(255), nullable=True)
    created_by = Column(String(50), default="Admin", nullable=False)
    tags = Column(String(255), default="", nullable=False)
    created_at = Column(String(40), default=utc_now)

    def to_dict(self):
        try:
            parameters = json.loads(self.parameters) if self.parameters else {}
        except (json.JSONDecodeError, TypeError):
            parameters = {}
        return {
            "id": self.id,
            "plan_id": self.plan_id,
            "name": self.name,
            "status": self.status,
            "parameters": parameters,
            "curve_data_path": self.curve_data_path,
            "image_path": self.image_path,
            "created_by": self.created_by,
            "tags": [t for t in self.tags.split(",") if t] if self.tags else [],
            "created_at": local_display(self.created_at)
        }

class TelemetryDataDB(Base):
    __tablename__ = "telemetry_data"

    id = Column(Integer, primary_key=True, index=True)
    plan_id = Column(String(50), index=True, nullable=False)
    run_timestamp = Column(String(50), index=True)
    current_time = Column(String(20))
    elapsed_sec = Column(Float, default=0.0)

    voltage = Column(Float, default=0.0)
    current = Column(Float, default=0.0)

    start_mode = Column(String(50), default="Start with Both")
    heat_sec = Column(Float, default=0.0)
    cool_sec = Column(Float, default=0.0)
    sample_sec = Column(Float, default=0.0)

    t1 = Column(Float)
    t2 = Column(Float)
    t3 = Column(Float)
    t4 = Column(Float)
    t5 = Column(Float)
    t6 = Column(Float)

    created_at = Column(String(40), default=utc_now)

    __table_args__ = (Index("ix_telemetry_data_plan_run", "plan_id", "run_timestamp"),)

    def to_dict(self):
        return {
            "id": self.id,
            "plan_id": self.plan_id,
            "run_timestamp": self.run_timestamp,
            "current_time": self.current_time,
            "elapsed_sec": self.elapsed_sec,
            "start_mode": self.start_mode,
            "heat_sec": self.heat_sec,
            "cool_sec": self.cool_sec,
            "sample_sec": self.sample_sec,
            "voltage": self.voltage,
            "current": self.current,
            "t1": self.t1,
            "t2": self.t2,
            "t3": self.t3,
            "t4": self.t4,
            "t5": self.t5,
            "t6": self.t6,
            "created_at": local_display(self.created_at)
        }
