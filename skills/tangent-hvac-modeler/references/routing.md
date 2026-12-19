# 三端重布与方向复核 · 1.5.0

**使用情景**：用户要横移、越过首直段、保持风口与公用干管不动、避开一个已知障碍、对照人工修改后的副本，或追查示例项目五层水管箭头。只用下列四个只读入口。它们不执行天正命令，不创建工作包，不提供审批通道，不能串接单构件写工具模拟改网。

另有[锁定三端试验](stretch.md)；只适用于单独授权的试件，不把任意路由预案转换成执行请求。

## 1. 先明确对象和边界

- `t30_disk_inventory(source)` 取 SHA；`t30_system_bind` 核对 `zone` 和对应的设备、末端。登记 `gz-5f-h10` 可省 `master`，其他已批准副本按 `$hvac-network-review` 的 `references/systems.md` 绑定本项目完整台账，不能借用示例项目参数。仅支持完整 AC1032 毫米、独立送风树、单供单回，供回前三段均为正交水平—立管—水平至三通或端件；不含阀门及未覆盖族。
- `t30_route_anchors(source,expected_sha256,zone,master?)` 从文件和台账推导盘管、共用风段、服务对象、水接点与锚点。`water.nodes/pipes` 是从盘管向公用管走，`flow_order` 是按服务顺流。锚点固定指坐标和既有接入方向不变；绕移可能改变其关联对象，如需同时保护原引用，用 `limits.fixed`。不要把盘管基点当水口，水口为设备引用及唯一单接点证据。
- `t30_route_plan` 在上述输入加 `dx_mm,dy_mm`，用 WCS 毫米带正负量，单轴不超过 10,000，至 0.001 mm，合位移须大于 0.15 mm。不推测图面方向等于建筑南北，不支持旋转。明确要求不动的图元先锁定。不要为获得方案而减小余长或取消用户约束。

## 2. 可选约束与判读

不传 `limits` 时仅比较实验值，风、水最短轴向直段各 100 mm。不是规范、厂家或安装净距。传入则至少含 `basis_id,min_duct_mm,min_pipe_mm`，可追加：

|键|意义|
|---|---|
|`fixed`|当前版本不许变动的专业对象大写句柄数组。发生坐标或关联变化都要拒绝。|
|`obstacles`|最多 80 个明确 WCS 禁入盒 `[{id,lo:[x,y,z],hi:[x,y,z]}]`，各维下界严格小于上界。须核实标高，不将平面线条当作梁。|
|`body_offsets`|一个同格式盒，**相对新设备基点**，包含基点，坐标范围 ±30000。可按实际检修条件扩展；未知机身或检修范围则省略并标缺。|
|`envelopes`|整组提供 `air_buildout_mm` 单侧外包、`water_outer_mm:{DNxx:含保温总外径mm}` 覆盖全层、`gap_mm` 比较净距；多材料同 DN 不同外径另核。不可拿 DN 充外径。|
|`mode`|`auto`、`slide` 沿直管吸收轴向位移并把横移传到分支、`post_reducer` 保留设备短接并在后段伸缩、`dogleg` 只用同图同宽高的双弯与法兰尺寸族。|
|`water_mode`|`auto`、`three_legs` 或 `detour`。绕移方案平移立管，在水平支路中点多设两处转折，按现有轴线计长，新增弯头实物尺寸待测。|

`auto` 优先保留三段水支和原构件；必要时试双弯的 5 个分布点及供、回单独或两路绕移。只找第一个满足筛查的方案，`blocked` 只说明本族策略未解。`alternatives_rejected` 记录拒绝位置。没有 `plan_sha256` 就没有可比预案。已有跨高水管附加引用须保持异高交叉，但不据此连通。筛查变动直段、主风管件包络及给定障碍；未自动提取结构、吊顶、检修及全部专业管件。缺尺寸只看裸风管、水轴和设备基点。

`geometry_only` 仅代表在内存副本重建全层风、水拓扑及逐路守恒；`ledger.changes` 给受支持字段的前后差，`@` 为拟新增件的角色而非 CAD 句柄。`value_roundtrip` 仅证明清单可反演可读数据，不是 DWG 撤回。`metrics` 只比较直段沿程；双弯使直段变短不代表总阻力下降。对照 `annotation_review` 追查普通文字、专业标注和尺寸表；未移动图上标注。`native_reopened`、`can_write` 必为假。

## 3. 人工副本及方向

- `t30_route_compare` 使用与投影相同的全部参数，并给 `plan_sha256,candidate,candidate_sha256`。只限已核同源、同版存储、获准的独立副本，先盘点候选图。若新增件，按真实核对给完整 `created:{"@角色":"候选大写句柄"}` 一一映射，不猜句柄，不接受复用。检查 `total_mismatches,unchanged_targets,protected_differences,missing,unexpected,other_top_count_delta`。列表截断在 60 项。即使 `projected_fields_match` 为真，仍须同源证据、普通图元差异检查、未读内部字段、真实尺寸、FLOWDIR、重开和系统选集；不自动重试或恢复。原件不可用来试写，撤回优先保留未经改动的底本和另存结果。
- `t30_route_direction(expected_sha256,observations?)` 仅示例项目 H10 登记版。重核两次独立工作副本的同源对象及当时属性、重开和登记证据，不运行归档脚本。`flag_changes` 是历史字段变化，`review` 是按文件点序解释与服务的差异，两者不能混同。标高可区分立管端点，水平管仍需原生起终命名和箭头。`observations` 按本版水管句柄传 `{evidence_id,native_start,native_end,flowdir,arrow_from,arrow_to}`，坐标须为两个完整 WCS 端点而非箭头符号短线。`flowdir` 为 `起点->终点` 或 `终点->起点`；只能校核所报资料的内部一致性，不取消历史警示。

## 4. 旧客户端备用只读入口

```powershell
$py='CAD_WORKFLOW_ROOT/venv/Scripts/python.exe'
$cli='CAD_WORKFLOW_ROOT/skills/tangent-hvac-modeler/scripts/routing.py'
$read='CAD_WORKFLOW_ROOT/skills/autocad-tangent-inspect/scripts/disk.py'
$d='{"source":"gz-5f-h10"}'| & $py -I -B -X utf8 $read t30_disk_inventory | ConvertFrom-Json
$q=@{source='gz-5f-h10';expected_sha256=$d.sha256;zone='W2'}
$q|ConvertTo-Json -Compress| & $py -I -B -X utf8 $cli t30_route_anchors
$q+=@{dx_mm=300;dy_mm=500}
$q|ConvertTo-Json -Compress| & $py -I -B -X utf8 $cli t30_route_plan
```

本例仅为算法回归，不能按此移动用户设备。`validation/t30_routing/` 含离线回归、独立复算和只读协议验收。不必重启 CAD。
