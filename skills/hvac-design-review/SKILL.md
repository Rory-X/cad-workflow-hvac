---
name: hvac-design-review
description: 审查暖通 DWG、PDF、设备表、计算稿和天正回读是否属于同一版本，复核原生风水网络与设备接口。用于交付前复审、追查断连与错版、判断毕业设计完成度，区分原型验证和设计合格。
---

# 以证据决定交付等级

平面尺寸与自定义文字按 `$autocad-tangent-inspect` 的 `references/metric.md` 另核，不从整数吻合或图名比例判定单位。

共享实例、存储记录和风水分图去重见 `$autocad-tangent-inspect` 的 `references/placements.md`。`t30_block_align` 只是假设平移，`t30_issue_compare` 不是宿主实测；另查未展开路径和未读字段。

核图面跟随时按 `$autocad-tangent-inspect` 的 `references/labels.md` 分别检查专业引用、风量文字和试排。对风水分图与合并标准层先按图名、设备型号、坐标配准和层数复核，不用全模型符号条数代替实际数量。

可信新图属性试验按 `$tangent-hvac-modeler` 的 `references/project.md`：以 `t30_project_status` 复核同任务原件、保存、重开及实体签名。需查 `unexpected_count`、`missing_count`、新增和消失记录。`verified_copy` 不是专业选集或工程核准，签名无变化也不代表完整数据库等价。

有中文任务交接单时，走 `$tangent-hvac-modeler` 的 `references/intent.md`，`t30_intent_audit` 分开复核可见顶层、专业原值、实际回读和文字未同步项；`t30_intent_handback` 仅核基准与独立回退副本。`visible_only` 或零差异都不是重开成功。

查 H14/H15 隔离实测用 `$tangent-hvac-modeler` 的 `references/stretch.md`；专业字段、磁盘全量实体、重开前后、系统选集需分别取证。H15 的真实双选集不能用普通几何试验、历史 H07 或一次空选替代。

对照位移预案用 `t30_route_compare`，先确认同源及拟新增件角色映射，查漏改、越界与其他顶层数量差；匹配不能替代原生重开。H10 的历史字段改动与点序争议用 `t30_route_direction` 分开复核，见 `$tangent-hvac-modeler` 的 `references/routing.md`。

风水一体复核用 `t30_system_bind` 后查 `t30_system_review` 的 `crosscheck.flowdir_ambiguities` 和 `completeness`。以同一 `study_sha256` 对照分区和直段。流向字段与磁盘端点顺序不一致时保留两种证据，不能直接判反接、按坐标正负修正或准许自动写入。

1. 明确是问磁盘文件、历史回读、当前内存、图面质量还是工程完整性。逐项列「对象/版次、检查手段、结果、剩余风险、复核动作」。只有可定位到具体图号、房号、设备、句柄或文件的记录才作证据。
2. `hvac_stage_index` 定位登记资料。H10 先跑 `verify_hvac_release(case="gz-5f-h10")`，与 `compare_dwg_base` 分别检查文件和原对象；新项目按[证据矩阵](references/evidence.md)人工建立清单，不用示例项目登记结果替它背书。`diff_hvac_floors` 检查计算基础是否同版。
3. 需复核回读时使用 `audit_t30_network`。检视选集成员而非仅数量，同时检查风路路径、水路方向、设备交集和读回字段。内联 JSON 的一致性不等于真实性。需要现场抽查时转 `$tangent-hvac-modeler`，不在常驻图上运行修复或选择命令。
4. 图面与打印转 `$hvac-drawing-standard`，工程依据转 `$hvac-engineering-design`。若有断连、错版、未解释丢失或错误工况则阻塞相应结论。资料不足标「未验证」，不能按“通过”计入完成率。
5. 先给明确判断，再列按严重性排序的缺口、证据路径与复测方法。毕业设计按学校任务书逐条验收计算书、图纸和答辩依据；若未取得要求，只给条件判断，不代评成绩或签审。
