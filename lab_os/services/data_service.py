"""Persist one telemetry sample to a per-run CSV and the SQLite DB."""

import os
import csv
import datetime
from sqlalchemy.orm import Session
from models import PlanDB, TelemetryDataDB
from services.plan_service import find_best_matching_plan, get_plan_by_id
from utils.time_utils import format_elapsed_str

def clean_start_mode(mode: str) -> str:

    mapping = {
        "Start with DC": "DC",
        "Start with Laser": "Laser",
        "Start with Both": "DC & Laser",
        "Start Both": "DC & Laser",
        "Start VLM Only": "VLM",
        "VLM": "VLM"
    }
    return mapping.get(mode, mode)

class DataService:
    @staticmethod
    def get_plan_first_run_time(db: Session, plan_id: str) -> datetime.datetime | None:

        plan = get_plan_by_id(db, plan_id)
        plan_name = plan.name if plan else plan_id

        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        plan_root_dir = os.path.normpath(os.path.join(base_dir, "collected_data", plan_name))

        if not os.path.exists(plan_root_dir):
            return None

        run_times = []
        for d in os.listdir(plan_root_dir):
            if os.path.isdir(os.path.join(plan_root_dir, d)):
                try:
                    dt = datetime.datetime.strptime(d, "%Y%m%d_%H%M%S")
                    run_times.append(dt)
                except ValueError:
                    continue

        if run_times:
            run_times.sort()
            return run_times[0]
        return None

    @staticmethod
    def log_telemetry_data(
        db: Session,
        plan_id: str,
        plan_name: str,
        run_timestamp: str,
        current_time: str,
        elapsed_sec: float,
        current_volt: float,
        current_curr: float,
        t1: float = None,
        t2: float = None,
        t3: float = None,
        t4: float = None,
        t5: float = None,
        t6: float = None,
        start_mode: str = "VLM",
        heat_sec: float = 0.0,
        cool_sec: float = 0.0,
        sample_sec: float = 0.0,
        data_labels: list = None
    ) -> str:

        if not data_labels or len(data_labels) != 6:
            data_labels = ["Temp 1", "Temp 2", "Temp 3", "Temp 4", "Temp 5", "Temp 6"]

        formatted_mode = clean_start_mode(start_mode)
        formatted_heat = format_elapsed_str(heat_sec)
        formatted_cool = format_elapsed_str(cool_sec)
        formatted_elapsed = format_elapsed_str(elapsed_sec, sample_sec)

        plan = get_plan_by_id(db, plan_id)
        if not plan and plan_name:
            plan = find_best_matching_plan(db, plan_name)

        if not plan:
            raise ValueError(f"No experiment plan with name or ID '{plan_id}' found in database")

        actual_plan_name = plan.name

        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        plan_dir = os.path.normpath(os.path.join(base_dir, "collected_data", actual_plan_name, run_timestamp))
        os.makedirs(plan_dir, exist_ok=True)

        file_path = os.path.join(plan_dir, f"{run_timestamp}.csv")
        file_exists = os.path.exists(file_path)
        is_empty = os.path.getsize(file_path) == 0 if file_exists else True

        if plan.curve_data_path != file_path:
            plan.curve_data_path = file_path
            db.commit()

        if is_empty:
            with open(file_path, mode="w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow([
                    "Time", "Elapsed", "Start Mode", "Heat", "Cool", "Sample(s)",
                    *data_labels,
                    "Voltage (V)", "Current (A)"
                ])

        with open(file_path, mode="a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow([
                current_time, formatted_elapsed,
                formatted_mode, formatted_heat, formatted_cool, sample_sec,
                t1, t2, t3, t4, t5, t6,
                current_volt, current_curr
            ])

        try:
            telemetry_record = TelemetryDataDB(
                plan_id=plan.plan_id,
                run_timestamp=run_timestamp,
                current_time=current_time,
                elapsed_sec=elapsed_sec,
                voltage=current_volt,
                current=current_curr,
                start_mode=formatted_mode,
                heat_sec=heat_sec,
                cool_sec=cool_sec,
                sample_sec=sample_sec,
                t1=t1, t2=t2, t3=t3, t4=t4, t5=t5, t6=t6
            )
            db.add(telemetry_record)
            db.commit()
        except Exception as db_err:
            db.rollback()
            print(f"[DataService Warning] Telemetry DB sync failed, degraded to CSV-only: {db_err}")

        return file_path