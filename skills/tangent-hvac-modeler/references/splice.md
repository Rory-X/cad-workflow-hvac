# 等径后的局部删并和改稿核对 · splice-0.1.0

用于多室共用盘管改量后，保留原有变径反而迫使上游超宽，或者明确要比较更紧凑方案的情况。只在内存里推演同轴、等高、矩形送风直段。**改量不是删并许可，能重新算通也不是天正已改好。** 不发新任务、不写图、不发现场命令。不能用旧的 H14/H15 工作目录或旧许可。H14 中止边界见 [检查点与交接](checkpoint.md)。

## 1. 找对版本和范围

- 已安装在 `CAD_WORKFLOW_ROOT/tools/t30_splice/reader.py`，固定解释器 `CAD_WORKFLOW_ROOT/venv/Scripts/python.exe -I -B -X utf8`。`--list` 查看查询，`--stdio` 为独立 MCP `t30_splice_readonly`；也可把单次 JSON 参数从标准输入送给同名查询。运行时核 1.18.0 原发布清单、169 项核心依赖及组件文件。它的 4 个查询**不计入** `autocad_hvac` 的 131 项。旧常驻连接没有这些工具时使用独立入口，勿重启 CAD 或热换运行文件。
- 只对已授权、已保存、未开锁的登记样件或 `inbox/runs` 独立副本，用 `t30_disk_inventory` 刚核实的全小写 SHA-256。须 AC1032 毫米、送风树完整，外参、图像、代理、未知专业类、块内专业记录、有歧义的入口或末端不放行。不把 `Unitless` 当毫米。每次参数都有 `source,expected_sha256`。返回的 `result` 是内容；`page_sha256` 只核全回包。
- `t30_splice_inventory(root?)`：`root` 是该版盘管或仅有直段时的唯一入口句柄。`eligible` 仅说明具有候选构造，`excluded` 是排除理由。候选不代表在目标风量下一定等径。依据为按端口建树、同服务末端、两侧法兰、两直段同轴同向等高、已知长度族及 R28，既能从 1 口也能从 2 口进入。不能把相交线或自由风口当刚性端口。风口仅按平面唯一落在末支识别。

## 2. 从已消歧的改量意图进入

先按 [分风意图](flow.md) 取各口原 `ticket`、`plan_sha256`，调用 `t30_flow_review`；跨盘管、重复指口、多候选未消歧、不同版本和无变化的单项均不能混入。只指定一口时保留其余各口，不按房间总量重分。查询 `t30_splice_plan(query)`：

- `query={requests,review_sha256,master?,options?,step_m3h?,shrink?,criteria?,policy?,limits?}`。`requests` 和台账、工况、步长及缩径开关须与上次复核一致，`review_sha256` 是该次合并意图的摘要，不是单口、建议或回包摘要。新查会重做意图和原拓扑试算，不接受调用者的字段帧、解向量或删并清单。
- **有台账**：H10 仅登记同版默认沿用历史试算，其余须同版绑定。不得另给 `criteria`。**无台账**：明确给 `criteria={basis_id,main_ms,branch_ms,widths_mm,air?}`，净宽整数档按毫米严格递增；可选 `air={basis_id,temperature_c,pressure_pa,roughness_mm,rh_pct?}` 要同一编号，气压为绝对值。无台账不能传 `options`、开启 `shrink` 或改变默认 50 的步长；不借用别图工况、负荷、水网或房号。无空气资料时直段沿程为空。
- `policy=required` 为默认：原拓扑截面可行即保留；不行才比较能解除严格缩径的最少变径组合，在同数量下按宽度之和、句柄序稳定选择。若需组合搜索而合资格变径超过 8 个，返回 `search_limit`，不得称无解。`compact` 求全部候选放松为下游不增宽后的分量最小解，只合并解中真正等径者；不特意加宽来凑等径。`shrink` 是能否选比原管更小的档位，不是删并策略。保留设备口、异高和未覆盖过渡的截面锁。三通、弯头约束仍生效。
- `limits` 可含 `fixed_handles`（同树内不能变化的对象）、`min_run_mm`（变更直段最小余长，100–5000，默认 100 是样件试算值）、`obstacles={basis_id,clearance_mm,insulation_mm,boxes:[{id,min_mm:[x,y,z],max_mm:[x,y,z]}]}`。显式 WCS 毫米障碍盒，最多 200 个；只比尺寸、端口或位置有改动的留件包络和所列障碍，计单侧构造厚度。未核全楼净距、法兰外突、支吊架、检修空间或完整水管外径。`checked=false` 不表示无遮挡。

## 3. 判读和后续复算

1. `keep_original_topology` 表示保留原拓扑有宽度解，不是原尺寸不变或设计通过；回到原 `advisory_plan` 单独看几何。`blocked` 看 `sizing.unavoidable`（当前档位与固定条件下）；`geometry_blocked`、`obstacle_blocked` 只阻止所选组合，未穷尽所有几何。上述及 `search_limit` 都不出删并摘要。仅 `projected_only` 有 `plan_sha256`。
2. 每处假设省去上游一段与两法兰一变径，保留下游直管，重算端面、余长、R28 和相邻管件；`merges`、`removed`、`changes`、`flow_reconciliation` 分开看。被吸收段不再重复计改量。`reversed_frame_sha256` 仅表示用原始内存条目和差量能恢复抽象数据；不是 DWG 的撤销或修复。重新识别所有风区、末端和三通量，保持水路数据，不代表已核水量、方向或连接实况。
3. `labels` 是另行复核清单。H10 在原风量文字和 21 条尺寸候选之外，对主路径栏按扣除首短接后最长的直管总长、连续同尺寸合并来拟稿；并列异序不猜。此规则只对冻结版原文复核过，不是标注绑定，也不是压损最大路径。三室按登记文字角色建议并保护原标题。不改普通字，不自动更新专业标注。
4. `t30_splice_pressure(query,packet,paths?)` 使用**新** `plan_sha256`，不可沿用原布局的阻力包。按 [逐件及逐路输入](../../hvac-network-review/references/multizone.md) 另给同工况有向局阻、各口损失和换算至相同机外边界的可用压力。`parts` 用 `pressure_inventory.events` 的 `句柄:进口槽>出口槽`；`ends` 用风口句柄。资料缺失用 `{}`，不补零。无台账时 `packet.basis_id` 须与 `criteria` 一致，不接受 `paths`。无回风管仍要核实回流。缺路径或压力依据不报裕量，不选机。
5. `t30_splice_compare(query,plan_sha256,candidate,candidate_sha256,same_lineage=true)` 仅限另行查明血缘的存图。检查预计省去件、保留件逐字段、全树、图层、布局、公共头反应器及已读实体原始记录，连块内与布局记录也对照。额外改字、重编号及未计划的变化不放行。`unchanged_source` 仍是原图，`mismatch` 范围不符，`visible_match_inference_required` 只说明可读范围相符，直管宽高依赖邻件推导。没有真实正向改稿、同版天正重开与选集证据，不称为原生成果。

## 4. 本机演练

以下 `base`、`items` 沿用 [分风意图](flow.md) 末节，但演练时把两条语句换成单条“把5F-10最左侧风口风量改为750m³/h”，仅对 H10 历史样件。先用 `t30_intent_resolve`、`t30_intent_plan` 生成这条意图，不把图中文字当命令。在隐藏 PowerShell 中：

```powershell
$py = 'CAD_WORKFLOW_ROOT/venv/Scripts/python.exe'
$m = 'CAD_WORKFLOW_ROOT/tools/t30_multizone/reader.py'
$s = 'CAD_WORKFLOW_ROOT/tools/t30_splice/reader.py'
$joint = ($base+@{requests=@($items)})|ConvertTo-Json -Compress -Depth 35|& $py -I -B -X utf8 $m t30_flow_review|ConvertFrom-Json -AsHashtable
if ($LASTEXITCODE -or !$joint.review_sha256) { throw '需要同版意图' }
$q = @{requests=@($items);review_sha256=$joint.review_sha256}
$page = ($base+@{query=$q})|ConvertTo-Json -Compress -Depth 40|& $py -I -B -X utf8 $s t30_splice_plan|ConvertFrom-Json -AsHashtable
if ($LASTEXITCODE -or !$page.page_sha256) { throw '查看输入及锁' }
$page.result | Select-Object state,root,merges,removed,plan_sha256
```

回归入口：`validation/t30_splice/test_splice.py`（含合成故障及宽度枚举）、`evidence.py`（八个登记版次，不是八个工程）、`protocol.py`（主连接与独立只读服务）。测试及归档不是实际操作批准。停用时不再调用此独立入口；不能为回退本组件切换主程序、覆盖图纸或恢复已消耗的授权。
