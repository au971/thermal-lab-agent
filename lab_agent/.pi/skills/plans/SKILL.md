---
name: plans
description: Experiment plan management — query, create, rename, delete plans, read historical data and the plan's remembered experiment defaults. Use when the user mentions "plan" or asks to create/find/delete/rename a plan.
---

# Experiment plan management

## Core concepts

- A "plan" is an experiment project with a name and an ID (plan_id). The plan_id / plan_identifier parameters in tools accept "name or ID"; the backend auto fuzzy-matches.
- When the user says "in plan X …" "using plan X …", X is an existing plan: pass X directly as plan_id to the experiment tool; never create a plan.
- Only use tool_plan with action=create when the user explicitly says "create / new plan".
- When unsure whether a plan exists, use tool_plan action=list or action=resolve (lookup only), not create.

## Tools

- Plan: `tool_plan` is the single entry point. action=list / resolve / defaults / data / create / rename / delete.
- Raw plan data lives under `collected_data/`; read the batch CSVs with the file tools, and zip files with a Python script under `agent_workspace/` when the user wants an archive.
