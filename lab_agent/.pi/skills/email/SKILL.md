---
name: email
description: Reference for tool_send_email — recipients, scope of the data to send, packaging attachments and where credentials live.
---

# Send email

When the user asks to "send the data to my email / send an email / send the CSV/chart to me", use tool_send_email.

## Usage

- to: recipient email (omit if the user does not specify, falling back to the default email in the config)
- subject: subject (write in English)
- body: body summary (plain text, no markdown links). Write the subject and body in English, regardless of the chat language.
- attachments: array of attachment file paths (optional)

## Step 1 — decide the SCOPE (what to send) from the user's words

- "send the whole plan / all data" -> every batch folder under `collected_data/<plan>/`.
- A specific batch (e.g. "send batch 20260815_221950") -> that one batch folder.
- "the just-completed data" / "recent data" / no scope given -> DEFAULT -> the latest completed batch folder(s) for the plan (identify them with `tool_runs` or `tool_plan` action=data).

## Step 2 — package the file locally (never send a 127.0.0.1/localhost link)

- Write a short Python script under `agent_workspace/scripts/` and run it with `tool_run_script` to zip the selected folder(s) into `agent_workspace/exports/<name>.zip`.
- Pass that `local_path` to `tool_send_email` attachments; attachments must live under `agent_workspace/exports/` or `collected_data/`.

## Notes

- By default, every recipient selected in Lab OS Email Settings receives the email. If none is selected, the saved fallback `email.defaultTo` is used.
- Sending credentials are stored by the Lab OS backend in `config.local.json`; never ask the user to paste them into chat or read the config file.
- Recipient names resolve through Lab OS Email Settings; pass `to` as a name or an email address.
