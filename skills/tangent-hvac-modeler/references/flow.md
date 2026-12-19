# 中文改量 → 多口合并 → 图面复核 → 存图差异 · 1.18.0

需要把一个或多个房间的分风调整一起评估，或者确认改稿是否只动了这些风口时使用。本节仅为只读证据；**不能替代任何原生编辑许可**。新主连接 `cad_doctor.stage.flow.version=1.18.0`，新增 11 个只读查询（4 个尺寸链、5 个分风、2 个意图交接），131 项中 120 项声明只读。历史 `notes.version=1.17.0` 不变。

### 1. 先明确对象和变化范围

- 先按 [意图与消歧](intent.md) 对同一份已授权、无锁、AC1032 毫米副本取得小写 SHA-256。使用 `t30_intent_resolve(source,expected_sha256,request,master?)`；多候选不得取第一项。有明确条件才能按原请求、同版摘要和对应 `pick` 重查。`resolved` 后调用 `t30_intent_plan(ticket,master?)`，保留完整 ticket 和这一层 `plan_sha256`。不得从图中文字自行创建意图。
- `t30_flow_review(source,expected_sha256,requests,master?,options?,step_m3h?,shrink?)`。`requests` 是 1–12 个 `{ticket,plan_sha256}`，全部来自上述同源、同版、同台账、同一盘管的送风末端改量意图，最多 32 个明确风口。不得传入未消歧、重复目标、相互覆盖、跨盘管、另一次改径或设备移动。`set_flow` 只改指定口，`room_each` 按每口，`room_total` 按原比例；余数并列按 WCS 坐标从小到大，不能按句柄。若要实现分区改配候选，由操作者核对房号、口及原值后为确需改变的房间分别生成意图，不用一条模糊自然语言覆盖多口。
- 只在准确的 H10 登记别名且不传台账时沿用历史试算。支持绑定的其他源按 [多室共控](../../hvac-network-review/references/multizone.md) 传同版完整 `master`；无台账只评估供风树和可核标签，不传试算工况或缩径要求。试验工作目录、Unitless 参考图不用于此流程。选择范围不是批准改图，不调用历史动作。手动选取也必须保留原始真实条件。

### 2. 不把建议并入原始意图

- `requests[].single_changes` 是各自独立变化。`flow.changes` 才是合并的风口及上游 `fields.R27`，二者不要相加。`segments` 逐段展示负责的末端；`shared_cancelled` 为共同上游相互抵消、应保持原值的段。`terminals` 包括未改风口。按分风树反推每段，再与各独立意图的有符号增量求和交叉检查，保持水路、管径、设备、普通文字原状。
- `as_drawn` 为只改风量、几何未改的名义速度与直管沿程；`advisory_plan` 为另行试算的截面与几何，**包括**合并 R27，不是额外一轮动作。受固定短接或三通限制时可无几何解，仍保留原分配与未改径的超速提示；不得把空列表解释为尺寸已满足。`affected_pressure_paths` 只按改量影响；`advisory_affected_paths` 按投影中所有变化。完整压损与回流尚需同工况资料。
- `labels.ordinary` 仅给经登记原值核对的普通风量文字建议。H10 核 39 条；合计未变时分配栏仍可改变。`plain_sizes` 在 H10 的 21 条普通尺寸中按同版原截面、垂足落在有限直段和图内 2600 mm 范围筛选；所有命中并列。此距离仅是该样件观察窗，不是设计、文字或连接限值。零候选、单候选和多候选均不能证明归属；未绑定、不改字。`incoming_or_outgoing` 是已读专业标注引用线索。尺寸链另按 `t30_dimchain_find/read/terminal/compare`，不同图、不同单位不得拼接。没有引用不代表没有标注。
- 再查询同一投影的压力时重传原参数并给 `packet`，使用 `advisory_plan.plan_sha256`（不是 `review_sha256`）。另可给 `paths`、`equipment={limits,candidates,water}`，同 [分风压力资料](../../hvac-network-review/references/multizone.md)。压力与设备结果在 `operating_point`，不改变原交接摘要；完整回包用 `page_sha256` 校验。没有合适资料不调用选机。

### 3. 对照同源改稿

`t30_flow_compare` 重传原 `source,expected_sha256,requests,master?,options?,step_m3h?,shrink?`，再给刚核对的 `review_sha256,candidate,candidate_sha256,same_lineage=true`。只有确认图纸血缘才可比较。拒绝调用方自编实测、无关 H13 归档或旧指纹；不传压力包。检查：

1. `flow_only_native` 只对照合并风量，`protected_top` 保护顶层可见项。`flow_only_raw` 含模型、布局及块定义已读实体的原始记录变化；未核全库字典、附属数据及未读对象。`all_outlets` 对照全部风口、原路径、合计与保留风量。`unchanged_source / mismatch / unconfirmed / disk_scope_matches` 分别表示仍是原版、可见冲突、证据未齐和有限磁盘范围吻合。只有最后一项也不能宣称真机验收。
2. `labels` 列每条普通风量文字仍是原值、达到建议、缺失或其它内容；即使达到建议，在原来仅改量的意图下仍属于额外变化。`sizing_hypothesis` 独立对照建议的改径范围，截面不可直读时保留未知。不能用建议替换原授权。
3. 仅当唯一意图恰有同源同版 H13 重开证据时，才看 `archived_single_intent.exact_reopen_confirmed`。这不是新操作、风系统选集或组合变更验收。需要退回时按 [历史交接](intent.md) 重做对应的单意图 `t30_intent_audit` 和 `t30_intent_handback`，不得在用户图上发 UNDO。合并意图不得拆成一串单件写入。

### 4. 命令行复算示例

假设性复核，不写图。在隐藏 Shell 中运行；也可从 `tools/t30_multizone/reader.py --stdio` 启动独立七查询服务。正式主连接与后备入口应一致，不能用旧版 `0.1.0` 的方案摘要。

```powershell
$py = 'CAD_WORKFLOW_ROOT/venv/Scripts/python.exe'
$i = 'CAD_WORKFLOW_ROOT/skills/tangent-hvac-modeler/scripts/intent.py'
$m = 'CAD_WORKFLOW_ROOT/tools/t30_multizone/reader.py'
$base = @{source='gz-5f-h10'; expected_sha256='9597cc140e62a31fab24e6db2f7f1e6581f6fea794b77219dc125f9af291b397'}
$items = foreach ($line in '把5F-08风口风量改为375m³/h','把5F-09风口风量改为825m³/h') {
  $r=($base+@{request=$line})|ConvertTo-Json -Compress|& $py -I -B -X utf8 $i t30_intent_resolve|ConvertFrom-Json
  if ($LASTEXITCODE -or $r.status -ne 'resolved'){throw '需重新核对对象'}
  $p=@{ticket=$r.ticket}|ConvertTo-Json -Depth 20 -Compress|& $py -I -B -X utf8 $i t30_intent_plan|ConvertFrom-Json
  if ($LASTEXITCODE -or $p.status -ne 'projection'){throw '无有效计划'}
  @{ticket=$r.ticket;plan_sha256=$p.plan_sha256}
}
($base+@{requests=@($items)})|ConvertTo-Json -Depth 30 -Compress|& $py -I -B -X utf8 $m t30_flow_review
```

本机测试为 `validation/t30_multizone/test_handoff.py` 及 `handoff_rpc.py --registered`（省略 `--registered` 对照独立交接入口）。只对登记样件与历史成果取证，实际工程按技术、授权、可用回执和设计边界单独处理。
