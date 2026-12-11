"""Plan lifecycle: fuzzy matching, multi-run CSV parsing, ZIP export."""

import os
import io
import re
import csv
import json
import glob
import shutil
import uuid
import zipfile
from typing import List, Dict, Any, Optional
from sqlalchemy.orm import Session
from models import PlanDB, local_display
from difflib import SequenceMatcher
from utils.time_utils import format_elapsed_str, parse_elapsed_sec

def parse_clock_sec(time_str: str) -> float:

    time_str = str(time_str).strip()
    if not time_str:
        return 0.0
    if ' ' in time_str:
        time_str = time_str.split(' ')[-1]

    parts = time_str.split(':')
    if len(parts) == 3:
        return float(parts[0]) * 3600.0 + float(parts[1]) * 60.0 + float(parts[2])
    elif len(parts) == 2:
        return float(parts[0]) * 3600.0 + float(parts[1]) * 60.0
    return 0.0

def normalize_string(s: str) -> str:

    if not s:
        return ""
    return re.sub(r'[\s_]+', '', s.lower())

def get_plan_by_id(db: Session, plan_id: str) -> Optional[PlanDB]:

    if not plan_id:
        return None
    return db.query(PlanDB).filter(PlanDB.plan_id == plan_id).first()

def find_best_matching_plan(db: Session, user_input: str) -> Optional[PlanDB]:

    if not user_input:
        return None

    all_plans = db.query(PlanDB).all()
    if not all_plans:
        return None

    for p in all_plans:
        if p.plan_id == user_input or p.name == user_input:
            return p

    norm_input = normalize_string(user_input)
    for p in all_plans:
        if normalize_string(p.plan_id) == norm_input or normalize_string(p.name) == norm_input:
            return p

    if len(norm_input) >= 3:
        for p in all_plans:
            norm_name = normalize_string(p.name)
            if norm_input in norm_name or norm_name in norm_input:
                return p

    best_match = None
    highest_ratio = 0.0
    for p in all_plans:
        ratio = SequenceMatcher(None, norm_input, normalize_string(p.name)).ratio()
        if ratio > highest_ratio and ratio >= 0.6:
            highest_ratio = ratio
            best_match = p

    return best_match

def filter_csv_columns(rows, columns):

    if not columns or not rows:
        return rows
    keep = []
    if 'time' in columns:
        keep.append(0)
    if 'elapsed' in columns:
        keep.extend([1, 2, 3, 4, 5])
    for i in range(6):
        if f'data{i + 1}' in columns:
            keep.append(6 + i)
    if 'voltage' in columns:
        keep.append(12)
    if 'current' in columns:
        keep.append(13)
    keep.sort()
    return [[row[i] for i in keep if i < len(row)] for row in rows]

class PlanService:
    @staticmethod
    def get_base_dir() -> str:
        return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    @classmethod
    def get_collected_data_dir(cls) -> str:
        return os.path.normpath(os.path.join(cls.get_base_dir(), "collected_data"))

    @staticmethod
    def _fix_curve_path(old_path: Optional[str], old_name: str, new_name: str) -> Optional[str]:
        if not old_path:
            return old_path
        pattern = re.compile(rf"collected_data[/\\]{re.escape(old_name)}(?=[/\\]|$)")
        return pattern.sub(f"collected_data/{new_name}", old_path)

    @classmethod
    def sync_and_get_all_plans(cls, db: Session) -> List[Dict[str, Any]]:
        collected_data_dir = cls.get_collected_data_dir()
        meta_id_to_foldername = {}

        if os.path.exists(collected_data_dir):
            local_folders = [f for f in os.listdir(collected_data_dir) if os.path.isdir(os.path.join(collected_data_dir, f))]
            for folder in local_folders:
                meta_path = os.path.join(collected_data_dir, folder, ".vlm_meta")
                if os.path.exists(meta_path):
                    try:
                        with open(meta_path, "r", encoding="utf-8") as f:
                            meta_data = json.load(f)
                            if "plan_id" in meta_data:
                                meta_id_to_foldername[meta_data["plan_id"]] = folder
                    except Exception:
                        pass

        plans = db.query(PlanDB).all()
        need_re_query = False

        for plan in plans:
            current_local_folder = meta_id_to_foldername.get(plan.plan_id)
            if current_local_folder:
                if plan.name != current_local_folder:
                    old_name = plan.name
                    plan.name = current_local_folder
                    plan.curve_data_path = cls._fix_curve_path(plan.curve_data_path, old_name, current_local_folder)
                    db.commit()
                    need_re_query = True
            else:
                db.delete(plan)
                db.commit()
                need_re_query = True

        if need_re_query:
            plans = db.query(PlanDB).all()

        return [
            {
                "id": p.plan_id,
                "name": p.name,
                "created_by": p.created_by,
                "created_at": local_display(p.created_at),
                "tags": [t for t in p.tags.split(",") if t] if p.tags else []
            }
            for p in plans
        ]

    @classmethod
    def create_new_plan(cls, db: Session, name: str, created_by: str, tags: List[str]) -> PlanDB:
        requested_name = name.strip()
        project_dir = os.path.normpath(os.path.join(cls.get_collected_data_dir(), requested_name))
        os.makedirs(project_dir, exist_ok=True)

        new_id = f"plan_{uuid.uuid4().hex[:8]}"

        meta_path = os.path.join(project_dir, ".vlm_meta")
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump({"plan_id": new_id}, f, ensure_ascii=False, indent=4)

        tags_str = ",".join([t.strip() for t in tags if t.strip()])
        new_plan = PlanDB(plan_id=new_id, name=requested_name, created_by=created_by, tags=tags_str)

        db.add(new_plan)
        db.commit()
        db.refresh(new_plan)
        return new_plan

    @classmethod
    def rename_plan(cls, db: Session, plan_id: str, new_name: str) -> Optional[PlanDB]:

        plan = get_plan_by_id(db, plan_id)
        if not plan:
            return None

        old_name = plan.name
        new_name = new_name.strip()
        if old_name == new_name:
            return plan

        old_dir = os.path.normpath(os.path.join(cls.get_collected_data_dir(), old_name))
        new_dir = os.path.normpath(os.path.join(cls.get_collected_data_dir(), new_name))

        if os.path.exists(old_dir):
            try:
                os.rename(old_dir, new_dir)
            except Exception as e:
                print(f"[Service Error] Disk rename failed: {e}")
        else:
            os.makedirs(new_dir, exist_ok=True)

        plan.curve_data_path = cls._fix_curve_path(plan.curve_data_path, old_name, new_name)
        plan.name = new_name
        db.commit()
        return plan

    @classmethod
    def delete_plan(cls, db: Session, plan_id: str) -> Optional[str]:

        plan = get_plan_by_id(db, plan_id)
        if not plan:
            return None

        deleted_name = plan.name
        project_dir = os.path.normpath(os.path.join(cls.get_collected_data_dir(), deleted_name))

        if os.path.exists(project_dir):
            shutil.rmtree(project_dir)

        db.delete(plan)
        db.commit()
        return deleted_name

    @classmethod
    def apply_custom_labels_to_csvs(cls, db: Session, plan_id: str, labels: Dict[str, Any]) -> bool:
        plan = get_plan_by_id(db, plan_id)
        if not plan:
            return False

        plan_root_dir = os.path.normpath(os.path.join(cls.get_collected_data_dir(), plan.name))
        if not os.path.exists(plan_root_dir):
            return False

        csv_files = glob.glob(os.path.join(plan_root_dir, "**", "*.csv"), recursive=True)
        if not csv_files:
            return True

        for file_path in csv_files:
            try:
                with open(file_path, mode='r', encoding='utf-8-sig', newline='') as f:
                    reader = csv.reader(f)
                    rows = list(reader)

                if not rows or len(rows) == 0:
                    continue

                headers = rows[0]

                if len(headers) >= 14:
                    if labels.get("data1"): headers[6] = str(labels["data1"])
                    if labels.get("data2"): headers[7] = str(labels["data2"])
                    if labels.get("data3"): headers[8] = str(labels["data3"])
                    if labels.get("data4"): headers[9] = str(labels["data4"])
                    if labels.get("data5"): headers[10] = str(labels["data5"])
                    if labels.get("data6"): headers[11] = str(labels["data6"])
                    if labels.get("voltage"): headers[12] = str(labels["voltage"])
                    if labels.get("current"): headers[13] = str(labels["current"])

                    rows[0] = headers

                    with open(file_path, mode='w', encoding='utf-8-sig', newline='') as f:
                        writer = csv.writer(f)
                        writer.writerows(rows)

            except Exception as e:
                print(f"[PlanService] Failed to sync header to file {file_path}: {e}")
                continue

        return True

    @classmethod
    def parse_multi_run_csv(cls, db: Session, plan_id: str,
                            latest_only: bool = False) -> Optional[List[Dict[str, Any]]]:

        plan = find_best_matching_plan(db, plan_id)
        if not plan:
            return None

        plan_root_dir = os.path.normpath(os.path.join(cls.get_collected_data_dir(), plan.name))
        if not os.path.exists(plan_root_dir):
            return None

        csv_files = glob.glob(os.path.join(plan_root_dir, "**", "*.csv"), recursive=True)
        if not csv_files:
            return None

        csv_files.sort()
        if latest_only:
            csv_files = csv_files[-1:]
        runs_data = []

        def safe_float(val, default=0.0) -> float:
            if val is None or val == "":
                return default
            try:
                return float(val)
            except (ValueError, TypeError):
                return default

        for file_path in csv_files:
            file_name = os.path.basename(file_path)
            run_id = os.path.splitext(file_name)[0]

            timeline, elapsed_sec = [], []
            volts, currs = [], []
            t1_list, t2_list, t3_list = [], [], []
            t4_list, t5_list, t6_list = [], [], []

            batch_start_mode = "VLM"
            batch_heat_str = "0 s"
            batch_cool_str = "0 s"
            batch_sample_sec = 0.0

            try:
                with open(file_path, mode='r', encoding='utf-8-sig') as f:
                    reader = csv.DictReader(f)
                    headers = reader.fieldnames

                    if not headers or len(headers) < 14:
                        continue

                    col_elapsed = headers[1]
                    col_t1, col_t2, col_t3, col_t4, col_t5, col_t6 = headers[6:12]
                    col_volt = headers[12]
                    col_curr = headers[13]

                    for i, row in enumerate(reader):
                        if i == 0:
                            batch_start_mode = row.get("Start Mode", "VLM")
                            batch_heat_str = row.get("Heat", "0 s")
                            batch_cool_str = row.get("Cool", "0 s")
                            batch_sample_sec = safe_float(row.get("Sample(s)"), 0.0)

                        timeline.append(row.get("Time", ""))
                        raw_elap = row.get(col_elapsed, "0")
                        elapsed_sec.append(parse_elapsed_sec(raw_elap))

                        volts.append(safe_float(row.get(col_volt)))
                        currs.append(safe_float(row.get(col_curr)))

                        t1_list.append(safe_float(row.get(col_t1)))
                        t2_list.append(safe_float(row.get(col_t2)))
                        t3_list.append(safe_float(row.get(col_t3)))
                        t4_list.append(safe_float(row.get(col_t4)))
                        t5_list.append(safe_float(row.get(col_t5)))
                        t6_list.append(safe_float(row.get(col_t6)))

            except Exception as e:
                print(f"[PlanService] Failed to parse CSV file {file_path}: {e}")
                continue

            runs_data.append({
                "run_id": run_id,
                "start_mode": batch_start_mode,
                "heat_duration_sec": batch_heat_str,
                "cool_duration_sec": batch_cool_str,
                "sample_interval_sec": batch_sample_sec,
                "timeline": timeline,
                "elapsed_sec": elapsed_sec,
                "voltages": volts,
                "currents": currs,
                "t1": t1_list, "t2": t2_list, "t3": t3_list,
                "t4": t4_list, "t5": t5_list, "t6": t6_list,
            })

        return runs_data if runs_data else None

    @classmethod
    def pack_project_zip(cls, db: Session, plan_id: str, elapsed_mode: str = "independent", rounds: int = None, whole_plan: bool = False) -> Optional[tuple]:

        plan = find_best_matching_plan(db, plan_id)
        if not plan:
            return None

        print(f"[Export Debug] received: plan={plan.plan_id} rounds={rounds} whole_plan={whole_plan}")

        print(f"[Export Debug] effective: rounds={rounds} whole_plan={whole_plan}")

        try:
            params = json.loads(plan.parameters) if plan.parameters else {}
        except Exception:
            params = {}
        columns = params.get("columns", [])

        project_path = os.path.normpath(os.path.join(cls.get_collected_data_dir(), plan.name))
        if not os.path.exists(project_path):
            return None

        zip_base_name = os.path.normpath(os.path.join(cls.get_collected_data_dir(), f"tmp_{plan.plan_id}"))
        actual_zip_path = f"{zip_base_name}.zip"

        csv_files = glob.glob(os.path.join(project_path, "**", "*.csv"), recursive=True)
        csv_files.sort()

        selected = None
        if not whole_plan and rounds and rounds > 0:
            batch_folders = sorted([
                d for d in os.listdir(project_path)
                if os.path.isdir(os.path.join(project_path, d))
            ])
            selected = set(batch_folders[-rounds:])
            csv_files = [
                f for f in csv_files
                if os.path.relpath(f, project_path).split(os.sep)[0] in selected
            ]

        project_start_sec = None
        if elapsed_mode == "continuous" and csv_files:
            try:
                with open(csv_files[0], mode='r', encoding='utf-8-sig') as f:
                    reader = csv.reader(f)
                    rows = list(reader)
                    if len(rows) > 1:
                        header = rows[0]
                        time_idx = 0
                        for idx, col in enumerate(header):
                            if col.strip().lower() == 'time':
                                time_idx = idx
                                break
                        project_start_sec = parse_clock_sec(rows[1][time_idx])
            except Exception as e:
                print(f"Failed to parse project start time: {e}")

        with zipfile.ZipFile(actual_zip_path, 'w', zipfile.ZIP_DEFLATED) as zip_file:
            for file_path in csv_files:
                arcname = os.path.relpath(file_path, project_path)

                try:
                    with open(file_path, mode='r', encoding='utf-8-sig') as f:
                        reader = csv.reader(f)
                        rows = list(reader)

                    if not rows or len(rows) <= 1:
                        zip_file.write(file_path, arcname)
                        continue

                    header = rows[0]
                    time_idx = 0
                    elapsed_idx = 1

                    for idx, col in enumerate(header):
                        col_clean = col.strip().lower()
                        if col_clean == 'time':
                            time_idx = idx
                        elif col_clean == 'elapsed':
                            elapsed_idx = idx

                    batch_start_sec = parse_clock_sec(rows[1][time_idx])

                    interval = 0
                    if len(rows) > 2:
                        interval = parse_elapsed_sec(rows[2][elapsed_idx]) - parse_elapsed_sec(rows[1][elapsed_idx])

                    new_rows = [header]
                    for row in rows[1:]:
                        if time_idx < len(row) and elapsed_idx < len(row):
                            current_clock_sec = parse_clock_sec(row[time_idx])

                            if elapsed_mode == "independent":
                                adjusted_sec = current_clock_sec - batch_start_sec
                            else:
                                base_sec = project_start_sec if project_start_sec is not None else batch_start_sec
                                adjusted_sec = current_clock_sec - base_sec

                            if adjusted_sec < 0:
                                adjusted_sec += 86400.0

                            row[elapsed_idx] = format_elapsed_str(adjusted_sec, interval)

                        new_rows.append(row)

                    if columns:
                        new_rows = filter_csv_columns(new_rows, columns)

                    output = io.StringIO()
                    writer = csv.writer(output)
                    writer.writerows(new_rows)
                    zip_file.writestr(arcname, output.getvalue().encode('utf-8-sig'))

                except Exception as e:
                    print(f"Error packaging/converting CSV {file_path}: {e}")
                    zip_file.write(file_path, arcname)

            for root, _, files in os.walk(project_path):
                for file in files:
                    if not file.endswith('.csv'):
                        file_path = os.path.join(root, file)
                        arcname = os.path.relpath(file_path, project_path)

                        if selected is not None and arcname.split(os.sep)[0] not in selected:
                            continue
                        zip_file.write(file_path, arcname)

        return actual_zip_path, plan.name