# Changelog

## 0.2.1

- Reworked Windows onboarding into a pending-request → one-time user decision → isolated write/save/readback flow.
- Separated test-only approval from a time-limited project work-copy grant; added DPAPI-backed local state, path-bound output, revocation, expiry, and no-blind-retry behavior.
- Bound native staged plans to the active project grant and export verified results only into the authorized output subtree.
- Added generic AutoCAD Core Console discovery and clarified that plain CAD discovery, HVAC compatibility, license state, and native write verification are separate evidence.
- Refreshed the public release manifest and native component pins; private project fixtures remain excluded.

## 0.2.0

- Added one-time project work-area authorization for continuous CAD/HVAC work.
- Kept source, plan, isolated-copy, CAD-session, save, reopen, and readback guards internal to the engine.
- Added onboarding scripts for project authorization and the final isolated write/save/reopen test.
- Updated the Windows integration Skill, README onboarding prompt, MCP instructions, and project/native copy bridges to reuse one project grant instead of per-operation protocol prompts.
- Made local CAD discovery honor environment-provided installation roots and tolerate absent optional public sample/catalog fixtures.

## 0.1.0

- Initial public release of the CAD Workflow HVAC framework.
- Added Windows environment and agent/MCP integration health skill.
- Published read-only CAD/T30 inspection, HVAC calculation, routing, evidence, and validation modules.
- Removed internal project records, customer drawing references, local release evidence, and machine-specific paths from the public distribution.
