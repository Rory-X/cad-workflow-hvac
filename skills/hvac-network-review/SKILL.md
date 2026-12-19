---
name: hvac-network-review
description: 对暖通送风支路、风机盘管静压、逐时分区冷量、从 DWG 追溯的风水路径、回流及显式水网三通做初步复核。适用于风管渐缩、供回水遗漏、冷量峰值及露点或直管压降核对；不自动推定图面接管或消防合规。
---

# 暖通管网复核

- 一台设备服务多个办公室、多口同室、分风比例与温湿度、渐缩、设备出口、完整机外压损或压力口径，读[多室复核](references/multizone.md)。1.18 主连接可直接用 `t30_multizone_floor/control/plan/pressure/equipment`。按用户明确指定的风口改量时走 `$tangent-hvac-modeler` 的 `references/flow.md`；不能以房间总量替换单口意图。

- 移位越首锚、三端重布或查历史水管方向时，走 `$tangent-hvac-modeler` 的 `references/routing.md`。用 `t30_route_plan` 对照原长度与路径，新增弯头要另算局阻。`t30_route_direction` 区分改过的字段与待核箭头。

- 指定天正图纸与楼层台账、局部变更联算、冷源边界或跨房间回流时，读[系统联动输入及约束](references/systems.md)，从 `t30_disk_inventory`、`t30_system_bind` 开始。同版实值、历史假设和联动投影分别记录。

- 先读取 [输入契约与来源](references/inputs.md)。用 `autocad_hvac` 的 `check_airflow`、`read_v3`、`check_water`、`check_peak`、`check_air_state`；不可用时按 `CAD_WORKFLOW_ROOT\skills\autocad-hvac\references\routes.md` 走本地入口。
- 从上游向下游核对末端编号和需求，再从末端逆向求段风量。核实断面内尺寸与净空。支路损失取最不利完整路径，不能相加所有并联路径。共用定风量机组并不等于逐室独立调温。
- 水路图以端口、同一系统与真实三通为证；交叉投影、标高不明、立管省略或断开的分图先给候选连接，取证后才写入边表。普通图层名、块名和同坐标都不是充分证据。供回水按不同的有向边处理，不能用送风量确定水管直径。
- 输出分三类：输入证据和单位、计算与检查结果、尚待证实的对象/工况/节点。对静压不足或管网缺口给出位置，不用隐含参数把它改成“通过”。程序没有读取机组性能曲线，不批准施工或自动变更设备选型。
