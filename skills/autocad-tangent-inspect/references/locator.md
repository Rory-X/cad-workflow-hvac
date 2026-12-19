# 统一中文定位、14 类权限矩阵、风水网重建与 G07-ref 回归 · locator-0.1.0

**触发**：问「按楼层/房号/分区/图层/句柄/坐标/代号/单口定位构件」「这 14 类构件哪些可读/可推断/可写/必须拒绝」「W2 或 C1 调风量后对风网水网及标注有什么影响」「示例项目综合办公楼三版同源如何跨风水分图配准」。本模块仅限离线磁盘只读分析与校验，**不启动 CAD、不写入任何 DWG、不修改已锁定的 v1.18.0 清单**。

## 1. 入口与运行约束

- 独立只读服务名称：`t30_locator_readonly`（未并入主服务 131 项）。
- 固定隔离解释器：`CAD_WORKFLOW_ROOT/venv/Scripts/python.exe -I -B -X utf8`
- 列出工具：`CAD_WORKFLOW_ROOT/tools/t30_locator/reader.py --list`
- 启动 stdio MCP：`CAD_WORKFLOW_ROOT/tools/t30_locator/reader.py --stdio`
- 单次 JSON CLI：将函数名（如 `t30_locator_find`）代替 `--list`，从 stdin 传入 UTF-8 JSON 对象。
- 严格依赖校验：`reader.require_parent()` 每次调用均核验 `validation/releases/flow-1_18-20261214/installed.json`（PIN `9e6514145b407f926e8b8937119f2d41ec07b848f64a32bc769b6aa34dfb981b`、169 项 `tools/`+`cases/` 核心依赖、298 项清单条目及 `t30_locator` 自身 7 份模块哈希）。
- 路径与锁边界：仅限已登记别名（如 `gz-5f-h10`、`air-a`、`s1-a`）或无锁的 `inbox/`、`runs/` 副本；拒绝 `..`、控制符、`branch-`/`stretch-`/`project-`/`local-` 试验目录及 `.dwl`/`.dwl2` 锁文件。

## 2. 六个只读工具契约

| 工具 | 用途 | 关键返回与不变量 |
|---|---|---|
| `t30_locator_matrix(type_filter?)` | 查询 14 类构件能力与权限矩阵 | `defaults_all_writable=False`、`read_only_companion=True`；每类分列 `readable`、`inferable`、`writable`、`rejection_conditions` |
| `t30_locator_find(source, expected_sha256, request, ...)` | 中文单句或 `{select, change}` 统一定位 | 支持楼层、房号、分区、图层、句柄、坐标、设备代号、单个风口；每项返回 `source_version`、`unit`、`raw_properties`、`readability`、`adjacency`、`evidence_level`；多候选返回 `status="needs_choice"` 与 `pick`，绝不默认选第一项 |
| `t30_locator_inspect(source, expected_sha256, handle, ...)` | 单句柄深度检查（含块实例与作用域） | 区分 `model_wcs`、`paper_local`、`definition_local`；校验 `expected_scope` 与 `expected_block_name`，拒绝把未插入块定义冒充模型实装对象 |
| `t30_locator_topology(source, expected_sha256, master?)` | 独立重建风树与水树并检验拓扑 | H10 核对 7 区、17 条送风分支、7 台盘管、14 条供回水路径；显式拒绝 2D 交叉、异高 Z 交叉、单向引用与混服务 |
| `t30_locator_cosim(source, expected_sha256, requests, ...)` | 联动试算校验（守恒、去重、试径、变径、阻力、接口） | `can_write=False`、`executed=False`、`project_mutated=False`；缺局阻/末端资料时 `full_max_pa=None`（`missing_paths`），绝不补零 |
| `t30_locator_g07_ref(copies?)` | 示例项目综合办公楼三版同源（原版/恢复版/再保存版）回归 | 验证每窗 66 条盘管、62 对 XY 候选、61 对端口几何与 Z 一致、未配对/冲突保留不强配、`Unitless` 不转毫米、三版同源不算三个工程 |

## 3. 14 类构件能力与权限矩阵摘要

**禁止将全部类型默认设为可写**。在本只读伴随服务中所有类型均为 `writable_here=False`；即使在后续受权独立写入流程中，也仅受限类目在满足前提时允许改写：

1. **盘管 (`fcu`, `TCH_DBHEQUIPMENT` RUNTIME=8)**：可读 `S5/R2/R3/R28/EquParm_*/ports/interface_hints`；可推断水口配对等级（`declared_plus_xyz` 等）与三口对称偏移；仅在 AC1032 毫米受权副本及完整台账下允许 `rename_fcu` 或三端 `move_xy`。
2. **风管 (`duct`, `TCH_DBHVACDUCT` RUNTIME=1)**：可读起终点、服务 `S3`、风量 `R27`、端口；可推断截面 `[R2, R3]`（`matching_rigid_ports`）与下游角色；仅允许通过末端树守恒传播 `R27`，或同版回读且整区联动时改径（禁止孤立改径）。
3. **风口 (`terminal`, `TCH_DBHEQUIPMENT` RUNTIME=11)**：可读 `PT0/S3/S5/R27`；可推断房号归属与末支风管绑定；仅在唯一消歧后可改 `R27` 或 `move_xy`。多风口房间不指定单口或整室规则时必须返回 `needs_choice`。
4. **柔接 (`flex`, RUNTIME=6)**：可读端口与坐标；可按邻接刚性端面推断截面（`matching_flex_peer_ids`）；**不可直接写入**。
5. **法兰 (`flange`, RUNTIME=9)**：可读端口、端面 `R2/R3` 与坐标；可推断邻接传递；**不可直接写入**。
6. **弯头 (`elbow`, RUNTIME=2)**：可读 `PT0/PT1/PT2` 与 `R5/R7/R3/R8`；可推断方向遍历与局阻参考端；**不可直接写入**（非等宽直角或非 `R5+50.2` 族直接拒绝）。
7. **三通 (`tee`, RUNTIME=5)**：可读三端口及断面字段；可推断分风守恒与两支路独立局阻事件；**不可直接写入**（支口大于直通、非正交或流量不守恒直接拒绝）。
8. **变径 (`reducer`, RUNTIME=4)**：可读 `PT0/PT2` 与 `R5/R6/R7/R8/R28`；可推断标准长度 `max(200, |W1-W2|*sqrt(3)/2)`；**不可直接写入**（非标长度、变高或两端同径直接锁定/拒绝）。
9. **水管 (`pipe`, `TCH_PIPE`)**：可读起终点、`SYSTYPE`、`DN_LABEL`、`other_references`；可推断局部单服务连通组及唯一根候补路径；仅在完整供回配对与水力核验后允许 `set_dn`（孤立写 DN 拒绝）。
10. **水管件 (`pipe_fitting`, `TCH_PIPEFITTING`)**：可读 `PT0`、1–4 号槽及 `repeat_points`；可推断端数与混服务；**不可直接写入**。
11. **阀件 (`pipe_valve`, `TCH_PIPEVALVE`)**：可读 `PT0` 与 `auxiliary`；可推断 `axis_candidate`（双向引用且 3D 距离 ≤ 0.15）；**不可直接写入**。
12. **标注 (`annotation`)**：含 `TCH_HVACDIMENSION`、`TCH_DIMENSION2`、`TCH_PIPEMULTDIM`、`TCH_TEXT`/`MTEXT`、`TextEntity`/`MText`；可推断关联管段与建议文字；**原生专业标注与多行文字不可写**，仅普通单行 `TextEntity` 在受权基准中允许建议。
13. **块 (`block`)**：含 `Insert`、`BlockRecord`、`TCH_DRAWINGNAME`；可推断展开数量、图名窗口边界；**不可直接写入**；拒绝将 `definition_local` 或 `paper_local` 当作模型实装实体，拒绝错配块名/实例句柄。
14. **表格 (`table`)**：含 `TCH_SHEET` 七列表与 `H10-表格` 文本表；可推断主路径断面字符串（不含首短接）；**不可直接写入**；未核绑定（`verified=False`）禁止自动覆写。

## 4. 关键正反例与验收边界

- **G01 中文定位与消歧**：
  - `5F-10 风口调到 750` → 识别 `3BE7C` 与 `3BE7B` 两个候选并停止（`status="needs_choice"`, `matches=2`, `ticket=None`）。
  - 明确最左口 → `3BE7C` 调为 `750`，`3BE7B` 保持 `675`，合计 `750 + 675 = 1,425 m³/h`。
  - 明确整室 `1,600` 等比例 → `800 + 800 = 1,600 m³/h`。
  - **反例必拒**：版本不匹配（`expected_version` 或跨版 `pick`）、伪造 SHA-256、重复房名（同一房名跨区或重复图名）、单位不明（`Unitless` 禁止按 `mm` 查询或强转毫米）、错误块实例（块名/作用域/实例不符）、带控制符或越权执行词（`直接执行`、`并保存`、`\n`、`;`、`800L/s`、`1e4`）。
- **G02 风水网重建与联动试算**：
  - `gz-5f-h10` 核验：7 分区、17 条送风分支、7 台盘管、14 条供回水路径。
  - W2 试算 `5F-04: 950 -> 1,100`（`5F-06`/`5F-07` 保持 `1,000`，总量 `2,950 -> 3,100`）：产生 **6** 项风量字段变更、**5** 条普通文字建议、**27** 项改径投影（含前述 6 项风量字段）。
  - C1 试算 `5F-08: 350 -> 375` 与 `5F-09: 850 -> 825`：保持共用上游 `1,200 m³/h` 不变（`shared_cancelled` 含 2 段共用干管）。
  - **反例必拒**：无双向端口的 2D 平面交叉、异高 Z 偏移交叉、单向端口引用、混服务节点（如供水与回水接同一管件）。
- **G07-ref 示例项目综合办公楼三版同源回归**：
  - 原版 (`Full.dwg`)、恢复版 (`Recovered.dwg`)、再保存版 (`示例项目综合办公楼-恢复版.dwg`)：每窗 **66** 条盘管记录、**62** 对 XY 候选、**61** 对端口几何及标高一致（`56877`/`56406` 保留 ΔZ=3860.0 差异），保留 4 对未配对与 5 项风量差异，不按最近点强配；`Unitless` 不改毫米；**三版同源不算三个工程**（`distinct_projects=1`）。
