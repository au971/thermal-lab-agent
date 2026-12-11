"""Pydantic request/response schemas."""

from pydantic import BaseModel
from typing import List, Optional, Dict, Any

class PlanCreateSchema(BaseModel):
    name: str
    created_by: Optional[str] = "Admin"
    tags: Optional[List[str]] = []

class UpdateTagsSchema(BaseModel):
    tags: List[str]

class PowerCommand(BaseModel):

    channel: str
    voltage: float
    current: float
    is_on: bool

class PowerDeviceSelect(BaseModel):
    device_id: str

class ProfilePromoteSchema(BaseModel):
    run_id: str
    action: str
    target_profile: Optional[str] = None
    new_name: Optional[str] = None
    reason: Optional[str] = None

class AgentDecisionSchema(BaseModel):
    decision: str
    reason: str
    run_id: Optional[str] = None

class ExperimentSpecStart(BaseModel):
    name: Optional[str] = None
    cam_id: str
    steps: List[Dict[str, Any]]
    safety: Optional[Dict[str, Any]] = None
    sample_sec: Optional[float] = 10.0
    plan_id: Optional[str] = None
    channel: Optional[str] = "CH1"
    profile_name: Optional[str] = None
    environment_note: Optional[str] = None
    session_id: Optional[str] = None


class LaserPowerRequest(BaseModel):
    power_w: float

class VLMProviderSettings(BaseModel):
    id: str
    base_url: str
    api: str = "openai"
    api_key: Optional[str] = None

class VLMSettings(BaseModel):
    providers: Optional[List[VLMProviderSettings]] = None
    provider: Optional[str] = None
    model_id: Optional[str] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    clear_api_key: Optional[bool] = False
    api: Optional[str] = None
    sample_interval: Optional[float] = None

class ChartLabelsSyncSchema(BaseModel):

    data1: Optional[str] = "Data 1"
    data2: Optional[str] = "Data 2"
    data3: Optional[str] = "Data 3"
    data4: Optional[str] = "Data 4"
    data5: Optional[str] = "Data 5"
    data6: Optional[str] = "Data 6"
    voltage: Optional[str] = "Voltage"
    current: Optional[str] = "Current"

class ExperimentSettings(BaseModel):
    heat_duration_sec: int = 0
    cool_duration_sec: int = 0
    sample_interval_sec: float = 60.0
    start_mode: str = "Start with Both"
    data_labels: Optional[List[str]] = ["Temp 1", "Temp 2", "Temp 3", "Temp 4", "Temp 5", "Temp 6"]
