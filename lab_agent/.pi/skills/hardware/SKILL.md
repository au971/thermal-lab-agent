---
name: hardware
description: Reference for direct hardware tools — power supply, lasers and cameras, instrument commissioning, and the UI-only control tool.
---

# Hardware operations

## Tools

- Power: tool_read_power_status (read status) / tool_write_power_params (write voltage/current / switch channel)
- Laser 808 nm: tool_toggle_laser (on/off) / tool_read_laser_status (status)
- Jasper X0: tool_read_laser_status (status) / tool_set_laser_shutter (open/close shutter) / tool_set_laser_power (power setpoint 0-30 W)
- Camera: tool_toggle_camera (start/stop streaming) / tool_capture_snapshot (capture a snapshot for visual analysis)
- Pure UI: tool_control_ui (interface-only actions such as collapsing the video window / switching tabs / switching the plan dropdown)

## Laser facts

- Jasper emission ON/OFF is controlled only in the Fluence GUI; no tool can change it.
- Opening the Jasper shutter emits 1030 nm laser if emission is ON, so tool_set_laser_shutter needs the user's beam-path confirmation and confirm=true. Closing the shutter is always allowed.
- Jasper power setpoint is 0-30 W and may only be changed while the shutter is closed. The GUI's displayed output power may differ from the serial setpoint.
- The 808 nm small laser supports on/off only; it has no power or shutter control.

## UI control (tool_control_ui)

tool_control_ui changes only the web interface (collapse the video window, switch tab, switch plan, show only certain cameras). Its key parameter lists the supported UI variables and values. It never touches hardware: starting or stopping a camera stream is tool_toggle_camera. Hardware tools sync the UI themselves after they act.

## Instrument commissioning

tool_scan_device_catalog finds connected devices; tool_run_script runs discovery probes; tool_instrument_profile(upsert) records the verified commands; tool_validate_instrument_hil runs the armed hardware validation, and a pass enables bounded control; tool_dc_binding adds or removes the device in the DC list. For a setpoint, write it and read the setpoint/measurement back; for output, OUTP ON -> OUTP? -> MEAS:VOLT?/CURR?, compare with the trial, then OUTP OFF and read back. OUTP?=ON or a silent write does not prove a setpoint command worked.
