import services.data_service as data_service
from services.data_service import DataService
from models import PlanDB, TelemetryDataDB

def test_none_temps_written_as_null_and_empty_cell(db_session, monkeypatch, tmp_path):

    monkeypatch.setattr(data_service, "__file__", str(tmp_path / "services" / "data_service.py"))

    db_session.add(PlanDB(plan_id="plan_1", name="test"))
    db_session.commit()

    file_path = DataService.log_telemetry_data(
        db=db_session,
        plan_id="plan_1",
        plan_name="test",
        run_timestamp="20260101_000000",
        current_time="00:00:00",
        elapsed_sec=0.0,
        current_volt=5.0,
        current_curr=1.0,
        t1=None, t2=None, t3=None, t4=None, t5=None, t6=None,
    )

    row = db_session.query(TelemetryDataDB).first()
    assert row.t1 is None
    assert row.t6 is None

    with open(file_path, encoding="utf-8") as f:
        lines = f.readlines()
    header = lines[0].strip().split(",")
    data = lines[1].strip().split(",")
    t1_idx = header.index("Temp 1")
    assert data[t1_idx] == ""
    assert data[t1_idx + 5] == ""
