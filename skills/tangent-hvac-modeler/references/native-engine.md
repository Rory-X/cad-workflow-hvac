# 天正原生自动化引擎与三模执行内核 (`t30_native`)

**版本 `1.0.0` · 覆盖能力 G03、G04、G05、G06、G08 及 H13 只读重查 · 严格三模分离：`real_live_t30_com`（真机 AutoCAD 2024 + 天正 T30 COM/LISP/ARX + Coordinator CUA 协同）、`mock_com_test`（Mock COM 离线契约回归）与 `simulated_host`（高保真离线算法/故障回归）。**

> [!IMPORTANT]
> **真机执行、两阶段分离、许可门禁与三模分离边界（Wave 5 硬化后）**：
> - **严格三模分离与交付防伪**：`simulated_host` 与 `mock_com_test` 永远只返回 `status="simulated_test_passed"` / `"mock_com_test_passed"`、`verified_output=False`、`live_cad_verified=False`、`deliverable_eligible=False`、`test_passed=True`。正式交付必须强制调用 `ledger.validate_formal_deliverable(receipt, dwg_path, job_dir=job_dir)`（`job_dir` 不可为空）：除核验 `execution_mode="real_live_t30_com"`、`mock_com_harness=False`、`source_sha256 != result_sha256`、`is_binary_ac1032_dwg(dwg_path)`（首部 6..10 字节严格 5 个 `\x00` 且 `>= 1024 B`）、外部许可依据与完整 7 阶段计时外，还全量重算并核对 `job_dir` 内 10 件磁盘证据（`receipt`/`attempt`/`consumed`/`issued_challenge`/`reopened`/`plan`/`baseline`/`review`/`manifest`/`base_copy`）、要求 `reopened.json` 非空且 `broken_air_links == []`、原样重放 `verify_selection_contract`（并与回执 `selection_audit` 严格相等）、按操作类型重放重开零漂移（`live_modification` 含普通文字）或分图 117 件水图双向语义映射与零源句柄复用；`execute_live_t30_transaction` 在 `real_live_t30_com` 落盘 `receipt.json` 后即刻自检，失败则隔离重命名为 `rejected_receipt.json` 并阻断。
> - **严格两阶段分离、策略矩阵与保存前校验**：`executor.prepare_execution`、`guard.ExecutionGate.stage_plan`、`authorize_zero_doc_session` 与 `execute_authorized` 均强制严格布尔确认（拒绝 `"false"` / `1` 等真值绕过），未获 `CONFIRM_PREPARE` + `user_prepare_confirm is True` 绝不创建 `job_dir`。Phase 2a `issue_challenge` 通过 `xb` 独占创建 `issued_challenge.json`（单次签发、禁止覆盖，绑定 `str(job_dir.resolve())`、`nonce` 与 TTL），`consume_single_shot` 逐字段与重算 `challenge_sha256` 严格比对。重复提交在 `host_verify` 之前检测已有状态标记并追加 `replay_rejections.jsonl` 后拒绝，不污染已完成任务的 `failure.json`。`execute_live_t30_transaction` 绑定 `plan["op"]` 冻结策略矩阵（`reopen_path_fn` 仅限分图、`check_untargeted_unchanged=False` 仅限分图与新建、`allow_new_entities=True` 仅限新建与非轴向重接），并在 `save_and_confirm` **之前**执行范围/上限校验与保存前零漂移核验；`generator.execute_live_generation` 受会话内部令牌保护；全部 6 个旧单次串联包装器永久 **fail-closed (`PermissionError`)**。
> - **六态许可兼容性与五维正交状态区分（Wave 7 升级）**：`live_bridge.assess_license_gate` 明确区分 6 类许可状态（`valid_official_trial`、`valid_commercial`、`valid_educational`、`expired`、`unlicensed`、`unknown_unverified`）。「`未注册版`」在简中 AutoCAD 2024 官方试用期也会出现，不再孤立误判为 `unlicensed`；仅当非商业评估用途、用户确认、`license_manager_confirmed=True`、有效试用标注、`remaining_days > 0`、`licensing_service_running=True` 与不少于 8 字符依据全部成立且无硬过期/硬未激活信号时判为 `valid_official_trial`；缺乏佐证的「`未注册版`」与无确认的干净标题仍 fail-closed 阻断写入。`live_bridge.assess_runtime_dimensions` 同时显式拆分 **软件许可状态**、**文档打开模式（`ReadOnly=True` 不代表试用途限只读）**、**文件系统可写性**、**天正组件状态** 与 **任务用户授权范围**，绝不混为一谈。
> - **范围冻结与互斥授权**：`split_sheets.validate_split_sheet_scope` 冻结完整有序的 `remove_handles`、`retain_handles`、`protected_handles`（硬锁定 H10 全部 128 件受保护对象 `H10_REQUIRED_PROTECTED_HANDLES` = 7 台盘管 + 121 件五层轴网，拒绝替换任一盘管或轴网句柄）、种子坐标、打印参数、水图 117 件完整重开计数及 117 件 `expected_reopen_entities`（`TCH_PIPEFITTING` 不带虚构 `systype`，`_load_SampleProject_5f_baseline` 应用经磁盘与实机 COM 双重核实的 14 件 `H10_WATER_FITTING_DISK_LIVE_LAYER_CORRECTIONS` 纠正历史 `st['water']` 的 `PIPE/VPIPE` 互换偏差，与真实回读字段 117/117 对齐，并在单图 `_verify_reopen_water` 中同步执行 117 件 1:1 双向语义匹配与零源句柄复用检查）；后 WBLOCK/新导入重开阶段由 `live_bridge.scan_inert_reset_handle` 动态选取非 `TCH_*` 惰性底图句柄复位（绝不复用 H10 源图旧句柄 `1308A`），并支持逐图 `stage_live_split_sheet` / `execute_staged_split_sheet` 与 `water_auth_factory` 现签水图挑战。`modifier.validate_authorized_scopes` 强制 `flow_only` / `flow` / `resize` / `tag` / `text` / `schedule` 显式授权且绝不互相隐含（`flow_only` 仅允许 `fields.R27` 且排他）。
> - **严格重开零漂移与成员选集验收**：`execute_live_t30_transaction` 默认读回接入 `live_bridge.scan_ordinary_texts` 并在 `live_modification` 自动强制 `require_texts=True`（缺失 `texts` 字典即阻断）；`ledger._verify_live_reopen_integrity` 验证非目标 `air`/`water`/`texts` 零漂移、零未授权增删及目标句柄其余未授权字段零偏移；`ledger._semantic_entity_matches` 对所有声明属性强制存在且匹配（无 `None` 宽容跳过）；`ledger.verify_selection_contract` 强制多分区 `semantic_mapping` 返回按区拆分的 `zones` 字典并核验顶层 `selected` 与整型 `union_count` 严格一致；G04 新建与 G06 轴向重接/微缝修复均附带结构化自定义重开核验回执。
> - 严禁触碰或关闭活动只读 `acad.exe` PID `-1` 中打开的 `sample-floor.dwg`；严禁复用已封存的 H14 (`retired-job-a`) 与 H15 (`retired-job-b`) 票据。

## 1. 模块清单与职责

| 模块 | 能力 | 职责 |
|---|---|---|
| `tools/t30_native/model.py` | 基础模型 | 真实天正原生类映射 (`TCH_DBHVACDUCT`、`TCH_DBHEQUIPMENT`、`TCH_DBHFITTING`、`TCH_PIPE`、`TCH_PIPEFITTING`、`TCH_HVACDIMENSION`/`TDbHvacDimension`、`TCH_PIPEMULTDIM`、`TCH_SHEET`/`TDbSheet`、`TextEntity`)、安全路径检查 (`check_safe_path` + `ALLOWED_READ_ROOTS`)、真二进制 DWG 头检验 (`is_binary_ac1032_dwg`)、规范指纹与 `SimHost`/`SimDocument` |
| `tools/t30_native/live_bridge.py` | 真机 COM 桥 | AutoCAD 2024 + `THvac30V1` + 5 核心 ARX + `ThvacUserData.ini` 连接、**六态许可兼容性与五维状态区分** (`check_caption_negative_signals` / `assess_license_gate` / `assess_runtime_dimensions` / `connect_live_t30` / `probe_live_t30`)、零文档隔离副本生命周期、受护 `PostCommand` LISP（含完整局部变量与 `DONE` 哨兵）、原生风/水/轴网扫描、`RCOV` 结构化回执校验、`XTXZ "F"`/`XTXZ "S" "S"`（禁止 `reset_handle` 残留）、zh-CN `_.-PLOT` A1 1:150 单页 PDF 及依赖有序 COM 属性写入器 |
| `tools/t30_native/live_reader.py` | 活动图只读 | 受控活动图纸只读 COM 读取桥（`inspect_active_document_state`、`read_active_handles` 限 64 句柄、`scan_active_hvac_summary` `O(N)` `_NewEnum` 遍历 + 末端风口 `0.0 mm` 垂距投影），严格零写入且每步强制 `pre_stamp == post_stamp` 核验 |
| `tools/t30_native/cua_guard.py` | CUA 协同 | Coordinator 专用 `cua-driver_desktop` 协同契约（`background` 优先 + 必做 `end_session` 清理）：运行前弹窗检测、`ThvacUserData.ini` 预设核对、异常弹窗截图即停协议、视觉辅助边界（绝不替代原生属性与 `XTXZ`） |
| `tools/t30_native/guard.py` | G03 | 双快照宿主身份核验（权限读取失败时 **fail-closed 拒绝**）、防重解析点/防硬链接检查 (`check_regular_file`)、清单全文件 SHA-256 核验、冻结计划重载核验 (`ExecutionGate.load_verified_staged_plan`，校验 `plan_sha256`、`review_sha256` 与实时 `source_path` 磁盘指纹)、零文档独占锁 `ZeroDocLock`、严格两阶段单次幂等执行门禁 `ExecutionGate`（校验挑战键集合、TTL 上限与防重放）与独立基准恢复 |
| `tools/t30_native/ledger.py` | G03 | 7 阶段独立计时账本、`fsync` 日志、严格成员选集契约 (`verify_selection_contract`)、正式交付防伪验收 (`validate_formal_deliverable`)、三模分离事务执行器 (`execute_controlled_transaction` -> `simulated_host`；`execute_live_t30_transaction` -> `mock_com_test` / `real_live_t30_com`) 与 6 类故障注入套件 |
| `tools/t30_native/generator.py` | G04 | 结构化 JSON → 天正原生网络编译器、已验证命令构建器（仅限 `FGHZ`/`SGGX`/`SBLG`/`RCOV`/`XTXZ`/`vla-copy`）及两阶段真机入口 (`stage_live_generation` → `execute_staged_generation`) |
| `tools/t30_native/modifier.py` | G05 | H13 四份归档只读重查 (`reaudit_h13`)、授权范围互斥校验 (`validate_authorized_scopes`)、改量/改截面/改代号/组合联动更新、未确认绑定批量替换拒绝、两阶段真机入口 (`stage_live_modification` → `execute_staged_modification`) 及永久封禁的旧 `execute_live_modification` |
| `tools/t30_native/reconnect.py` | G06 | 4 类两阶段真机适配器（`stage_live_{reconnect,non_axial_reconnect,splice_merge,gap_repair}` → `execute_staged_*`，旧 4 个 `execute_live_*` 单次入口永久 fail-closed）以及完整 `SimHost` 离线规划与重开验证 |
| `tools/t30_native/split_sheets.py` | G08 | 示例项目五层独立风图 (`N-5F-A-01-五层风管平面图.dwg`) 与水图 (`N-5F-W-01-五层冷冻水管平面图.dwg`) + A1 横式 1:150 单页 PDF；完整句柄与受保护集合冻结校验 (`validate_split_sheet_scope`)、两阶段真机入口 (`stage_live_split_sheets` → `execute_staged_split_sheets`，旧 `execute_live_split_sheets` 永久 fail-closed)，强制 `_.-WBLOCK` + 新图独立句柄导入 + 分区 1:1 语义映射选集与跨图一致性核验 |
| `tools/t30_native/reader.py` | 只读入口 | 14 个只读工具，强制 `-I -B -X utf8`、v1.18.0 清单、12 模块 SHA-256 自锁（零 `__pycache__`）、严格 `CAD_WORKFLOW_ROOT/{runs,inbox,deliverables/AG-HVAC-progress}` 读盘路径白名单；4 项活动 CAD 探测/读图接口默认不附着 COM 进程 (`allow_com_attach=False`) |
| `tools/t30_native/executor.py` | 三模门禁 | 严格两阶段显式授权执行器（`prepare_execution` 无默认确认 → `authorize_zero_doc_session` 校验冻结计划/外部许可/零文档 PID → `execute_authorized` 分离三模执行） |

## 2. 只读运行与离线回归测试入口（默认完全离线，零 CAD 接触、零 `runs/` 写入）

必须使用固定隔离 Python 解释器：

```powershell
$py = "CAD_WORKFLOW_ROOT/venv/Scripts/python.exe"
& $py -I -B -X utf8 CAD_WORKFLOW_ROOT/tools/t30_native/reader.py --list
& $py -I -B -X utf8 CAD_WORKFLOW_ROOT/validation/t30_native/test_faults.py
& $py -I -B -X utf8 CAD_WORKFLOW_ROOT/validation/t30_native/test_native.py
& $py -I -B -X utf8 CAD_WORKFLOW_ROOT/validation/t30_native/test_wave5_audit.py
& $py -I -B -X utf8 CAD_WORKFLOW_ROOT/validation/t30_native/test_wave7_trial_and_live.py
& $py -I -B -X utf8 CAD_WORKFLOW_ROOT/validation/t30_native/protocol.py
# 仅在用户明确允许只读探测本机运行中 AutoCAD 2024 时（绝不触碰已开图纸），才可附加 --live-probe：
# & $py -I -B -X utf8 CAD_WORKFLOW_ROOT/validation/t30_native/test_native.py --live-probe
# & $py -I -B -X utf8 CAD_WORKFLOW_ROOT/validation/t30_native/protocol.py --live-probe
```
