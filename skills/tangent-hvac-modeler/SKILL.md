---
name: tangent-hvac-modeler
description: 在 AutoCAD 2024 与天正 T30 中按图层、位置或句柄检索和读取局部构件、追溯上下游，试算联动改径、变径删并、风水三端重接、横移与越锚重布、中文指令定位、跨版移交、可信新工程属性副本、方向复核、跨图识别、位移、代号变化、大图分批抽样与历史回读，在授权隔离样件上验证局部修改、盘管三端伸缩与风水双选集。核查常驻会话，准备原图套绘副本，规划盘管多室送风、变径、供回水接管和中断续作，区分普通 DWG、原生样件和实测连接。
---

# 天正原生建模与会话保护

先用 `cad_versions` 确认宿主、插件、接口与配置。以下历史 T30 实验流程不得移植到 T20 或未核实版本。默认交付走 `deliver_dwg` 与[分阶段试改验收](../../versioning/native-dwg.md)，项目工作副本回读不代表完整原生主图通过验收。

**多口风量改动与存图核对**：按[合并意图与改稿](references/flow.md)，同源同版同盘管，`t30_intent_resolve` → `t30_intent_plan` → `t30_flow_review` → `t30_flow_compare`。先保留各口指定量与未改口，再核共段抵消；文字、改径建议不并入原意图。1.18 只读，不提供批量写入。

**大图局部抽查**：按点位、图名窗口、指定句柄及已定位冲突分批读局部原始字段时，先读[范围与双读条件](references/spot.md)。`t30_spot_plan` 只读磁盘，`t30_spot_replay` 只对历史归档；新 `t30_spot_live` 仅用户指定、独立、完整、已保存且只读打开的副本，不操作活动原件。不能将分批结果拼成现场管网。

优先固定接口和可复核数据。菜单、ARX、可创建对象、连通、重开保持、满足设计是不同证据；报告停在哪一层。不要只因桌面常驻就操作活动图。

**已知点位及叶句柄**：依 `$autocad-tangent-inspect` 的 `references/metric.md` 用 `t30_block_pick` 反查完整实例链、阵列行列与身份。只读；单用拾取矩阵可能错认首格。

**共享定义与同图多实例**：读 `$autocad-tangent-inspect` 的 `references/placements.md`。先核插入路径与实例摘要，禁止将局部定义当顶层目标。标记 32 的 `t30_issue_plan` 不生成写入票据。

**专业文字与设备表**：新连接 `cad_doctor.stage.notes.version=1.17.0` 后按 `$autocad-tangent-inspect` 的 `references/notes.md` 核明文、七列表与水管反查。表格数量与设备原值有冲突时，同时列出表行、同版句柄、风档、单位缺口与风路差额，不将图面文字或旧版记录当作更改指令。

**专业标注与风量文字**：按 `$autocad-tangent-inspect` 的 `references/labels.md`，`t30_label_impact` 区分原意图和额外建议，`t30_label_schedule` 只做排布试算；标记 32 独立读盘不接写入。

**可信新项目的隔离属性试验**：先读[新工程副本契约](references/project.md)。1.7 仅允许明确获准的新工程独立输入，经意图复核、白名单、会话和授权门槛后受控试验盘管代号或送风量；尚无本版真实新工程实写验收。不是活动图写入或通用命令接口，不能用于过往试件。`t30_project_compare` 可独立查块内和布局实体记录差异。

**中文局部任务、消歧及跨版续作**：无旧聊天、只有用户意图时，先读[中文定位与移交](references/intent.md)。`t30_intent_resolve` → 唯一定位后 `t30_intent_plan`；切换图纸重做配准，核对成果用 `t30_intent_audit`，仅有实测证据才查 `t30_intent_handback`。这组入口均只读，不能替代下列实际操作授权。

**H14 已中止，不得重发**：先查 `cad_doctor.stage.host_identity.version=1.16.0`，再取 `t30_engine_catalog.trial.job_id` 查 `t30_engine_status`，读[中止交接](references/checkpoint.md)。原计划只可复核；旧连接、旧批准、文件丢失或更名都不恢复资格。不自动关图。H15 尚缺 H14 成功回执。

**仅定位风路或试算风量**：从 `$autocad-tangent-inspect` 的 `references/circuit.md` 进入。`t30_circuit_inventory` → `t30_circuit_trace` → 同版路径与试算，不能把 R27 算术或两版投影相同当作实测。

**H14 改径与 H15 固定试移**：用 `t30_trial_review`，先读[隔离试验契约](references/stretch.md)。H14 先行，H15 另行批准，仅允许 `h13-03` 中盘管 `137` 及配套三端沿 X −50 mm 的锁定试件。两者未有本版本原生实测，普通几何样件不能代替。

**盘管三端联动**：横移、越过首直段、异高交叉、双弯投影、锁定、避障、对照另存副本或追查 H10 水向时读[三端重布契约](references/routing.md)。先 `t30_disk_inventory` 与 `t30_system_bind`，再 `t30_route_anchors`。`t30_plan_reconnect` 与 `t30_system_move` 仍是仅同轴的旧入口，不能把新投影当写入许可。

**未登记图或独立读盘核对**：走 `$autocad-tangent-inspect` 的 `references/disk.md`；用 `t30_disk_inventory` 先查覆盖与指纹。可读文件不代表可写、已保存内存或当前选集。

**多构件或 H13 以后版本**：读[管网联动契约](references/assembly.md)，从 `t30_engine_catalog` 发现 1.2 入口。新图先 `t30_scope_dwg`，不要直接用单对象写入串联改网。

1. **选择路径**。用户说“选中、找出、修改、移动、接管、只改这里、别动其余部分”时，先读[局部操作契约](references/local.md)，优先使用 `t30_local_capabilities` → `t30_find_objects` → `t30_read_object` → `t30_preview_edit`。不要要求用户手填 JSON；将自然语言映射成参数。多个候选先按位置和上下文消歧，绝不默认第一条。只问图纸或经验：用 `inspect_dwg`、`hvac_stage_index` 和 `search_hvac`。只需示意：走 `$cad-automation`。原生任务读[宿主、样件与恢复](references/session.md)。默认不用屏幕操作，不用当前焦点、绝对屏幕坐标或上次 PID。
2. **只读预检**。`cad_doctor` 查安装与快照，`t30_session_status` 查正在运行的宿主。仅当 `readable=true` 且需要实测才将刚取得的 `pid` 传 `t30_compare_live(expected_pid)`。这只支持登记 H10 的唯一 runs 副本。`dirty=true` 可做限定抽查，禁止写、保存、重开、修复、退出。其他图默认离线；只有用户指定、已打开的唯一 `inbox/runs` 授权副本，才可按独立 `t30_probe_local` 的完整路径和摘要再验。不要用 H10 身份替其他文件取证。
3. **计划与副本**。由 `$hvac-design-master` 核准数据。`plan_t30_zone` 检查点位、缺项与候选尺寸；必须核对 WCS、层高和真实接口。用户明确要套绘准备时，复核 `inspect_dwg` 的摘要，调用 `prepare_t30_overlay`。确认新目录、清单与摘要；这一步没有绘制构件。
4. **原生实施**。按[风水构件与连接](references/native.md)分小段验证。当前正式 MCP 未开放活动图写入；不要用旧脚本替代授权。`t30_stage_edit` 只备份试件与投影。`t30_apply_copy` 在项目工作区完成一次授权后可持续执行隔离副本写入；内部仍要求受检建模适配器，真实新项目缺适配器时交付计划、阻塞原因和实操检查点，或由人在 CAD 中实施。`plan_only`、需要重接或外来图不可通过旧的单件及 H14 接口实写；新工程属性实验须另按 `references/project.md`。缺适配器时交付计划、阻塞原因和实操检查点，不能宣称已画。
5. **验收**。先查 `t30_job_status`，核实独立 `result.dwg`、回执和指纹，用 `t30_compare_objects` 审核白名单外变化。未执行、未重开、未核完整端口均须说明。风区与供回分别检查，核对同一设备三端，再到保存后独立重开证据。先做一个正例和一个可检出的断开负例，再放大到楼层。留存基准、修改集、对象映射、证据与未建项，交 `$hvac-design-review`。
