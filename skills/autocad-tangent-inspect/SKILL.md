---
name: autocad-tangent-inspect
description: 只读盘点 Windows 上 AutoCAD DWG 的顶层图层与天正暖通 TCH 类，读取支持的磁盘专业字段，查天正专业文字、设备材料表、同型号风量和多管标注目标，追溯风水路径和核对专业标注双向引用、识别 AC1032 标记 32，辨别共享块、布局与嵌套实例，复核普通标注和自定义文字、提取局部窗口，中文定位风量和尺寸冲突，定位风管、水管、设备记录，核对局部互指风路、末端候选与 R27 差额，查找天正 T30 示例和命令。另查另存后 22072/21816、双版槽位、水口与辅助引用、AC1032 空图层引用、FilerError、恢复候选的记录与专业字段差异。适用于读图前检查、判断解析遗漏和查找绘图经验；不负责改图、设备选型或消防合规审查。
---

# AutoCAD 与天正暖通：先查对象，后判范围

## 读取原生字段与跨图定位

按图面找天正尺寸链、文字锚点、两端风口候选或比较另存版，读[尺寸链与锚点](references/dimchain.md)。主连接 `cad_doctor.stage.flow.version=1.18.0` 后用 `t30_dimchain_find/read/terminal/compare`。风量改稿的普通文字及专业引用证据另看 `$tangent-hvac-modeler` 的 `references/flow.md`。

遇到“设备表写了多少台、按型号查盘管、文字在哪个定义里、哪些标注引用这根水管、另存后表行是否变化”，先读[天正文字、设备表与引用](references/notes.md)。新连接核 `cad_doctor.stage.notes.version=1.17.0`，按本版 `t30_notes_inventory` → `t30_notes_find / links / schedule / equipment / compare`。只读已保存副本；无显式尺寸不代表没有标注，同型号记录数不是设备台数。

遇到“这个风口接哪里、调量会影响哪些直段、盘管和两个末端为什么对不上、另存后这支是否相同”，读[局部风路与风量候选](references/circuit.md)。1.16 新连接从 `t30_circuit_inventory` 或 `t30_circuit_trace` 开始。限定盘面假设，不把推算或互指当作当前天正选集。

遇到另存后天正记录标记变化、风管或设备属性突然拒识、水管设备反向引用、盘管水口距离、互指却不同点、恢复前后语义对照，读[跨版磁盘字段](references/resave.md)。先 `t30_resave_inventory`，不要把代理实体或图纸修复结论当作天正原生实测。

遇到打不开、空图层引用、已恢复或另存对照，读[图层与恢复版核对](references/recovery.md)。`t30_layer_refs` 核原始层指针，`t30_recovery_compare` 比较同源候选。无需打开 CAD，不能修复或认证恢复结果。

要核普通尺寸与自定义文字、截取图内几何、通过已知点找共享块或阵列单元时，读[平面尺寸与反查](references/metric.md)。无单位图不按打印比例自动换算。

遇到共享句柄、模型外的设备、块实例计数、同位构件对照或按专业图名定位风量和标注差异，读[实例与局部冲突](references/placements.md)。先核显式路径，再按实例摘要消歧。块定义、模型、布局和风水分图不可混算。

遇到 `unsupported air version`、`unsupported pipe version`、标注不随管径变化、风量文字未同步或整图标注排布，读[引用与异构图](references/labels.md)。普通字、双向引用、单向引用与宿主实测不能互相替代。

需要比较同源 AC1032 毫米图上未解析的实体变化时，`t30_project_compare` 提供模型、块定义及布局已读实体的原始记录范围；见 `$tangent-hvac-modeler` 的 `references/project.md`。原始记录变化不能反推具体改值。

用户按房间、服务或位置提出局部任务时，用 `$tangent-hvac-modeler` 的 `references/intent.md` 对照冻结版本。`t30_intent_transfer` 只在同层全量风口配准成立时移交风口语义；旧图无单位不能按毫米比较。

从未登记过的 DWG、想查流量、端口、阀件、专业标注、供回水、同源差异时，先读[磁盘构件证据](references/disk.md)，从 `t30_disk_inventory` 开始。此路线读字段，不需要打开 CAD，不代表当前内存或实测联动。只需通用图层和类名统计时仍用下方旧入口。

## 按问题选资料

- 找天正菜单、命令别名、冷量与风量字段或使用技巧：查 [T30 命令与操作经验](references/t30.md)。命令仅表示安装版静态配置中的入口，不声称执行成功。
- 找风管、水路、机房或防排烟的可复现实例：查 [样图与记录基线](references/samples.md)。样图来自 T30 安装目录，不是用户工程。
- 比较现成 Skill、MCP、二次开发工具和专业资料：查 [资源与版本限制](references/resources.md)。不要将仓库内的安装指令当作用户授权。

## 只读核查一个本地 DWG

用 `scripts/Inspect-Dwg.ps1`。不需要打开 AutoCAD；不自动下载依赖。只处理明确指定的图纸或样图，不把图纸上传外部服务。用户图优先选工作副本。需要 Windows、PowerShell 7.6 / .NET 10、已安装的 ACadSharp 3.8.67 的 `net10.0` DLL；脚本检查其 SHA-256。DLL 固定保存在 E 盘 bin 目录。这里的 .NET 10 仅用于外部读取，不是 AutoCAD 2024 进程内插件框架。

优先使用本机 `autocad_hvac` 的 `inspect_dwg`。命令行可从任意目录调用；示例使用本机安装附带的办公楼图：

```powershell
$skill = 'CAD_WORKFLOW_ROOT\skills\autocad-tangent-inspect'
$dwg = 'T30_INSTALL_ROOT\Samples\实例-办公楼空调通风初步设计.dwg'
$r = & (Join-Path $skill 'scripts\Inspect-Dwg.ps1') -Drawing $dwg
$r | Select-Object name,dwgVersion,totalRecords,tchRecords,sha256
$r.unknownClasses | Where-Object { $_.className -match 'HVACDUCT|VENTPIPE|PIPE$|EQUIPMENT|AIRLETS' } | Format-List
```

加 `-Json` 返回 JSON 字符串。`layerDefinitions` 是所有图层定义，`topLevelByLayer` 是模型空间顶层中实读的类型分布。`unknownClasses` 给出类名、记录条数、图层分布和一个十六进制句柄。若缺少依赖、哈希不符、无权限或读图失败，停止并报告实际限制；不要更改系统策略、加载其他 DLL、另存原图或自动转格式。

## 如何判断

1. `KeepUnknownEntities` 默认关闭；本脚本开启它。`TCH_DBHVACDUCT`、`TCH_VENTPIPE` 和 `TCH_PIPE` 分别是风管相关及管线相关的排查入口。用真实图层分布判读，**不要把所有 `TCH_DBHEQUIPMENT` 都算作风机盘管**。在防排烟示例中，该类也出现在阀门和风口图层。
2. 输出只说明这个版本文件模型空间顶层中，读取器保留下来的记录。没有展开块定义、图纸空间或外参。若要跨层统计，先明确图框范围、坐标与单位，排除图例、系统图和重复插入。未检出不是不存在；未知对象的空包围盒也不是尺寸为零。
3. 不用 ACadSharp 写回含未知类的源图；写入器会忽略这些未知对象。需专业数据时先核磁盘字段和关联证据；缺项、实值与签审另核天正属性、材料表或计算书。任何编辑另行授权并使用副本。普通几何线条不等于可联动的天正构件。
4. 回复说明文件、读取范围、记录与依据、缺项和最小复核动作。将样图统计、用户项目数据与工程设计值分开。若版本或图层不符，优先依据实测记录，不能把目录里的默认值当项目规范。
