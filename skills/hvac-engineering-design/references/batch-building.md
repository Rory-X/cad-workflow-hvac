# G10｜异构全楼批处理与成套交付 (`t30_batch`)

本参考文档说明 `CAD_WORKFLOW_ROOT/tools/t30_batch/` 的全楼异构楼层批处理引擎、跨层对账、设备表去重与双轨交付边界。

## 1. 支持的五类异构楼层

| 楼层类型 (`kind`) | 处理内容 | 强制工程边界 |
|---|---|---|
| `standard_office` | 标准办公层 FCU + FAU、渐缩风管、CHW 支路与风/水分图目录 | 同室多风口负荷只计一次；严禁使用 `floor_peak_multiplier`；严禁混入 `split_ac` 房间（防止静默丢弃分体负荷） |
| `dining_split_1f` | 首层餐饮壁挂分体空调 + 集中办公/独立新风 | 分体机室内冷负荷单列 `split_hourly_kw`，严禁计入集中冷站；集中新风另计 |
| `b1_chiller_plant` | 地下冷源机房、CHWP/CWP、CHW/CW 立管总口、冷机附加冷量与散热 | CHW (7/12°C) 与 CW (32/37°C) 环路及立管严格分设，均须满足回水温度 > 供水温度 |
| `roof_cooling_tower` | 屋面冷却塔、冷却水立管接口、结构荷载与飘水采风间距核对 | 严禁接入冷冻水 CHW；未确认的结构荷载/采风间距强制汇总至双轨报告与未核清单 |
| `b1_smoke_control` | 地下车库与设备机房防排烟、补风及 280°C/70°C 阀门连锁 | **必须提供显式规范条款与机房用途依据**；**严禁从建筑消防示意图推定防烟分区**；机械补风/排烟比须 ≥ 50%（GB 51251 §4.5.2），除非提供经核定的自然补风开口豁免依据 |

## 2. 跨层对账、去重与失败隔离

- **跨层立管对账 (`reconcile_risers`)**：逐根立管核对介质唯一性（严禁 CHW/CW 混接）、源汇连续性与各层 `tap_off` 流量之和。
- **主设备表去重 (`deduplicate_equipment_schedule`)**：同一设备号同时出现在风管平面图与冷冻水管平面图（或共享底图）时仅计一台（`quantity=1`），并交叉比对各处型号/风量/冷量是否一致。
- **逐层失败隔离**：批处理前对每个楼层输入深拷贝并在独立异常边界内执行；任一楼层失败只记入 `isolated_failures`，绝不污染或中断其他有效楼层（除非显式设置 `strict_all_floors=true`）。
- **同版计算书与目录 (`calc_book_summary`, `sheet_package`)**：锁定同一 `calc_book_version`，按 24 小时逐时叠加输出整栋同时峰值与分体机单独峰值；正式目录按专业拆开风、水平面图，拒绝风/水合一平面图交付。

## 3. 软件回归 vs 示例项目实际设计完成度（双轨分离报告）

每次批处理均强制输出 `separation_report`，将以下两项彻底分开：
1. `software_batch_regression`：仅表明程序在解析异构楼层、失败隔离、立管平衡与设备去重方面的软件能力。
2. `SampleProject_real_design_completeness`：`graduation_design_complete=false`、`fire_review_passed=false`、`construction_ready=false`，并显式附带 `unresolved_input_checklist`（缺厂家曲线、05/14 设备房与净空待建筑结构核定、H10 W1/W2/E1 与 6 段流向待实核、B1 防排烟待消防审查、5F 等原生分图待建与重开）。

## 4. 只读 CLI 与 MCP 入口

```powershell
CAD_WORKFLOW_ROOT/venv/Scripts/python.exe -I -B -X utf8 CAD_WORKFLOW_ROOT/tools/t30_batch/reader.py --list
CAD_WORKFLOW_ROOT/venv/Scripts/python.exe -I -B -X utf8 CAD_WORKFLOW_ROOT/tools/t30_batch/reader.py --stdio
CAD_WORKFLOW_ROOT/venv/Scripts/python.exe -I -B -X utf8 CAD_WORKFLOW_ROOT/validation/t30_batch/test_batch.py
CAD_WORKFLOW_ROOT/venv/Scripts/python.exe -I -B -X utf8 CAD_WORKFLOW_ROOT/validation/t30_batch/protocol.py
```
