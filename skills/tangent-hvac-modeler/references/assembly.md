# 管网联动与跨图识别 · assembly 1.2

**适用**：改风量后还要配套改径、查几处三通、实际风口路径、移动盘管如何伸缩供回水、冗余变径、图纸能否接入、新图选择器，以及同工况初筛。先调用 `t30_engine_catalog`，用返回的版本与案例，不依赖上一聊天中的句柄或 PID。`t30_local_capabilities` 仍是 1.1 的单对象契约；其旧静态试验标志不代替 H13 归档。H13 四份归档中 01 是界面恢复，02–04 是原生自动重开。

## 选择正确的入口

- **新图**：获准的本机 `inbox`/`runs` 绝对路径 → `t30_scope_dwg`。`native` 是顶层 TCH_ 数，不是暖通对象数。`mapped_class_candidates` 只是静态类。`Unitless` 不等于毫米。若单位、代理、未知类、数量或版本不合要求，先列差异，绝不修改单位以通过检查。`sample:` 样图只做磁盘盘点。`t30_find_objects` 仍用于查范围、层或文字。
- **已登记**：`t30_engine_catalog.aliases` 和 `.history` 提供 SHA；`t30_engine_read(source,expected_sha256,handles)` 读 1–32 个同版对象。`h13-01`…`h13-04` 是独立成果，不能用同名旧基准替代。`t30_trace_network` 从回读帧重新识别网络，不借用旧房号与路径；可传 `root` 盘管或唯一入口句柄。无设备时要求唯一未挂风口的入口直段。反推风口位置是唯一末段平面匹配，不是原生双向端口。多源、环、未覆盖或歧义必须停止。
- **授权实测**：仅用户明确指定已经打开的唯一保存副本，磁盘复核无阻塞并刚查过 `t30_session_status` 后，可用 `t30_trace_live(path,expected_sha256,expected_pid,root?,options?)`。不接管 H10 工作图，不开图、不切图、不执行选择。只读入口另行核验绝对路径、指纹、PID、配置模块、WCS、毫米、DBMOD=0、唯一且已保存、数量、低位 ID 和类；失败保持现场。上限 2400，不在多个时点拼凑帧。此版无新项目现场正例。未经批准不为验证而打开外来 DWG。
- **试算**：`t30_network_resize(source,expected_sha256,zone,options?)`。`zone` 用登记分区而非推导根；`air-a`、`air-b`、`hydro`、`h13-03/04` 用 `air`，`west` 用 `west`。S1 单直管只核文字。`options` 可省，若传只允许 `main_ms`、`branch_ms`、`widths_mm`（严格递增整数）、`flow_changes`（风口句柄→m³/h）、`shrink`（默认假）。5/3 m/s 是样件参数，不是规范或厂家值。审查 `blocking`、`sizing`、`edits`、`derived_lengths`、`labels`、`review_handles`。支路尺寸要随三通直通口和弯头校核，设备喉口不强行拉大。外部计算书与专业标注不会自动更新。
- **移位与修复**：`t30_plan_reconnect(...,fcu,dx_mm,dy_mm)` 推算风侧首段和供回各三段至第一固定点；只对已读正交族，越过锚点或横移不发改动。`t30_contract_reducer(...,zone,reducer,options)` 仅试算同截面同流量下的冗余管件删并与重接。`t30_recover_edge(...,zone,observed)` 要求同版完整回读帧，格式按 `handle → {handle,kind,dxf_class,object_name,layer,fields,geometry,ports}`；只对无其他变化的一对刚性断口建议恢复。不得编造实测帧或向天正直接写 ID。不运行 RCOV。以上三项不能实写。
- **工程核对**：`t30_floor_crosscheck(expected_sha256)` 仅示例项目 H10 登记版；同房多口按房号、WCS 和单口量分配。`t30_equipment_screen(zone,duty,candidates)` 用同一工况、同一挡位的有效数据。`duty` 必需 `condition,air_m3h,static_pa,total_kw,sensible_kw,max_noise_db,max_water_m3h,max_water_pa,space_mm`。每档必需 `model,speed,condition,source_id`，比较项 `air_m3h,static_pa,total_kw,sensible_kw,noise_db,water_m3h,water_pa,envelope_mm` 缺了就不能列备选；`power_w` 仅所有合格项齐备才用于排序。尺寸为含检修条件的长宽高毫米。不同声学口径、测试条件或风机曲线点不可混用；未确认的资料不要代填。不是签审或选定机型。

## H14 历史试件只读复核

`h13-04 / air / {}` 可用 `t30_network_resize` 重算。原试验 29 项宽度或坐标、1 项推导长度、4 条普通文字只是检查目标。`can_stage=false`，不发准备或执行。读取[中止交接和验收判断](checkpoint.md)，先以实际状态判断；不要把历史 `staged`、预演、模拟保存或相同文件摘要当作重开验收。H15 条件与审批仍独立。

## 当前客户端未刷新时

用隐藏非交互 PowerShell；只读脚本不能写入或打开 CAD。`t30_trace_live` 仍需用户指定的已开副本。

```powershell
$py='CAD_WORKFLOW_ROOT/venv/Scripts/python.exe'
$cli='CAD_WORKFLOW_ROOT/skills/tangent-hvac-modeler/scripts/assembly.py'
$cat='{}' | & $py -I -B -X utf8 $cli t30_engine_catalog | ConvertFrom-Json
@{source='h13-04';zone='air';expected_sha256=$cat.history.'h13-04'.sha256} | ConvertTo-Json -Compress | & $py -I -B -X utf8 $cli t30_network_resize
```

## 迁移经验

19 份本机样图均未声明毫米且含未覆盖 TCH 类，含墙、门窗、标注、水管阀件、旧格式；不能整体放行。适配新族先分离“能识别类、能读参数、能解析端口、可受控修改、保存后保持”五种证据。新增测试至少保留正例、同类错版或断口负例、变更字段和保护清单、会话前后状态和回滚路径；异图重复同一拓扑只能算回归，不能算跨项目实写验收。
