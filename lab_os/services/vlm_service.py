"""VLM OCR pipeline: grab 6 camera frames, run concurrent OCR, persist rows in order."""
import base64
import hashlib
import requests
import re
import datetime
import statistics
import time
import threading
import cv2
import os
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

from core.video import get_display_frame
from database import SessionLocal
from models import PlanDB
from services.data_service import DataService
from config import get
from services.experiment_service import get_run_state
from services.thermal_guard import publish_reading

_pending_workers = []  # in-flight write threads, joined on stop

# OCR finishes out of order; sequence numbers keep CSV rows in sample order.
_write_lock = threading.Lock()
_write_seq = 0
_write_next = 0
_write_buffer = {}

# The VLM monitor and the automation controller are independent consumers of
# this OCR service. There is intentionally no shared "latest temperature"
# cache: a slow monitor must never become the controller's control input.

vlm_node_config = get_run_state().vlm_node_config
vlm_node_config.update({
    "provider": get("vlm_provider", "1"),
    "model_id": get("vlm_model_id", ""),
    "base_url": get("vlm_base_url", ""),
    "api_key": get("vlm_api_key", ""),
    "api": get("vlm_api", "openai"),
    "sample_interval": 60.0,
    "vlm_prompt": (
        "You are a high-precision laboratory instrument OCR system. "
        "Extract the main temperature value from the image.\n\n"
        "Identify the device type and follow these strict rules:\n\n"
        "[Type-A: Thermal Imager Screen (Colorful Heatmap)]\n"
        "- Extract ONLY the main temperature value at the crosshair. The screen may be side-placed/rotated - locate the readout regardless of orientation.\n"
        "- Ignore 'Max' and 'Min' values on the left.\n\n"
        "[Type-B: LCD Contact Thermometer, side-placed (Black/White Segment LCD)]\n"
        "- Extract the main 7-segment numbers in the center.\n"
        "- Ignore unit symbols (°C, °F) and reflections on the right.\n\n"
        "[Type-C: LCD Contact Thermometer, upside-down (digits near the bottom edge)]\n"
        "- The digits sit close to the BOTTOM edge and may be dim or partially shadowed.\n"
        "- Read through the shadow and extract ONLY the temperature number.\n"
        "- Ignore unit symbols (°C, °F).\n\n"
        "[Type-D: FLIR Thermal Imager Screen with RED CROSSHAIR (Colorful Heatmap)]\n"
        "- Use this type ONLY when a RED CROSSHAIR is visible on the thermal image. The RED CROSSHAIR marks the MAXIMUM temperature.\n"
        "- Read the white number displayed immediately next to the red crosshair (e.g. 38.2).\n"
        "- The screen may be side-placed/rotated - locate the red crosshair and its number regardless of orientation.\n"
        "- Ignore the FLIR logo, the filter-ring text (e.g. 'HD MRC SLIM ND8 Filter 52mm'), and all other numbers, labels or color-scale values.\n\n"
        "CRITICAL CRITERIA:\n"
        "1. Output ONLY the raw floating-point number with exactly 1 decimal place (e.g., 39.5).\n"
        "2. Absolutely NO prefix words (DO NOT write 'Type-A', 'Type-B', 'Type-C', 'Case', 'Result:', 'Temperature:').\n"
        "3. Absolutely NO unit symbols, spaces, or line breaks.\n"
        "4. The symbol before the number may be a tilde (~), not a minus sign; ignore it.\n"
        "5. The measured temperature is always between 0 and 130 °C; ignore color-scale/range numbers.\n"
        "6. If NO temperature number is visible anywhere in the image (e.g. the instrument screen "
        "shows only the thermal image with no readout), output exactly: NONE"
    )
})

def update_vlm_node_settings(provider: str = "ollama", model_id: str = "qwen3-vl:8b-instruct", base_url: str = "http://localhost:11434/v1", api_key: str = "ollama"):

    global vlm_node_config
    vlm_node_config["provider"] = provider
    vlm_node_config["model_id"] = model_id
    vlm_node_config["base_url"] = base_url
    vlm_node_config["api_key"] = api_key
    print(f"[VLM Config] Model -> {provider}/{model_id} @ {base_url}")

_thread_local = threading.local()  # reuse the TCP connection; Session is not thread-safe

# Last transport-level OCR failure, used by callers to report an actionable
# error instead of "no readable temperature" when e.g. the key is rejected.
_last_error = {"message": None}


def get_last_vlm_error():
    return _last_error.get("message")


def _set_last_vlm_error(message):
    _last_error["message"] = message

def _get_session():
    if not hasattr(_thread_local, 'session'):
        _thread_local.session = requests.Session()
    return _thread_local.session

OCR_MAX_WIDTH = 960

def _resize_for_ocr(frame):

    if frame is None:
        return frame
    h, w = frame.shape[:2]
    if w <= OCR_MAX_WIDTH:
        return frame
    scale = OCR_MAX_WIDTH / float(w)
    return cv2.resize(frame, (OCR_MAX_WIDTH, int(h * scale)))

def _rotate_frame_90(frame, degrees):

    if frame is None or not degrees:
        return frame
    degrees = int(degrees) % 360
    if degrees == 90:
        return cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
    if degrees == 180:
        return cv2.rotate(frame, cv2.ROTATE_180)
    if degrees == 270:
        return cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return frame

def _do_vlm_request(base64_image: str, prompt_text: str, config: dict) -> float:
    try:
        config = config.copy()
        # The endpoint and model are machine-specific: they come only from
        # vlm_base_url / vlm_model_id (config.local.json), never from a literal here.
        model_id = (config.get("model_id") or "").strip()
        base_url = (config.get("base_url") or "").rstrip("/")
        if not base_url:
            _set_last_vlm_error("VLM base URL is not configured (vlm_base_url in config.local.json)")
            return None
        if not model_id:
            _set_last_vlm_error("VLM model is not configured (vlm_model_id in config.local.json)")
            return None
        api_key = str(config.get("api_key", "") or "").encode('ascii', 'ignore').decode('ascii')

        api_type = (config.get("api") or "openai").lower()

        if api_type != "anthropic":

            url = f"{base_url}/chat/completions"
            headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
            payload = {
                "model": model_id,
                "messages": [
                    {"role": "system", "content": "You are a raw OCR filter. Output ONLY the extracted number (floating-point). Never write any words, prefixes, labels, or units."},
                    {"role": "user", "content": [
                        {"type": "text", "text": prompt_text},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{base64_image}"}}
                    ]}
                ],
                "temperature": 0.0,
                "max_tokens": 256,
                # Qwen3-style reasoning models: disable thinking so the whole
                # token budget goes to the OCR answer.
                "chat_template_kwargs": {"enable_thinking": False}
            }
            res = _get_session().post(url, json=payload, headers=headers, timeout=25)
            if res.status_code == 400 and "chat_template_kwargs" in payload:
                # Some OpenAI-compatible providers reject this extension.
                payload.pop("chat_template_kwargs", None)
                res = _get_session().post(url, json=payload, headers=headers, timeout=25)
            if res.status_code == 200:
                message = res.json()['choices'][0]['message']
                content = (message.get('content') or '').strip()
                if not content:
                    # Reasoning-only response: retry once with thinking enabled
                    # and a larger token budget.
                    payload["chat_template_kwargs"] = {"enable_thinking": True}
                    payload["max_tokens"] = 1024
                    res = _get_session().post(url, json=payload, headers=headers, timeout=25)
                    if res.status_code == 200:
                        message = res.json()['choices'][0]['message']
                        content = (message.get('content') or '').strip()
                if not content:
                    print(f"[DEBUG VLM] Empty content (model={model_id})")
                    _set_last_vlm_error(f"empty response (model={model_id} at {base_url})")
                    return None
            else:
                print(f"[DEBUG VLM] HTTP {res.status_code} (url={url}, model={model_id})")
                _set_last_vlm_error(
                    f"HTTP {res.status_code} from {base_url} (model={model_id})"
                )
                return None
        else:

            base = base_url.rstrip("/")
            url = f"{base}/messages" if base.endswith("/v1") else f"{base}/v1/messages"
            headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01", "Content-Type": "application/json"}
            payload = {
                "model": model_id,
                "max_tokens": 256,
                "temperature": 0.0,
                "messages": [{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt_text},
                        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64_image}}
                    ]
                }]
            }
            res = _get_session().post(url, json=payload, headers=headers, timeout=25)
            if res.status_code == 200:
                content = "".join(block.get("text", "") for block in res.json().get("content", []))
            else:
                print(f"[DEBUG VLM] HTTP {res.status_code} (url={url}, model={model_id})")
                _set_last_vlm_error(
                    f"HTTP {res.status_code} from {base}/v1/messages (model={model_id})"
                )
                return None

        content = content.encode('ascii', 'ignore').decode('ascii')
        if content.strip().upper() == "NONE":
            _set_last_vlm_error("no temperature readout visible in the image")
            return None
        match = re.search(r"[-+]?\d*\.\d+|\d+", content)
        if match:
            _set_last_vlm_error(None)
            return float(match.group())
        else:
            print(f"[DEBUG VLM] Regex no match, content: {content}")
            _set_last_vlm_error(f"no number in response: {content[:80]!r}")
    except Exception as e:
        print(f"[VLM Error] Exception during inference: {e}")
        _set_last_vlm_error(f"{type(e).__name__}: {e}")

    return None

def _single_image_vlm_request(cam_id: str, base64_image: str, prompt_text: str, config: dict) -> tuple:

    if not base64_image:
        return cam_id, None
    return cam_id, _do_vlm_request(base64_image, prompt_text, config)


# Freeze detection is per camera. The controller and the API share this read
# path; a repeated frame is rejected after it has been seen twice in a row.
_freeze_lock = threading.Lock()
_frame_signatures = {}


def _downscale_for_ocr(frame, width):
    try:
        h, w = frame.shape[:2]
        if w > width:
            scale = float(width) / w
            return cv2.resize(frame, (width, int(h * scale)), interpolation=cv2.INTER_AREA)
    except Exception as exc:
        print(f"[VLM Read] downscale failed: {exc}")
    return frame


def read_camera_temperature(video_manager, cam_id: str, width: int = 960,
                            samples: int = 1, track_freeze: bool = True) -> dict:
    """Read one camera through the Lab OS OCR pipeline.

    This is the single OCR read path exposed by /api/vlm/read. It uses the
    VideoMatrixManager's current frame (never opens a second capture) and the
    Lab OS VLM provider/model/key. It is intentionally stateless except for the
    per-camera freeze signature: callers get a fresh reading, not a monitor
    cache.
    """
    if cam_id not in {f"cam{i}" for i in range(1, 7)}:
        raise ValueError("cam_id must be one of cam1..cam6")
    width = max(320, min(1920, int(width or 960)))
    samples = max(1, min(5, int(samples or 1)))
    rotation = (get("cam_rotation", {}) or {}).get(cam_id, 0)
    prompt = vlm_node_config.get("vlm_prompt", "")
    started = time.time()
    vals = []
    raw = []
    frames_ok = 0

    for _ in range(samples):
        try:
            frames = video_manager.get_all_current_frames()
            frame = frames.get(cam_id)
            if frame is None:
                print(f"[VLM Read] frame missing for {cam_id}")
                time.sleep(0.2)
                continue

            if track_freeze:
                sig = hashlib.md5(frame.tobytes()).hexdigest()
                with _freeze_lock:
                    prev = _frame_signatures.get(cam_id)
                    stale = prev[1] + 1 if prev and prev[0] == sig else 0
                    _frame_signatures[cam_id] = (sig, stale)
                if stale >= 2:
                    print(f"[VLM Read] frame content frozen for {cam_id} ({stale})")
                    time.sleep(0.2)
                    continue

            try:
                ts = video_manager.get_frame_ts(cam_id)
            except AttributeError:
                ts = None
            if ts is not None and time.time() - ts > 3.0:
                print(f"[VLM Read] stale frame for {cam_id} ({time.time() - ts:.1f}s old)")
                time.sleep(0.2)
                continue

            frames_ok += 1
            if rotation:
                frame = _rotate_frame_90(frame, rotation)
            frame = _downscale_for_ocr(frame, width)
            frame = _resize_for_ocr(frame)
            if float(frame.mean()) < 5.0:
                print(f"[VLM Read] frame is black for {cam_id} (mean={frame.mean():.1f})")
                time.sleep(0.2)
                continue
            ok, encoded = cv2.imencode(".jpg", frame)
            if not ok:
                continue
            b64 = base64.b64encode(encoded.tobytes()).decode("utf-8")
            value = _do_vlm_request(b64, prompt, vlm_node_config)
            raw.append(value)
            if value is not None and 0.5 <= float(value) <= 130.0:
                vals.append(float(value))
            elif value is not None:
                print(f"[VLM Read] rejected out-of-range temp: {value}")
        except Exception as exc:
            print(f"[VLM Read] {cam_id} read failed: {exc}")
        time.sleep(0.15)

    if not vals:
        error = get_last_vlm_error()
        if not error:
            error = "no readable temperature" if frames_ok else f"camera {cam_id} frame unavailable"
        print(f"[VLM Read] no valid temp for {cam_id}: frames_ok={frames_ok}/{samples} "
              f"raw={raw} error={error}")
        return {
            "status": "success",
            "valid": False,
            "temp_c": None,
            "raw": raw,
            "frames_ok": frames_ok,
            "samples_requested": samples,
            "cam_id": cam_id,
            "error": error,
            "elapsed_ms": round((time.time() - started) * 1000, 1),
        }

    publish_reading(cam_id, float(statistics.median(vals)), source="vlm_read")
    return {
        "status": "success",
        "valid": True,
        "temp_c": float(statistics.median(vals)),
        "raw": raw,
        "frames_ok": frames_ok,
        "samples_requested": samples,
        "cam_id": cam_id,
        "error": None,
        "elapsed_ms": round((time.time() - started) * 1000, 1),
    }


def _async_matrix_vlm_worker(base64_map, plan_id, plan_name, run_timestamp, current_time, elapsed_sec, current_volt, current_curr, row_id, seq, heat_sec=None, cool_sec=None, readouts=None, sample_stamp=None):
    global vlm_node_config

    prompt_text = vlm_node_config.get("vlm_prompt")

    # A failed OCR stays None (NULL), not 0.0, so a real zero reading is distinguishable.
    temp_results = {f"t{i}": None for i in range(1, 7)}

    active_cams = {
        cam_id: img_b64
        for cam_id, img_b64 in base64_map.items()
        if img_b64 is not None and len(img_b64) > 0
    }

    print(f"\n[DEBUG VLM] Detected active cameras {list(active_cams.keys())} | Starting on-demand concurrent inference | Timeline: {elapsed_sec} seconds")

    start_time = time.time()

    if active_cams:
        with ThreadPoolExecutor(max_workers=len(active_cams)) as executor:
            future_to_cam = {
                executor.submit(_single_image_vlm_request, cam_id, base64_img, prompt_text, vlm_node_config): cam_id
                for cam_id, base64_img in active_cams.items()
            }

            for future in as_completed(future_to_cam):
                cam_id, temp_val = future.result()
                t_key = cam_id.replace("cam", "t")
                temp_results[t_key] = temp_val
                if readouts is not None:
                    readouts.record(cam_id, sample_stamp, temp_val)
                publish_reading(cam_id, temp_val, source="monitor")
                if temp_val is None:
                    print(f"  [{cam_id.upper()}] Extraction failed (no valid reading)")
                else:
                    print(f"  [{cam_id.upper()}] Extracted {temp_val} °C")
    else:
        print("  No active camera images, skipping VLM inference.")

    print(f"[DEBUG VLM] 6-channel data synchronized aggregation complete (Actual inference time: {time.time() - start_time:.2f}s): {temp_results}")

    def _do_write():
        db = SessionLocal()
        try:
            file_path = DataService.log_telemetry_data(
                db=db,
                plan_id=plan_id,
                plan_name=plan_name,
                run_timestamp=run_timestamp,
                current_time=current_time,
                elapsed_sec=elapsed_sec,
                current_volt=current_volt,
                current_curr=current_curr,
                t1=temp_results["t1"],
                t2=temp_results["t2"],
                t3=temp_results["t3"],
                t4=temp_results["t4"],
                t5=temp_results["t5"],
                t6=temp_results["t6"],
                start_mode=vlm_node_config.get("start_mode", "Start with Both"),
                heat_sec=heat_sec if heat_sec is not None else vlm_node_config.get("heat_duration", 0),
                cool_sec=cool_sec if cool_sec is not None else vlm_node_config.get("cool_duration", 0),
                sample_sec=vlm_node_config.get("sample_interval", 0.0),
                data_labels=vlm_node_config.get("data_labels", ["Temp 1", "Temp 2", "Temp 3", "Temp 4", "Temp 5", "Temp 6"])
            )
            print(f"[DEBUG VLM] Telemetry data saved successfully: {file_path}")
        except Exception as service_err:
            print(f"[DEBUG VLM] Write failed: {str(service_err)}")
        finally:
            db.close()

    _ordered_write(seq, _do_write)

def analyze_current_frame_temperature(video_manager, plan_id: str, cam_id: str, run_timestamp: str, elapsed_sec: float, heat_sec: float = None, cool_sec: float = None, current_volt: float = 0.0, current_curr: float = 0.0, sample_time=None):
    try:
        t_sync_start = time.time()
        all_frames = video_manager.get_all_current_frames()
        readouts = get_run_state().monitor_readings
        if readouts is not None and readouts.batch_id != run_timestamp:
            readouts = None
        sample_stamp = None
        if readouts is not None:
            sample_stamp = readouts.begin_sample(
                (cam for cam, frame in all_frames.items() if frame is not None),
                float(vlm_node_config.get("sample_interval") or 2),
            )

        if not any(f is not None for f in all_frames.values()):
            print(f"[VLM] All camera frames empty (cameras not ready yet), skipping this sample")
            return
        t_grab_done = time.time()

        now = sample_time if sample_time is not None else datetime.datetime.now()
        current_time = now.strftime("%H:%M:%S")
        timestamp_str = now.strftime("%Y%m%d_%H%M%S")

        db = SessionLocal()
        real_plan_id = plan_id
        plan_name = plan_id
        try:
            plan = db.query(PlanDB).filter(PlanDB.plan_id == plan_id).first()
            if not plan:
                plan = db.query(PlanDB).filter(PlanDB.name == plan_id).first()

            if plan:
                real_plan_id = plan.plan_id
                plan_name = plan.name
        finally:
            db.close()

        base_dir = os.path.dirname(os.path.abspath(__file__))
        plan_dir = os.path.normpath(os.path.join(base_dir, "..", "collected_data", plan_name, run_timestamp))
        os.makedirs(plan_dir, exist_ok=True)

        base64_map = {}
        target_cams = ["cam1", "cam2", "cam3", "cam4", "cam5", "cam6"]
        cam_rotation = get("cam_rotation", {}) or {}

        for cid in target_cams:
            frame = all_frames.get(cid, None)
            if frame is not None:
                cv2.imwrite(os.path.join(plan_dir, f"snapshot_{cid}_{timestamp_str}.jpg"), frame)
                rot = cam_rotation.get(cid, 0) if isinstance(cam_rotation, dict) else 0
                vlm_frame = _rotate_frame_90(frame, rot)
                ocr_frame = _resize_for_ocr(vlm_frame)
                _, encoded_img = cv2.imencode('.jpg', ocr_frame)
                base64_map[cid] = base64.b64encode(encoded_img.tobytes()).decode('utf-8')
            else:
                base64_map[cid] = None

        row_id = str(uuid.uuid4())

        global _write_seq
        with _write_lock:
            seq = _write_seq
            _write_seq += 1

        t_sync_end = time.time()
        print(f"[VLM Timing] seq={seq} elapsed={elapsed_sec}s | grab={t_grab_done - t_sync_start:.3f}s sync_total={t_sync_end - t_sync_start:.3f}s")

        worker = threading.Thread(
            target=_async_matrix_vlm_worker,
            args=(base64_map, real_plan_id, plan_name, run_timestamp, current_time, elapsed_sec, current_volt, current_curr, row_id, seq, heat_sec, cool_sec, readouts, sample_stamp),
            daemon=True
        )
        _pending_workers.append(worker)
        worker.start()

    except Exception as e:
        print(f"[VLM Agent] Matrix image collection phase failure: {str(e)}")

def wait_for_pending_workers(timeout=None):

    global _pending_workers
    for worker in list(_pending_workers):
        worker.join(timeout)
    _pending_workers = []

def _ordered_write(seq, write_fn):

    global _write_next
    with _write_lock:
        if seq == _write_next:
            write_fn()
            _write_next += 1
            while _write_next in _write_buffer:
                _write_buffer.pop(_write_next)()
                _write_next += 1
        else:
            _write_buffer[seq] = write_fn
