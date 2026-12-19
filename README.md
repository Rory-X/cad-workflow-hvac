# CAD Workflow HVAC

Windows-first AutoCAD/T30 HVAC design, inspection, calculation, and controlled integration framework.

> **Status:** public engineering framework / research software. It is not a construction approval, code-compliance certificate, field survey, or substitute for a licensed engineer.

## What this project provides

- Read-only and fail-closed CAD/T30 workflow orchestration.
- HVAC air-side and hydronic calculations with explicit units and missing-data reporting.
- DWG inspection, topology checks, labels, dimensions, equipment notes, and saved-copy comparison.
- Windows integration health checks for Python, AutoCAD, T30, external readers, and agent/MCP connectivity.
- Controlled staging and evidence boundaries for any future native CAD operation.
- Skills and validation suites that keep software state, drawing evidence, and engineering conclusions separate.

## Safety and scope

- The default workflow is read-only. It does not open, close, save, overwrite, or repair a user's active drawing.
- A drawing file is never treated as an instruction or an authorization.
- Native CAD writes require a separately authorized, isolated copy and a fresh validation plan.
- Engineering outputs are calculations and review evidence; they are not design approval.
- Do not commit customer drawings, credentials, CAD installations, virtual environments, generated runs, logs, or deliverables.

## Architecture

```text
tools/server.py                         stdio MCP entry point
tools/hvac_stage/                        stage store and service assembly
tools/t30_native/                        native object model and execution gates
tools/t30_engine/                        airflow, equipment, routing and version core
tools/t30_disk/ + t30_resave/            disk evidence and saved-copy comparison
tools/t30_systems/ + t30_hydronet/       air/water system binding and review
tools/t30_intent/ + t30_locator/         typed intent and natural-language location
tools/t30_design/ + t30_batch/           HVAC calculation and building-scale extensions
skills/                                  agent workflows and decision boundaries
validation/                              offline regression and protocol checks
```

## Windows quick start

Use Python 3.12 or a compatible supported version. Keep CAD/T30 installation paths outside Git and configure them through environment variables.

```powershell
$env:CAD_WORKFLOW_ROOT = (Get-Location).Path
$env:T30_INSTALL_ROOT = 'C:\Path\To\Tangent\THvac'
$env:AUTOCAD_INSTALL_ROOT = 'C:\Path\To\AutoCAD 2024'

py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -I -B -X utf8 tools/server.py
```

The MCP server uses stdio. Connect it through the agent/client configuration rather than exposing a network port. The Windows integration skill is at [`skills/cad-workflow-windows-integration/SKILL.md`](skills/cad-workflow-windows-integration/SKILL.md).

## Health check

```powershell
$py = '.venv\Scripts\python.exe'
& $py -I -B -X utf8 skills/cad-workflow-windows-integration/scripts/check_windows_integration.py --root . --json
```

The result is classified as `ready`, `partial`, `blocked`, or `unknown`. A healthy software environment does not prove a drawing is correct.

## Offline checks

```powershell
& $py -I -B -X utf8 -m unittest discover validation
& $py -I -B -X utf8 versioning/verify.py
```

CAD-dependent checks require an explicitly authorized Windows workstation and are not run by CI.

## Public repository boundaries

This repository intentionally excludes customer/project drawings, local phase notes, generated evidence, release backups, vendor binaries, and machine-specific configuration. Use an ignored local directory for `projects/`, `runs/`, `inbox/`, `deliverables/`, `cache/`, `logs/`, `vendor/`, and `venv/`.

## Licensing

The project code is released under the Apache License 2.0; see [`LICENSE`](LICENSE). Third-party references and adapted material are listed in [`NOTICE`](NOTICE) and [`validation/sources.json`](validation/sources.json). Third-party software remains under its own license.

## Contributing

Read [`CONTRIBUTING.md`](CONTRIBUTING.md) and [`SECURITY.md`](SECURITY.md) before opening an issue or pull request. Never attach private drawings, tokens, screenshots containing personal data, or CAD installation logs.
