# G09｜可追溯暖通设计复算与设备边界 (`t30_design`)

本参考文档说明 `CAD_WORKFLOW_ROOT/tools/t30_design/` 提供的 12 类可追溯暖通复算器及示例项目 5F H10 专项只读核查入口。所有工具均严格只读（`can_write=false`, `engineering_clearance=false`），输出包含 `formula`、`input_source`、`units`、`tolerance`、`missing`、`issues` 与 `result_sha256`。

## 1. 十二类复算边界与禁令

| 序号 | 类别 (`G09_CATEGORIES`) | 入口工具 | 核心公式/引擎 | 缺项处理与工程禁令 |
|---|---|---|---|---|
| 1 | `hourly_cooling_load` | `t30_design_hourly_load` | 24h 逐时叠加、新风拆分、分体剔除、冷机/塔散热量 | **严禁用单层峰值乘楼层数**；同室多风口负荷只计一次；缺 `additional_cooling_kw` / `rejection_add_kw` 标 `pending_missing_data` |
| 2 | `airflow_psychrometrics` | `t30_design_psychrometrics` | `python-hvac` (`HumidAir`) + `PsychroLib` SI + `CoolProp`；精确焓差分解 `Q_sens + Q_lat == Q_tot` | 缺大气压或第二湿度参数标待核；拒绝同时传 `rh_pct` 与 `wet_bulb_c` 的过约束输入 |
| 3 | `duct_full_path_loss` | `t30_design_duct_loss` | `python-hvac` `Duct` 沿程 + 局部阻力系数 `K*ρv²/2` | 共用直段在各自路径计一次，并联取最大值；缺局阻或末端压降不填零 |
| 4 | `esp_check` | `t30_design_esp_check` | `Margin = Available_ESP(同风量同口径) - max(完整路径)` | 仅接受 `external_total_loss_equivalent`；缺 `equipment_airflow_m3h`、异风量或路径不全不出裕量 |
| 5 | `noise_check` | `t30_design_noise_check` | `L_total = 10*log10(Σ10^(L_i_net/10))` | 缺厂家声压级或消声依据标待核，不填零 |
| 6 | `equipment_screening` | `t30_design_equipment_screen` | 同工况点位风量、水量、静压、冷量、噪声与空间包络筛查 | 缺厂家曲线或未显式 `curve_verified=true` 即标 `pending_manufacturer_curves`，拒绝 `sensible_kw > total_kw`，`selected` 恒为空 |
| 7 | `hydronic_flow_balance` | `t30_design_hydronics` | `V = 3600*Q/(ρ*cp*ΔT)`，Darcy-Colebrook，环路不平衡率 | **严禁以 DN 代替实际内径 `inner_mm`**；**严禁混用 CHW(≤20°C) 与 CW(≥15°C)**；交叉校验支路冷量与段流量 |
| 8 | `return_exhaust_path` | `t30_design_air_balance` | 房间/机组/整层风量三重守恒 + 开口面风速 `Q/(3600*A_net)` | **严禁未经净面积与防火分隔核实而默认吊顶或门缝回风** |
| 9 | `condensate_sizing` | `t30_design_condensate` | GB 50736 冷量/凝结水量双口径最小管径、坡度 `>=1%`、水封 `|P_fan|/9.807 + 50 mm` | 缺坡度、保温厚度、排水去向或水封高度标待核；仅给凝结水量时同样强制校核最小管径 |
| 10 | `valve_selection` | `t30_design_valves` | `ΔP_v = 1e5*SG*(Q/Kv)²`，阀权度 `a = ΔP_v/(ΔP_v+ΔP_b)` | 缺 `Kv`/`ΔP` 或被控支路阻力标待核；防火阀 70°C / 排烟阀 280°C |
| 11 | `ceiling_clearance` | `t30_design_ceiling_clearance` | `Avail = 层高 - 梁高 - 吊顶高` vs 含保温与支吊架叠高 | 缺梁高或保温参数标待核，不以裸风管代替实际净空 |
| 12 | `maintenance_access` | `t30_design_maintenance_access` | 机身 + 抽管/检修预留 `<=` 可用空间，检修口与排水隔声确认 | 缺检修口、排水或隔声确认标待核 |

## 2. 示例项目 5F H10 专项复核 (`t30_design_h10_audit`)

针对登记底图 `gz-5f-h10` (`9597cc140e62a31fab24e6db2f7f1e6581f6fea794b77219dc125f9af291b397`) 强制核对三项高风险边界：

1. **W1 共控边界**：W1 单台盘管共控 `5F-01`、`5F-02`、`5F-03`（3,250 m³/h），在 H09/H10 外包边界下存在固定分风比例冲突时段（`[10, 11, 12]` 时，`any_fixed_split_excluded=true`）。
2. **W1 / W2 / E1 短接风险**：三区借用 `FP-204` 样件 `1300×120 mm` 喉口时，试算风速分别为 `5.787`、`5.253`、`5.075 m/s`（均超 `5.0 m/s` 比较限值），且缺少厂家静压与短接过渡局部阻力依据。
3. **6 段争议水管流向**：`3BFE0`、`3BFE4`、`3BFEE`、`3BFF1`、`3C006`、`3C009`（分属 W2/E1/E2 供回水）在历史重开 `FLOWDIR` 与磁盘端点顺序之间存在相反记录，必须双套并存标待实核，**严禁凭端点坐标顺序或包围盒反改 `FLOWDIR`**。

## 3. 只读 CLI 与 MCP 入口

```powershell
CAD_WORKFLOW_ROOT/venv/Scripts/python.exe -I -B -X utf8 CAD_WORKFLOW_ROOT/tools/t30_design/reader.py --list
CAD_WORKFLOW_ROOT/venv/Scripts/python.exe -I -B -X utf8 CAD_WORKFLOW_ROOT/tools/t30_design/reader.py --stdio
CAD_WORKFLOW_ROOT/venv/Scripts/python.exe -I -B -X utf8 CAD_WORKFLOW_ROOT/validation/t30_design/test_design.py
CAD_WORKFLOW_ROOT/venv/Scripts/python.exe -I -B -X utf8 CAD_WORKFLOW_ROOT/validation/t30_design/protocol.py
```
