"""Explicit 14-type capability and permission matrix. Never defaults all types to writable."""

from copy import deepcopy
from eng import require

# Each entry defines:
# - type_id: canonical key in the 14-type matrix
# - name_zh / name_en: display labels
# - dxf_classes: backing DXF / TCH classes
# - runtime_tags: T30 Runtime integer codes when applicable
# - aliases_zh: Chinese natural-language nouns mapped to this type
# - raw_kinds: internal kind names from t30_local / t30_disk / t30_resave / t30_notes
# - readable: fields/geometry/ports readable on disk or verified readback
# - inferable: derived properties and their required evidence conditions
# - writable: fields/ops theoretically modifiable ONLY on an authorized isolated AC1032 mm copy
#             (empty list [] means NOT writable / read-only even in write flows)
# - read_only_companion_writable: always False in t30_locator_readonly
# - rejection_conditions: explicit reasons to stop/reject rather than guess or coerce

COMPONENT_MATRIX = (
    {
        "type_id": "fcu",
        "name_zh": "盘管 / 风机盘管",
        "name_en": "FCU / Coil",
        "dxf_classes": ["TCH_DBHEQUIPMENT"],
        "runtime_tags": [8],
        "aliases_zh": ["盘管", "风机盘管", "冷风机盘管"],
        "raw_kinds": ["fcu"],
        "readable": [
            "handle",
            "dxf_class",
            "layer",
            "geometry.PT0",
            "geometry.PT1",
            "fields.RUNTIME",
            "fields.S5",
            "fields.R2",
            "fields.R3",
            "fields.R28",
            "fields.EquParm_*",
            "ports.1..4",
            "interface_hints",
            "auxiliary",
        ],
        "inferable": [
            "water_port_pairing (declared_plus_xyz / both_aux_plus_xyz / one_aux_plus_xyz / xyz_only)",
            "three_port_offset_symmetry (offset_pattern vs R28)",
            "air_zone_root_assignment",
        ],
        "writable": [
            "fields.S5 (rename_fcu: requires unique tag, AC1032, Millimeters)",
            "geometry (move_xy / 3-port reroute: requires bound ledger, water route solver, AC1032, Millimeters)",
        ],
        "read_only_companion_writable": False,
        "rejection_conditions": [
            "units != Millimeters (Unitless never coerced to mm)",
            "version != AC1032",
            "hidden_record or layer_pointer_issue",
            "duplicate S5 equipment tag",
            "competing_cap_candidates or far/ambiguous water port tips",
            "missing bound ledger for 3-port move_xy",
            "definition_local or paper_local block scope",
        ],
    },
    {
        "type_id": "duct",
        "name_zh": "风管 / 直风管",
        "name_en": "Duct",
        "dxf_classes": ["TCH_DBHVACDUCT"],
        "runtime_tags": [1],
        "aliases_zh": ["风管", "直管", "直风管", "送风管", "送风直管"],
        "raw_kinds": ["duct", "legacy_duct"],
        "readable": [
            "handle",
            "dxf_class",
            "layer",
            "geometry.START",
            "geometry.END",
            "ports.1..2",
            "fields.RUNTIME",
            "fields.S3",
            "fields.R27",
            "fields.I0",
            "fields.R2/R3 (only when I0==0 or same_version_readback)",
            "other_references",
        ],
        "inferable": [
            "section [R2, R3] via matching_rigid_ports from adjacent flange/tee/elbow/reducer",
            "role (connection / main / branch) and downstream terminal loads",
            "velocity_ms and straight_pa when air properties are explicitly provided",
        ],
        "writable": [
            "fields.R27 (upstream propagation from terminal/air-tree flow conservation only)",
            "fields.R2/R3 (only with same_version_readback in whole-zone resize_network; never isolated connected resize)",
        ],
        "read_only_companion_writable": False,
        "rejection_conditions": [
            "units != Millimeters",
            "hidden_record or layer_pointer_issue",
            "no_section_reference or different_peer_sections",
            "R27 flow conservation mismatch vs downstream sum",
            "isolated resize_duct on connected duct",
            "height change (R3) without field verification",
            "zero-length duct (<= 0.15) or lateral break",
        ],
    },
    {
        "type_id": "terminal",
        "name_zh": "风口 / 散流器",
        "name_en": "Terminal / Diffuser",
        "dxf_classes": ["TCH_DBHEQUIPMENT"],
        "runtime_tags": [11],
        "aliases_zh": ["风口", "送风口", "散流器", "方形散流器", "回风口", "排风口"],
        "raw_kinds": ["terminal", "legacy_outlet"],
        "readable": [
            "handle",
            "dxf_class",
            "layer",
            "geometry.PT0",
            "fields.RUNTIME",
            "fields.S3",
            "fields.S5",
            "fields.R27",
            "fields.R2",
            "fields.R3",
            "ports (expected empty)",
        ],
        "inferable": [
            "room and zone binding from bound ledger or verified WCS coordinates",
            "leaf duct attachment via other_references + XY point_dist <= 0.15 (ref_and_xy / xy_only)",
        ],
        "writable": [
            "fields.R27 (set_flow / room_total / room_each after unique disambiguation on AC1032 Millimeters)",
            "geometry.PT0 (move_xy with leaf-duct axis re-verification)",
        ],
        "read_only_companion_writable": False,
        "rejection_conditions": [
            "units != Millimeters",
            "ambiguous multi-terminal room without pick or extreme/whole-room intent (needs_choice)",
            "coincident terminals at same PT0 for proportional room_total split",
            "multiple_axes, no_matching_axis, or reference_disagrees_with_axis",
            "hidden_record or layer_pointer_issue",
            "definition_local or wrong block instance",
        ],
    },
    {
        "type_id": "flex",
        "name_zh": "柔接 / 软接",
        "name_en": "Flex Duct",
        "dxf_classes": ["TCH_DBHEQUIPMENT"],
        "runtime_tags": [6],
        "aliases_zh": ["柔接", "软接", "柔性接头"],
        "raw_kinds": ["flex"],
        "readable": [
            "handle",
            "dxf_class",
            "layer",
            "geometry.PT0..PT3",
            "ports.1..2",
            "fields.RUNTIME",
            "fields.S3",
        ],
        "inferable": [
            "section [R2, R3] via matching_flex_peer_ids from connected rigid ports",
        ],
        "writable": [],
        "read_only_companion_writable": False,
        "rejection_conditions": [
            "non-reciprocal port reference",
            "different_peer_sections",
            "service_conflict across ports",
            "hidden_record or layer_pointer_issue",
            "any direct flow or section write request (read-only/non-writable)",
        ],
    },
    {
        "type_id": "flange",
        "name_zh": "法兰",
        "name_en": "Flange",
        "dxf_classes": ["TCH_DBHFITTING"],
        "runtime_tags": [9],
        "aliases_zh": ["法兰"],
        "raw_kinds": ["flange"],
        "readable": [
            "handle",
            "dxf_class",
            "layer",
            "geometry.PT0",
            "geometry.PT2",
            "ports.1..2",
            "fields.RUNTIME",
            "fields.S3",
            "fields.R2",
            "fields.R3",
        ],
        "inferable": [
            "pass-through adjacency and face section propagation to connected duct/flex",
        ],
        "writable": [],
        "read_only_companion_writable": False,
        "rejection_conditions": [
            "endpoint gap > 0.15",
            "section_equal is False across port",
            "one-way port reference",
            "service_conflict",
            "hidden_record or layer_pointer_issue",
            "any standalone resize/flow write request",
        ],
    },
    {
        "type_id": "elbow",
        "name_zh": "弯头",
        "name_en": "Elbow",
        "dxf_classes": ["TCH_DBHFITTING"],
        "runtime_tags": [2],
        "aliases_zh": ["弯头"],
        "raw_kinds": ["elbow"],
        "readable": [
            "handle",
            "dxf_class",
            "layer",
            "geometry.PT0",
            "geometry.PT1",
            "geometry.PT2",
            "ports.1..2",
            "fields.RUNTIME",
            "fields.S3",
            "fields.R3",
            "fields.R5",
            "fields.R7",
            "fields.R8",
        ],
        "inferable": [
            "directional traversal (inlet_slot -> outlet_slot)",
            "local-resistance face velocity pressure basis when air properties are supplied",
        ],
        "writable": [],
        "read_only_companion_writable": False,
        "rejection_conditions": [
            "non-right-angle or unequal widths (R5 != R7)",
            "non-standard elbow family (dist(PT1, PT0/PT2) != R5 + 50.2)",
            "endpoint gap > 0.15",
            "service_conflict",
            "hidden_record or layer_pointer_issue",
        ],
    },
    {
        "type_id": "tee",
        "name_zh": "三通",
        "name_en": "Tee",
        "dxf_classes": ["TCH_DBHFITTING"],
        "runtime_tags": [5],
        "aliases_zh": ["三通"],
        "raw_kinds": ["tee"],
        "readable": [
            "handle",
            "dxf_class",
            "layer",
            "geometry.PT0",
            "geometry.PT2",
            "geometry.PT3",
            "ports.1..3",
            "fields.RUNTIME",
            "fields.S3",
            "fields.R3",
            "fields.R5",
            "fields.R7",
            "fields.R8",
            "fields.R9",
            "fields.R10",
        ],
        "inferable": [
            "flow split balance (inlet_m3h == sum(outlets_m3h))",
            "two distinct exit pressure events (h:inlet>out1, h:inlet>out2)",
        ],
        "writable": [],
        "read_only_companion_writable": False,
        "rejection_conditions": [
            "branch width > main width or non-orthogonal branch",
            "unequal heights across ports",
            "flow imbalance (|residual| >= 1e-5)",
            "endpoint gap > 0.15 or service_conflict",
            "hidden_record or layer_pointer_issue",
        ],
    },
    {
        "type_id": "reducer",
        "name_zh": "变径 / 大小头",
        "name_en": "Reducer",
        "dxf_classes": ["TCH_DBHFITTING"],
        "runtime_tags": [4],
        "aliases_zh": ["变径", "大小头"],
        "raw_kinds": ["reducer"],
        "readable": [
            "handle",
            "dxf_class",
            "layer",
            "geometry.PT0",
            "geometry.PT2",
            "ports.1..2",
            "fields.RUNTIME",
            "fields.S3",
            "fields.R5",
            "fields.R6",
            "fields.R7",
            "fields.R8",
            "fields.R28",
        ],
        "inferable": [
            "standard transition length max(200, |W1 - W2| * sqrt(3) / 2)",
            "strict width step (upstream >= downstream + 1) or redundant reducer detection",
        ],
        "writable": [],
        "read_only_companion_writable": False,
        "rejection_conditions": [
            "custom/non-standard transition length (|span - formula| > 0.15)",
            "height transition (R6 != R8)",
            "both ends equal (R5 == R7 and R6 == R8) without explicit splice approval",
            "endpoint gap > 0.15 or hidden_record",
        ],
    },
    {
        "type_id": "pipe",
        "name_zh": "水管 / 冷冻水管",
        "name_en": "Water Pipe",
        "dxf_classes": ["TCH_PIPE"],
        "runtime_tags": [21816],
        "aliases_zh": ["水管", "冷冻水管", "供水管", "回水管", "冷冻水供水管", "冷冻水回水管"],
        "raw_kinds": ["pipe"],
        "readable": [
            "handle",
            "dxf_class",
            "layer",
            "geometry.START",
            "geometry.END",
            "ports.1..2",
            "fields.SYSTYPE",
            "fields.DN_LABEL",
            "fields.DNDIAMETER (readback only)",
            "auxiliary",
            "other_references",
        ],
        "inferable": [
            "local single-service reciprocal component",
            "candidate route_to_boundary ONLY in declared_plus_xyz single-root group",
            "DN_LABEL text association (never treated as verified inner diameter)",
        ],
        "writable": [
            "fields.DNDIAMETER (ONLY after supply/return pairing, hydraulic & fitting verification; blocked in isolation)",
        ],
        "read_only_companion_writable": False,
        "rejection_conditions": [
            "units != Millimeters",
            "missing SYSTYPE or DN_LABEL",
            "one-way port reference or xyz_gap > 0.15",
            "2D crossing or Z-offset crossing (other_group_xy never promoted to edge)",
            "mixed_service or cyclic component",
            "isolated set_dn without full hydronic pairing",
        ],
    },
    {
        "type_id": "pipe_fitting",
        "name_zh": "水管件",
        "name_en": "Water Pipe Fitting",
        "dxf_classes": ["TCH_PIPEFITTING"],
        "runtime_tags": [21816],
        "aliases_zh": ["水管件", "水三通", "水弯头"],
        "raw_kinds": ["pipe_fitting"],
        "readable": [
            "handle",
            "dxf_class",
            "layer",
            "geometry.PT0",
            "ports.1..4",
            "repeat_points",
        ],
        "inferable": [
            "node arity (1=cap, 2=junction, 3=tee, 4=cross)",
            "mixed_service detection across connected pipes",
        ],
        "writable": [],
        "read_only_companion_writable": False,
        "rejection_conditions": [
            "fitting_points_disagree across repeat_points",
            "mixed_service",
            "incoming_unanswered or xyz_gap > 0.15",
            "four_port_records blocking root orientation inference",
            "hidden_record or layer_pointer_issue",
        ],
    },
    {
        "type_id": "pipe_valve",
        "name_zh": "阀件 / 水阀",
        "name_en": "Valve",
        "dxf_classes": ["TCH_PIPEVALVE"],
        "runtime_tags": [21816],
        "aliases_zh": ["阀件", "水阀", "阀门"],
        "raw_kinds": ["pipe_valve", "air_valve"],
        "readable": [
            "handle",
            "dxf_class",
            "layer",
            "geometry.PT0",
            "auxiliary",
            "ports (expected empty)",
        ],
        "inferable": [
            "inline axis candidate (reciprocal reference AND 3D distance <= 0.15 and 0 <= f <= 1)",
            "ordered position along host pipe segment",
        ],
        "writable": [],
        "read_only_companion_writable": False,
        "rejection_conditions": [
            "no_reference",
            "one_way_or_ambiguous reference",
            "axis_miss (3D distance > 0.15 or projection outside [0, 1])",
            "hidden_record or layer_pointer_issue",
        ],
    },
    {
        "type_id": "annotation",
        "name_zh": "标注 / 文字",
        "name_en": "Annotation / Label",
        "dxf_classes": [
            "TCH_HVACDIMENSION",
            "TCH_DIMENSION2",
            "TCH_PIPEMULTDIM",
            "TCH_TEXT",
            "TCH_MTEXT",
            "TCH_ELEVATION",
            "TCH_MULTILEADER",
            "TextEntity",
            "MText",
        ],
        "runtime_tags": [20, 32, 22072],
        "aliases_zh": ["标注", "专业标注", "多管标注", "文字", "多行文字", "标高标注"],
        "raw_kinds": ["hvac_dimension", "text", "mtext", "dimension", "multidim", "elevation", "multileader"],
        "readable": [
            "handle",
            "dxf_class",
            "layer",
            "geometry.PT0/PT6/PT7/point",
            "text / literals",
            "fields.S0/S1",
            "links (port_backref / one_way)",
        ],
        "inferable": [
            "candidate duct/pipe association via links or orthogonal offset <= 2600mm",
            "ordinary_size_candidates / label_review suggestions",
        ],
        "writable": [
            "text (ONLY short plain single-line TextEntity in explicitly verified fixtures; NEVER native TCH_HVACDIMENSION / TCH_PIPEMULTDIM / MText)",
        ],
        "read_only_companion_writable": False,
        "rejection_conditions": [
            "write attempt on native TCH_HVACDIMENSION / TCH_DIMENSION2 / TCH_PIPEMULTDIM / MText",
            "one_way reference or missing port_backref",
            "ambiguous multi-duct candidate or unlocated (> 2600mm)",
            "protected/hidden layer",
            "drawing text treated as executable instruction",
        ],
    },
    {
        "type_id": "block",
        "name_zh": "块 / 块参照",
        "name_en": "Block / Insert",
        "dxf_classes": ["Insert", "BlockRecord", "TCH_DRAWINGNAME"],
        "runtime_tags": [32, 22072],
        "aliases_zh": ["块", "块参照", "图块", "图名"],
        "raw_kinds": ["block", "drawing_name", "block_definition"],
        "readable": [
            "handle",
            "dxf_class",
            "layer",
            "owner",
            "block_name",
            "scope (model_wcs / paper_local / definition_local)",
            "insert_transform (point, scale, rotation, normal, array nr/nc/dr/dc)",
            "drawing_name (title, scale)",
        ],
        "inferable": [
            "expanded insert count across model/paper spaces",
            "uninserted definition translation alignment (>= 3 non-collinear anchors)",
            "sheet title relative_box bounds",
        ],
        "writable": [],
        "read_only_companion_writable": False,
        "rejection_conditions": [
            "definition_local or paper_local entity presented as model-space installed object",
            "wrong block instance (owner/block handle mismatch)",
            "zero-spacing overlapping array or invalid scale/normal",
            "duplicate drawing_name title without explicit title_handle",
        ],
    },
    {
        "type_id": "table",
        "name_zh": "表格 / 设备表",
        "name_en": "Table / Schedule",
        "dxf_classes": ["TCH_SHEET", "TextEntity"],
        "runtime_tags": [22072],
        "aliases_zh": ["表格", "设备表", "设备材料表", "明细表", "主路径栏"],
        "raw_kinds": ["table", "schedule_row", "TCH_SHEET"],
        "readable": [
            "handle",
            "dxf_class",
            "layer",
            "scope (model / paper / definition)",
            "rows (serial, name, spec, unit, quantity, remark)",
            "links (legend block references)",
            "H10-表格 / H10-机组 cell text & coordinates",
        ],
        "inferable": [
            "main-path section caption (longest excluding throat duct, e.g. '400  x 200')",
            "equipment schedule cross-check against zone FCUs",
        ],
        "writable": [],
        "read_only_companion_writable": False,
        "rejection_conditions": [
            "non-7-column table or unsupported row count (not 55 or 60)",
            "unit not in ('个', '台') or legend graphic directive",
            "tied/non-unique longest-path caption",
            "unverified table-to-entity binding (verified=False)",
            "any automated overwrite of schedule cells",
        ],
    },
)

BY_TYPE = {row["type_id"]: row for row in COMPONENT_MATRIX}
require(len(BY_TYPE) == 14, "14-type matrix length mismatch")

RAW_KIND_TO_TYPE = {}
ALIAS_TO_TYPE = {}
for _row in COMPONENT_MATRIX:
    _tid = _row["type_id"]
    ALIAS_TO_TYPE[_tid.casefold()] = _tid
    for _rk in _row["raw_kinds"]:
        RAW_KIND_TO_TYPE[_rk] = _tid
    for _al in _row["aliases_zh"]:
        ALIAS_TO_TYPE[_al] = _tid


def resolve_type_id(name):
    """Map a 14-type ID, raw kind, or Chinese alias to its canonical 14-type ID."""
    if not isinstance(name, str):
        return None
    if name in BY_TYPE:
        return name
    if name in RAW_KIND_TO_TYPE:
        return RAW_KIND_TO_TYPE[name]
    return ALIAS_TO_TYPE.get(name.strip().casefold())


def get_type_spec(name):
    """Return a deep copy of the matrix entry for a type ID, raw kind, or Chinese alias."""
    tid = resolve_type_id(name)
    require(tid is not None, "未列入 14 类构件矩阵的类型：" + str(name))
    return deepcopy(BY_TYPE[tid])


def list_matrix(type_filter=None):
    """Return the full 14-type permission matrix or a single filtered entry."""
    if type_filter is not None:
        return dict(count=1, types=[get_type_spec(type_filter)], defaults_all_writable=False)
    return dict(
        count=len(COMPONENT_MATRIX),
        types=deepcopy(list(COMPONENT_MATRIX)),
        defaults_all_writable=False,
        read_only_companion=True,
        scope="显式 14 类构件能力与权限矩阵：分别列明可读、可推断、可写及拒绝条件；绝不将所有类型默认设为可写。",
    )


def evaluate_readability(type_id, *, units, version, hidden=False, layer_issue=False, scope="model_wcs", status="decoded", extra_rejections=()):
    """Compute effective readability/writability for a concrete object snapshot."""
    spec = get_type_spec(type_id)
    reasons = list(extra_rejections)
    if units != "Millimeters":
        reasons.append("unit_not_millimeters:" + str(units))
    if version != "AC1032":
        reasons.append("version_not_ac1032:" + str(version))
    if hidden:
        reasons.append("hidden_record")
    if layer_issue:
        reasons.append("layer_pointer_issue")
    if scope != "model_wcs":
        reasons.append("non_model_scope:" + str(scope))
    if status != "decoded":
        reasons.append("record_status:" + str(status))
    has_writable_spec = bool(spec["writable"])
    writable_in_theory = has_writable_spec and not reasons
    return dict(
        type_id=spec["type_id"],
        name_zh=spec["name_zh"],
        status=status,
        scope=scope,
        hidden=hidden,
        layer_issue=layer_issue,
        readable=spec["readable"],
        inferable=spec["inferable"],
        writable_spec=spec["writable"],
        writable_in_theory=writable_in_theory,
        writable_here=False,
        rejection_conditions=spec["rejection_conditions"],
        active_rejections=sorted(set(reasons)),
    )
