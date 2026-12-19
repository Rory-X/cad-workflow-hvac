"""Local, model-agnostic T30 component operations, additive to hvac_stage."""

VERSION = "1.1.0"
READ = (
    "t30_local_capabilities",
    "t30_find_objects",
    "t30_read_object",
    "t30_probe_local",
    "t30_preview_edit",
    "t30_compare_objects",
    "t30_job_status",
)
WRITE = ("t30_stage_edit", "t30_apply_copy")
