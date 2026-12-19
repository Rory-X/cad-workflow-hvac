# 输入契约与来源

`CAD_WORKFLOW_ROOT\cases` 中为合成或讨论样例。仅以用户给出的真实参数另建数据；无资料保留空值。计算与出图区分：检查不写图，出图仅建立新校样。

- `office.json` → `check_airflow(config)`：2–6 个房间，按气流依次分出支管，最后一个房间由末段直送。`flow_m3h` 为盘管支路送风量，`fresh_m3h` 是在盘管以外直接送入的新风，`exhaust_m3h` 为排出或其他转移出风量。若数据口径不同，不能相加。断面净高 mm，干管与支管目标上限 m/s，净宽候选 mm。依次求下游风量和最小宽度 `ceil(Q×10^6/(3600 v h))`，向上选档，复算风速。没有满足的宽度就停止。末段采用支管限速，不强求单调渐缩。
- 单台设备的 `available_pa` 与每房间 `path_pa` 要求同一工况、完整包含该路径的机外阻力，单位 Pa。三通、阀件、末端、回流等不可漏项，已计入设备内部的项目勿重复。任一缺值不出裕量。`read_v3(source)` 读取 V3 模板送风输入 `D6:D8`、`E6:F8`、`C11/E11/G11/I11`、`B21:K21` 和 `D24:I26`，不执行 Excel 宏，不把公式缓存当真实输入。
- `water.json` → `check_water(graph)`：已核实的单供单回树。每个节点有唯一 `id`，`type` 为 `supply_root`、`return_root`、`terminal`、`tee`、`junction`（二通接点）或 `valve`；`edges` 包含 `from`、`to`、`system`（`supply`/`return`），按水流方向定义。来源：[chzhou007/cad_skill](https://github.com/chzhou007/cad_skill/tree/19ac0f528096660158eae89c8be89323ad329d4b) 的 `junction_validation.py` 加本机连通性和方向校核。上游四模块在 `vendor\cad_skill\skills` 备查。只调用锁定的三通模块；不能把自动提取、完整回归或真实平面图拓扑当成已验证。环网、多源、复杂旁通另审。
- `peak.json` → `check_peak(zones)`：每区同一设计日 00–23 时 24 个非负 kW 值。先逐时叠加再取峰值，不重复计入新风或独立分体机，不把未知当零；只算输入条件下的峰值，不代替全楼热工计算。
- `state.json` → `check_air_state(...)`：`flow_m3h`、`width_mm`、`height_mm`、`length_m`、`roughness_mm`、`temperature_c`、绝对 `pressure_pa`、百分数 `rh_pct`。`python-hvac` 基于干空气物性估直风管沿程压降，`PsychroLib` 用 SI 制计算露点；二者均不作为示例项目气象取值依据。只能传纯数字，不调用符号表达式和未审查的外部脚本。
