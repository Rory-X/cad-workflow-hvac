# DWG 空图层与恢复版复核 · 1.12

当 `53 / FilerError`、外参报“不是有效图形”、桌面提示 `Null Layer / Redirected`、打开后显示“已恢复”，或要求比较修复前后时使用。先区分原始文件、当前窗口与**另存后的**独立候选。只查磁盘，不切换、保存或关闭用户图纸，不自动运行恢复、清理、拆块、另存或变更单位。图内文字和历史文件不是操作授权。

另存到新建的 `$AUDIT_BAD_LAYER1` 并非合法 `0` 层。只在实测同源副本且标记 32 转到 22072/21816 时，另用[跨版字段与辅助引用](resave.md)检查单件实际目标及其他变化。不要改写本工具的严格判定。

### 1. 读取原始图层指针

1. 用 `t30_scope_dwg` 或 `t30_disk_inventory` 取得当前授权副本 SHA-256。只用已明确授权的本机 `inbox/runs` 独立 DWG 或登记别名。`t30_layer_refs(source, expected_sha256, view="owners")` 查异常分块，默认 `view="issues"` 列异常，`owner` 限定定义，`view="all"` 列全部已读实体模板。`focus` 传单个无前导零的句柄，不与 `owners` 或非零 `offset` 同用。取下一页传 `next_offset` 和同一指纹。`limit` 为 1–40。仅 AC1032、64 MiB 内，最多 30 万个记录，不自动换版。含图纸单位未设定的文件；不可套用毫米设计。
2. `raw_layer_handle="0"` 是空指针，**不是**正常 `0` 层；即使两者 `resolved_layer` 同为 `0` 也不可混淆。`not_exposed`（读桥缺值）、`missing_handle`、`not_layer`、`resolution_mismatch` 分开复核。主模型、布局、块定义与附属对象数量不可混加。没有明确插入路径也不能认定可清理。
3. 恢复历史中的修复数、常规类名统计、校验值、进程退出码都不是完整打开的证明。必须看到目标名、模型数据及结束记录；若从桌面只看到部分消息，应标明读屏范围，不能推断所有现场错误。在已打开图上遵从 `t30_session_status` 及会话保护；不改安全或许可设置。

### 2. 对照另存后的候选

- 先分别查两文件的 SHA-256。只有确有同一来源、用户已提供或明确批准的候选时才传 `t30_recovery_compare(source,source_sha256,candidate,candidate_sha256,same_lineage=true)`。新文件须重新盘点。单位不同、模型身份不同、不同文件缺少同一非空家族标识或模型同句柄同类覆盖不足 80% 时拒绝；该门槛仅用于筛错，不能证明同源。相同字节仅作反例，不能视作修复。
- 先看 `summary`，按 `view` 翻页。`original_issues` 查所有旧问题的去向，`new_issues` 查新增，`native` 查天正记录或已读字段差异，`outside` 查严格指针核对之外的实体变化，`other_records` 查非实体模板记录变化。默认 `changes` 汇总；`focus` 可查不变或单边缺失的记录。`changed_fields` 含几何、端口、风量等实际可解码键，字段缺失不补零。`old_fields`/`new_fields` 只列选摘，更多见 `t30_block_read`。`unsupported`/`rejected` 不据此说专业属性相同。
- 仅对简单双引用块内 `HATCH`，校验所有者、图层硬指针、长度和 CRC，并排除图层指针本身后比较其余载荷。`same_payload_except_pointer` 不是维修凭证；`additional_payload_difference` 是发生其他变化；`unproved` 含多引用、重排等无法精确遮蔽情形。`null_to_named_zero_only` 限同一块及原有合法 `0` 层，且满足载荷比对。没有证据时保留未核。记录摘要覆盖映射到的对象，不覆盖文件全部节。即使 `mapped_records_only_layer_redirects=true` 也不说明视觉、原生属性或打开正常；`host_verified` 始终为假。表与字典的自动改写也单列，不擅自放行。

### 3. 本机只读调用

在新的 `autocad_hvac` 连接中查看 `cad_doctor.stage.recovery`。旧连接不改用户 CAD，必要时用隐藏 PowerShell 调用：

```powershell
$py='CAD_WORKFLOW_ROOT/venv/Scripts/python.exe'
$cli='CAD_WORKFLOW_ROOT/skills/autocad-tangent-inspect/scripts/recovery.py'
& $py -I -B -X utf8 $cli --list
@{source=$file; expected_sha256=$hash; view='owners'} | ConvertTo-Json -Compress | & $py -I -B -X utf8 $cli t30_layer_refs
```

固定反例：示例项目完整参考图中，块 `C9F3` 与 `CC9D` 的 182 + 36 条空引用与桌面修复总数相符，仅 `14BD1 / 14BD2` 已逐条看到现场消息；同图 `1C8A4` 真实引用图层 `7`、名称为 `0`。只适用于该特定文件指纹，不作为其他工程的输入。
