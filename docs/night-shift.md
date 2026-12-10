# Night shift

Unattended agent jobs on one machine at night. A person approves a job file, it goes in `inbox/`, the runner runs it, the result lands in `outbox/<id>/`.

Status: tested with fakes, and run once for real (2026-12-10) with Hermes Agent and a 2-bit Qwen4-35B-A3B on a 24 GB laptop: a done job, a rejected job, a timeout and a sandbox check all behaved. The agent wrapper is host-specific and not part of this repo.

## Config

The queue folders live outside this repo.

```toml
[nightshift]
root = "~/night-shift"              # inbox/ running/ outbox/ failed/
work_root = "~/night-shift-work"    # every job's workdir is inside this; must not overlap root
input_roots = ["~/night-shift-inputs"]
approver = "owner"                  # approved_by must equal this
agent = ["/path/to/agent-wrapper", "{workdir}", "{task_file}", "{base_url}", "{model_name}"]

[nightshift.models.example]
server = ["/path/to/llama-server", "-m", "/path/to/model.gguf", "--port", "8090", "-c", "65536"]
ready_url = "http://127.0.0.1:8090/health"
base_url = "http://127.0.0.1:8090/v1"
model_name = "example"
start_timeout_s = 600
```

Run: `uv run henchmen-night --config night-shift.toml`. One job per run, oldest first.

## Job file

`inbox/<id>.md`:

```markdown
---
id: 2030-01-01-example
title: Example job
approved_by: owner
approved_at: 2030-01-01T22:15+01:00
model: example
max_runtime_min: 240
max_attempts: 2
network: false
workdir: ~/night-shift-work/2030-01-01-example
inputs:
  - ~/night-shift-inputs/prompts.tsv
done_when:
  - result.md has one section per prompt
deliverables:
  - result.md
  - raw/
---

## Task
Plain instructions to the agent.
```

The header is a strict subset of YAML (`key: value` and simple lists). Unknown keys reject the job. A deliverable ending in `/` is optional. `done_when` is passed to the agent; the code checks only that the deliverables exist and are not empty.

## What the runner guarantees

- No `approved_by`, unknown key or model, `network: true`, a workdir outside `work_root`, or an input outside `input_roots`: moved to `failed/`, state `rejected`, nothing runs.
- Every job gets `outbox/<id>/status.json` (`done`, `partial`, `failed`, `timeout`, `rejected`). It is written as `failed` before the run starts, so a power cut still leaves a report.
- The model server and the agent are stopped after success, failure, timeout or SIGTERM. A server already answering on the port is not used or stopped.
- Symlinks made by the agent are not copied to the outbox.

`approved_by` is a field in a file, not a signature: whatever can write to `inbox/` can approve. Keep `root` out of every sandbox mount.

## Sandbox (the agent wrapper's job)

The runner does **not** sandbox the agent. The `agent` command must run it so that only the job's workdir is mounted, with no credentials, and no network beyond the model server. Check that before the first unattended run: a job that tries to read outside its workdir must fail.

Learned with Hermes Agent: use the Docker terminal backend with the network off and only the `terminal` and `file` toolsets; set the work folder mount in its config file (the CLI ignores the environment variable); remove its leftover containers and stop its background gateway after each job. The agent process itself still runs on the host, so the toolset limit is part of the sandbox.

## Host: macOS

`nightshift/host/macos.plist.example` schedules 01:00 under `caffeinate -i -s`. Plug in the charger. A closed lid without an external display still sleeps the machine. For Linux, replace this with a systemd timer; nothing else changes.
