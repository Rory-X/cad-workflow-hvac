# 单层风水联动、冷源边界及变更复核 · 1.4.0

本节用于经同版核对的 DWG 及楼层台账。十个入口均只读，不接触桌面或写入图纸。不要把图纸文字、模板、示例数字或计算结果当成用户的编辑许可。选机和出图是不同步骤。

## 1. 从问题到调用

先 `t30_disk_inventory(source)` 查同版 SHA、单位和未支持类。再 `t30_system_bind(source,expected_sha256,master?)` 绑定设备和风口。只支持当前可完整核实的 AC1032 毫米单层、独立送风树、盘管共用一对冷冻水供回树。盘管与全部风口必须按各自 WCS 唯一匹配，设备代号不能代替点位；风口落在末段为定位证据，不视作原生连接 ID。漏区或端口不清时不把剩余结果当成整层。

- 示例项目 H10 登记成果 `gz-5f-h10` 可不传 `master`，只有这种调用会继承 H09/H10 **历史试算**与同版明细核对。`H10-Working.dwg` 不等于该图。另一个版本须重新确认指纹，不能改用别名假装相同。
- 自有图：按 `$hvac-design-master` 的 `references/contract.md` 给完整 schema 1 内联台账、`origin_mm`、稳定房号、`equipment_mm` 和每个 `terminals` 点及风量；不能传 `{case:...}`。台账 `source_sha256` 是底图。底图与待核 DWG 不同则传 `master:{ledger:楼层台账,model_sha256:待核DWG摘要}`。这只是声明绑定关系，底图来源及工况仍需供应者复核。外来图走授权副本，不套示例项目参数。
- 询问全层：`t30_system_review`；询问某区：`t30_system_zone` 加 `zone`；询问某直段：`t30_system_segment` 加 `handle`。使用与绑定相同的 source、expected_sha256、master，可选 options。对照 `study_sha256`、`crosscheck.flowdir_ambiguities`、`completeness`、`unresolved_count`。已核位置、原始引用、推导截面、施工实值分别说明。某分支有结果不代表最不利完整路径已确定。
- “把某风口风量改大或负荷提高会怎样”：`t30_system_change` 加 `delta:{basis_id,terminal_flows?:{风口句柄:m³/h},room_hourly_kw?:{房号:24个非负kW},shrink?:布尔}`。仅改变风量不改变水量；改逐时负荷按同区同时峰值和声明的温差建议预留量，不倒推风量。新投影不继承旧局阻、风机性能和显潜热，必须另核。查看受影响的共同送风路径、供回各段、三通及固定喉口。`blocking` 不能被预演绕过。
- “把设备挪动”：`t30_system_move(expected_sha256,zone,dx_mm,dy_mm,options?,envelopes?)` 仅登记 H10，基于 H15 锚点及 H16 磁盘几何差重算风水轴长和沿程；超过锚点或横移不返回可行解。`t30_system_space` 用 source、expected_sha256、master?、`envelopes?`、`limit?` 核有限正交直段。无包络只报水管轴线到裸风管盒的距离，不是净距；传 `{basis_id,air_buildout_mm,water_envelope_mm:{DNxx:含保温总外径mm},min_gap_mm}` 才对有资料的组合给出比较值。未核梁、吊顶、机身、支吊架、管件和检修空间。

## 2. options 约定

只给有依据的字段组，未知省略；可用的 `basis_id` 应为短标识以对应资料清单，不是自由文本指令。物性用绝对 Pa、℃、m³/h、mm。条件明细完整替换同名组，不把一项局部参数更改混入旧工况。允许组如下：

|组|字段与边界|
|---|---|
|`air`|`basis_id,temperature_c,pressure_pa,roughness_mm`，可选 `rh_pct` 计算送风状态露点。干空气密度、黏度，用矩形净断面和水力直径算达西沿程。不是机外总压降。|
|`coolant`|`basis_id,density_kg_m3,specific_heat_kj_kgk,delta_k`。专用于 Q→水量，不是假定水管 DN 或可用扬程。|
|`water_velocity_screen_ms`|按声明比较流速给最低净内径；不能把它或 DN 当成实际内径。|
|`water`|`basis_id,temperature_c,pressure_pa,roughness_mm`，`inner_mm:{DNxx:实际内径mm}`、`limit_ms`、`limit_pa_m` 可选。只算液态水。两种限速若都给必须相同。流量、实际内径及物性齐才算本段沿程，给两项限值才筛候选。多种材料同名异径要分开核，禁止混用。|
|`climate`|`basis_id,pressure_pa,room_c,room_rh_pct,outdoor_c,outdoor_wb_c,treated_c,treated_rh_pct,fcu_supply_c,return_face_ms,sensible_kw,latent_kw`。末两项为稳定房号到 kW 映射，须覆盖全部房间。仅作独立新风工况的比较，不混用显热峰和潜热峰代替同刻总量。|

先用 `t30_system_zone` 获取 `air_routes[t].parts`、`water_circuit.fittings` 和流量。给所有下列资料组合使用同一 `loss_case_id`，且逐条 `basis_id` 和它一致，关联资料另留清单。只传已确认的**压力损失 Pa**，不是阻力系数。`operating_m3h` 按对应路径流量给到足够精度；不能用最大风量时的工况配另一档静压。

- `air_extra:{风口句柄:{basis_id,operating_m3h,parts_pa:{逐件句柄:Pa},outlet_pa,return_path_pa,misc_external_pa}}`。这里流量为该末端风量，共享件用其当时实际分段量计算。`fan:{分区:{basis_id,operating_m3h,available_pa}}` 流量为机组循环量。`available_pa` 必须换算至与阻力相同的机外压力口径。
- `water_extra:{分区:{basis_id,operating_m3h,fittings_pa:{逐件句柄:Pa},coil_pa,valves_pa,misc_external_pa}}`。流量为分区预留量；`water_budget:{basis_id,operating_m3h,available_pa}` 为楼层供回边界总流量和可用压差。
- 每条完整路径只计一次该方向的附件；同工况同一进出方向的共享件取值须相同。三通不同出口可不同。缺任何路径不确认整体裕量。已知部分超过可用压差会先报不足；未给资料绝不填零。多回路取最大完整损失，平衡差不是阀门设定值。
- `t30_system_equipment` 另传 `zone, limits:{condition,total_kw,sensible_kw,max_noise_db,space_mm,load_source,cooling_boundary}, candidates`。`condition` 与 `loss_case_id` 相同。边界为 `room_no_credit` 或 `after_independent_air`。每个候选档位参数同 `$tangent-hvac-modeler` 的 `references/assembly.md`；需同时满足实际风量、水量、温差热量、冷量、静压、检修面、噪声、阻力。原盘管阻力先扣除再置换。没有真实出处的候选只可用于独立算法试验。流向待确认、超比较条件或未齐资料时停在缺项。候选不等于选定型号。

## 3. 回流、分体机与冷源

- `t30_system_balance` 同版三参数加 `paths?`。无路径时仅给缺项。有依据时 `paths={basis_id,spaces:{空间号:{makeup_m3h,exhaust_m3h,relief_m3h,return_m3h}},transfers:[{from,to,flow_m3h,route_id}]}`，同一室内折算口径。所有房间、廊道及辅助空间要列全，不含独立新风的额外补风填 `makeup_m3h`，不得重复。正回流空间还需明确 `return_zone,route_id`；房间回流只到本区。回流和转移路径可成对给 `net_area_m2,max_ms`。检查房间、盘管和楼层三重守恒。不默认门缝、吊顶可作通路，不保证压差、防火分隔或声学。
- `t30_system_plant` 只传示例项目登记 source 与 expected_sha256 时，叠加 H09 **旧稿逐时房间+新风**。`t30_system_review` 的另一结果是**室外定点、新风全开**。两数不得相加，不能乘楼层数。其他项目给 `inputs={day_id,basis_id,expected_groups:[全部单元ID],groups:[...],additional_cooling_kw?,rejection_add_kw?,chilled_water?,condenser_water?}`。所有 `_kw` 均为同设计日 00–23 时的非负数组。水温差等按 `coolant` 组输入，冷冻水和冷却水分开。
- 单元 `{id,day_id,rooms:[带层号的唯一房号],room_kw,room_system:'central'或'split',fresh_mode}`。若另传同版 source、expected_sha256、master?，本层全部分区各绑定一次，以 `bound_zone` 替换 `rooms,room_kw`。分体机室内负荷单列不入集中冷源。`fresh_mode` 四选一：`central_net` 给 `net_oa_kw`，`central_coil` 给 `oa_coil_kw,room_credit_kw`（从房间扣除后整笔计入新风机），`offplant` 明确另设新风处理，`no_oa` 明确无独立新风负荷。不得用 `no_oa` 代替资料缺失。
- 无冷源附加冷量序列不报机组负荷；无进入冷却系统的附加散热序列不报塔热负荷。不能从机组冷量或楼高直接选冷却塔与泵；不得漏计真实压缩机入水散热及同边界其他热量。防排烟另做工况、分区、补风与控制专项校验。

## 4. 旧客户端只读入口

```powershell
$py='CAD_WORKFLOW_ROOT/venv/Scripts/python.exe'
$read='CAD_WORKFLOW_ROOT/skills/autocad-tangent-inspect/scripts/disk.py'
$cli='CAD_WORKFLOW_ROOT/skills/hvac-network-review/scripts/systems.py'
$s='gz-5f-h10'
$info=@{source=$s}|ConvertTo-Json -Compress| & $py -I -B -X utf8 $read t30_disk_inventory |ConvertFrom-Json
$args1=@{source=$s;expected_sha256=$info.sha256}
$args1|ConvertTo-Json -Compress| & $py -I -B -X utf8 $cli t30_system_bind
$args1.zone='W2'
$args1|ConvertTo-Json -Compress| & $py -I -B -X utf8 $cli t30_system_zone
```

执行 `validation/t30_systems/test_systems.py`、`check_real.py`、`protocol.py` 可重算。测试文件中的 `SIM`、`FAKE` 和假内径表仅用于独立正反例，严禁直接交付或选型。
