# 楼层契约 v1

## 输入

从 `CAD_WORKFLOW_ROOT/cases/stage/floor-demo.json` 开始，或在 `master` 中只放 `{"case":"gz-5f-h10"}` / `{"case":"gz-5f-legacy"}`。登记版不能夹带覆盖字段。另做试算时，在授权的新目录复制 `CAD_WORKFLOW_ROOT/projects/SampleProject/stage-v1/master.json`、改版号，作为内联 JSON 对象传入。示例 demo 有意遗漏源图指纹，并设置 95−99=−4 Pa，不能直接打包。不是示例项目项目时不用登记别名。

|层级|必填|按证据添加|
|---|---|---|
|楼层|`schema:1, project, floor, revision, status, zones[]`；状态 `draft / prototype / review`|`source_sha256` 64 位小写；`origin_mm:[X,Y,Z]`。只支持毫米、同方向、同尺度的局部→WCS 平移|
|分区|`id, rooms[]`，每层 1–50 区，区内 1–6 个有序单元|`design_m3h` 循环送风、`main_ms, branch_ms, height_mm, widths_mm[]`、`equipment_mm`、`throat_mm:[宽,高]`；`water_dn` 整数、`allowance_m3h` 水量；`available_pa, rated_m3h, required_kw, available_kw`|
|房间|`id, flow_m3h`；同层不可重号|`area_m2, fresh_m3h, exhaust_m3h, path_pa, hourly_kw[24]`；`terminals:[{point_mm:[x,y,z],flow_m3h:…}]`。点风量合计须等于本室循环送风|

- 编号用字母、数字、常用汉字、下划线，可内含短横线和点，至多 40 字符。禁止存脚本或任意字段。数量未知就省略，不用 `null`、空串或假零；独立新风、排出量与逐时数据可为有依据的 0。循环量为正；停用房间另建排除表，记原因，不静默丢弃。
- `fresh_m3h` 只表示独立送入；混入设备的风量另作边界表。室负荷 0–23 点顺序，同一时区、日期和工况；少一室的曲线则整层峰值未知。水量不是风量，DN 不是实测内径。`segments` 为重算候选而非原生直管明细。
- 维护一份伴随表：`房号 | 用途 | 稳定位置/源图句柄 | 使用时段 | 归属 | 取值来源及日期 | 已确认人 | 待办`。设备拟占办公室的面积单列。源图换版、坐标轴旋转或标高基准变化时，重新配准，不能照搬旧句柄或局部坐标。

`missing_air_by_field` 按房号分别列出缺新风需求和缺排出/转移量的单元，已有新风试算不等于风管已绘。`room_air` 只按供冷单元列一次，不按散流器数量重复算新风。`layout_inputs_complete=true` 或 `missing_for_layout=[]` 只表示计划有定位数据，不能替代 `missing`、`issues`、设备证据或专业批准；`engineering_clearance` 始终为 false。

## 修改传播

|变化|至少重查|
|---|---|
|房号拆并、用途、面积、时段|冷热湿与人员新风，独立系统扣除，房间与区峰值，设备归属|
|末端顺序、风量或接管|节点守恒、各段风速和断面、最远与最不利路径、噪声、设备静压、风口表及图上标注|
|盘管型号、冷热水工况或独立新风机接入|接口位置、供回流向、支干流量与管径、阀件、泵、凝水坡度及设备表|
|建筑换版、设备房/竖井迁移|失效坐标、穿墙、防火、净空、检修，图层状态、图册页及清单|

示例项目回归例：同 16 个供冷单元，旧稿 6 区 14,800，H10 7 区 15,200 m³/h。`FCU-5F-02` 拆为 C1/C3；`FCU-5F-01` 对应 W2，2,800→2,950 m³/h、DN25→DN32。旧稿面积与 H10 不同，不用舍入掩盖变化。H10 是可复核原型，不自动成为后续正式计算稿。
