"""FastAPI app bootstrap: CORS, routers, static mounts."""

import os
import asyncio
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from contextlib import asynccontextmanager

from core.laser_controller import laser_ctrl
from core.jasper_controller import jasper_ctrl

from api.routes_power import router as power_router
from api.routes_temp_control import router as temp_control_router
from api.routes_video import router as video_router
from api.routes_plans import router as plan_router
from api.routes_experiment import router as experiment_router
from api.routes_experiment_runs import router as experiment_runs_router
from api.routes_protocols import router as protocols_router
from api.routes_skills import router as skills_router
from api.routes_devices import router as devices_router
from api.routes_campaigns import router as campaigns_router
from api.routes_instruments import router as instruments_router
from api.routes_control import router as control_router
from api.routes_observation import router as observation_router
from api.routes_vlm import router as vlm_router
from api.routes_email import router as email_router
from api.routes_ui import router as ui_router
from api.routes_agent_events import router as agent_events_router
from api.routes_leases import router as leases_router
from api.routes_notes import router as notes_router
from api.routes_activity import router as activity_router
from api.routes_laser import router as laser_router
from api.routes_laser import lasers_router

from database import init_db
from automation import controller as temperature_controller
from automation.runs.service import recover_interrupted
from automation import campaigns as campaign_service
from automation.campaign_runner import start_scheduler as start_campaign_scheduler
from core.power_supply import init_power_supply
from core.video import get_video_manager

@asynccontextmanager
async def lifespan(app: FastAPI):
    import api.routes_ui as ui_module
    ui_module.main_loop = asyncio.get_running_loop()

    init_db()
    from services import agent_events
    agent_events.expire_orphaned_requests()
    agent_events.expire_stale()
    temperature_controller.prune_invalid_profiles()
    recover_interrupted()
    campaign_service.recover_interrupted()
    start_campaign_scheduler()

    global power_supply, video_manager
    power_supply = init_power_supply()
    video_manager = get_video_manager()

    success, msg = laser_ctrl.connect()
    laser_ctrl.start_monitor()
    if success:
        print(f"[System Startup] Laser controller ({laser_ctrl.port}) serial initialization successful: {msg}")
    else:
        print(f"[System Startup] Laser controller ({laser_ctrl.port}) serial connection failed: {msg}")

    jasper_ok, jasper_msg = jasper_ctrl.connect()
    jasper_ctrl.start_monitor()
    if jasper_ok:
        print(f"[System Startup] Jasper X0 initialization successful: {jasper_msg}")
    else:
        print(f"[System Startup] Jasper X0 initialization failed: {jasper_msg}")

    from services import leases
    for record in leases.recover_after_restart():
        print(f"[System Startup] Lease left by the previous process ended: {record['resource']} ({record['owner']})")
    leases.start_watchdog()
    from services import thermal_guard
    thermal_guard.start()
    from services import device_watch
    device_watch.start()
    from services import workspace_files
    workspace_files.start()

    print("[System Startup] Database table creation and physical hardware environment initialization complete.")
    yield

    leases.stop_watchdog()
    thermal_guard.stop()
    device_watch.stop()
    workspace_files.stop()

    if laser_ctrl.ser and laser_ctrl.ser.is_open:
        laser_ctrl.turn_off()
        laser_ctrl.ser.close()
        print("[System Shutdown] Laser serial port closed safely.")
    try:
        jasper_ctrl.close_shutter()
    except Exception as e:
        print(f"[System Shutdown] Jasper shutter close failed: {e}")
    jasper_ctrl.close()
    print("[System Shutdown] Jasper X0 serial port closed safely.")
    print("[System Shutdown] Service stopped safely.")

app = FastAPI(
    title="Thermal Lab Agent API",
    description="Core backend API for Thermal Lab Agent. Standardized control and streaming interface for frontend and AI agents.",
    version="1.0.0",
    lifespan=lifespan
)

import config as lab_config

_cors_origins = lab_config.cors_origins()

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

from core.auth import get_auth_token, auth_middleware

app.middleware("http")(auth_middleware)

@app.get("/api/ui/auth-token")
def read_auth_token():
    return {"token": get_auth_token()}


@app.get("/api/config/endpoints")
def read_endpoints():
    """Service URLs from the single endpoint source (shared/endpoints.json + overrides)."""
    return lab_config.endpoints()


DATA_ROOT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "collected_data")
os.makedirs(DATA_ROOT_DIR, exist_ok=True)
app.mount("/static", StaticFiles(directory=DATA_ROOT_DIR), name="static")

app.include_router(power_router)
app.include_router(temp_control_router)
app.include_router(experiment_router)
app.include_router(experiment_runs_router)
app.include_router(protocols_router)
app.include_router(skills_router)
app.include_router(devices_router)
app.include_router(campaigns_router)
app.include_router(instruments_router)
app.include_router(control_router)
app.include_router(observation_router)
app.include_router(vlm_router)
app.include_router(email_router)
app.include_router(video_router)
app.include_router(plan_router)

app.include_router(ui_router, prefix="/api/ui")
app.include_router(agent_events_router)
app.include_router(leases_router)
app.include_router(notes_router)
app.include_router(activity_router)
app.include_router(laser_router)
app.include_router(lasers_router)

FRONTEND_DIST = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lab_frontend", "dist")
if os.path.isdir(FRONTEND_DIST):
    app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")

if __name__ == "__main__":
    import uvicorn

    bind_host, bind_port = lab_config.backend_bind()
    uvicorn.run(
        "main:app",
        host=bind_host,
        port=bind_port,
        reload=os.environ.get("LAB_OS_DEV_RELOAD") == "1"
    )
