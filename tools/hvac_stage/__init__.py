"""Versioned floor contracts and native T30 evidence checks; no import-time CAD calls."""

VERSION = "1.0.0"
READ_TOOLS = (
    "hvac_stage_index",
    "review_hvac_floor",
    "diff_hvac_floors",
    "plan_t30_zone",
    "audit_t30_network",
    "verify_hvac_release",
    "compare_dwg_base",
    "t30_session_status",
    "t30_compare_live",
)
WRITE_TOOLS = ("prepare_t30_overlay",)
