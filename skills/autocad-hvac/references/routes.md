# 本地入口与分派

默认使用 `autocad_hvac`。以下为 PowerShell 参数示例，需遵守任务所在环境的非交互隐藏窗口规则。启动器读 `CAD_WORKFLOW_ROOT` 内脚本，不要求当前目录，也不依赖全局 Python 包。

```powershell
$py=$env:CAD_WORKFLOW_PYTHON
$app=Join-Path $env:CAD_WORKFLOW_ROOT 'tools/workflow.py'
& $py -I -B -X utf8 $app versions
& $py -I -B -X utf8 $app doctor
& $py -I -B -X utf8 $app search '风管 水力' --section 天正命令
& $py -I -B -X utf8 $app inspect SampleProject --layer 通风空调系统 --find 办公室
& $py -I -B -X utf8 $app inspect 'sample:风管防排烟.dwg' --layer 'DUCT-防排烟管'
& $py -I -B -X utf8 $app v3 SampleProject
& $py -I -B -X utf8 $app air CAD_WORKFLOW_ROOT\cases\office.json
& $py -I -B -X utf8 $app water CAD_WORKFLOW_ROOT\cases\water.json
& $py -I -B -X utf8 $app peak CAD_WORKFLOW_ROOT\cases\peak.json
& $py -I -B -X utf8 $app state CAD_WORKFLOW_ROOT\cases\state.json
```

原生交付按[版本与验收说明](../../../versioning/native-dwg.md)在项目授权后使用 `deliver`，独立包位于授权输出子树内。源图的代际不明时只出未验证候选。

仅在项目授权有效且用户要求普通校样时调用`& $py -I -B -X utf8 $app sheet CAD_WORKFLOW_ROOT\cases\office.json`。完整示例项目示例：`& $py -I -B -X utf8 $app SampleProject`。普通校样位于新建的 `runs\日期时间-短标识`。仅需计算时不要调用这两个命令。自行输入采用 `inbox` 下新文件，JSON 不支持任意程序、CAD 命令、目标目录或口令字段。

天正命令定位：`FGSL` 风管水力，`SGSL` 水管水力，`FPJS` 风盘计算，`FYFQ` 防烟分区，`FPYJS` 防排烟计算，`CLTJ` 材料统计。用知识库查证：不要把 `FHFP` 当风机盘管配风。`THvac30V1` 的菜单存在不能证明命令运行成功。需要专业属性时，在天正打开获准工作副本，对照房间、构件、系统计算书和材料表，记录复核证据。

## 阶段工具 v1：只读后备入口

若当前连接还不能列出新工具，下面的命令调用同一组只读函数。标准输入只传一个 JSON 参数对象；不接受脚本、输出路径或写工具。下例均不改图，`compare_dwg_base` 可能需要数十秒。

```powershell
$py='CAD_WORKFLOW_ROOT/venv/Scripts/python.exe'
$read='CAD_WORKFLOW_ROOT/skills/autocad-hvac/scripts/read.py'
& $py -I -B -X utf8 $read --list
'{"stage":"H05"}' | & $py -I -B -X utf8 $read hvac_stage_index
'{"master":{"case":"gz-5f-h10"}}' | & $py -I -B -X utf8 $read review_hvac_floor
'{"before":{"case":"gz-5f-legacy"},"after":{"case":"gz-5f-h10"}}' | & $py -I -B -X utf8 $read diff_hvac_floors
'{"master":{"case":"gz-5f-h10"},"zone":"W2"}' | & $py -I -B -X utf8 $read plan_t30_zone
'{"snapshot":{"case":"gz-5f-h10"}}' | & $py -I -B -X utf8 $read audit_t30_network
'{"case":"gz-5f-h10"}' | & $py -I -B -X utf8 $read verify_hvac_release
'{"source":"SampleProject","candidate":"gz-5f-h10"}' | & $py -I -B -X utf8 $read compare_dwg_base
```

仅在任务涉及已运行的桌面会话时：

```powershell
$session='{}' | & $py -I -B -X utf8 $read t30_session_status | ConvertFrom-Json
if ($session.readable) {
  @{expected_pid=$session.pid} | ConvertTo-Json -Compress | & $py -I -B -X utf8 $read t30_compare_live
}
```

`prepare_t30_overlay` 是仅限 MCP 的写工具，不能通过上面的只读脚本调用。用户确认后，传 `source`（限 `SampleProject` 或 `inbox` 内获准底图）、从源图实读的 64 位小写 `expected_sha256`、`master` 和 `zone`。主数据必须有同一指纹、原点、设备点、各房末端和断面输入。只写新建目录内 `base-copy.dwg / master.json / zone-plan.json / manifest.json`。清单 `approved=false`，未绘制、未开 CAD。缺项或摘要冲突先停止；超时检查已有任务，切勿重复提交。

## H12 · 局部工具 v1.1

先查 `cad_doctor.local_edit` 和 `t30_local_capabilities`，然后按 `CAD_WORKFLOW_ROOT/skills/tangent-hvac-modeler/references/local.md` 分清磁盘、回读、内存与计划。客户端未刷新时，新增的 7 个只读函数另有脚本：

```powershell
$local='CAD_WORKFLOW_ROOT/skills/tangent-hvac-modeler/scripts/local.py'
& $py -I -B -X utf8 $local --list
'{"source":"gz-5f-h10","kind":"fcu","zone":"W2"}' | & $py -I -B -X utf8 $local t30_find_objects
```

明确需要局部工作包用 `t30_stage_edit`，与面向底图的 `prepare_t30_overlay` 不同。局部写工具 `t30_apply_copy` 只处理本任务独立试件。为了试验不清场、不切换图纸。当前常驻图若有修改，停在只读或预览；确认字符串只是内部协议，不能替代项目工作区授权。
