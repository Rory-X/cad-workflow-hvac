# CAD 图纸与暖通工程反哺

## 反哺链

`环境健康 → agent 接入 → 图纸身份 → 原生/磁盘读取 → 系统绑定 → 设计复算 → 工程问题单 → 人工决策或受控建模`

每一环都要保留输入、版本、SHA 和输出；不要从下一环反推上一环已经通过。

## 最小工程问题单

- `id`：稳定编号。
- `category`：`drawing_identity`、`topology`、`airflow`、`hydronics`、`loads`、`equipment`、`clearance`、`annotation`、`approval_missing`。
- `floor/zone/room`：只填已核实的名称。
- `source`：DWG、台账、计算输入或回执路径。
- `source_sha256`：源文件摘要。
- `handles`：同版局部句柄；跨版本不复用。
- `observed`：原值字段、几何、拓扑或逐时数据。
- `inferred`：明确标成推导，不能混入原值。
- `missing`：缺少的实测、设计参数、标高、断面、厂家曲线或批准。
- `next_action`：读盘、重开、补设计输入、现场确认或人工审查。

## 常见反馈路由

- **图纸版本/句柄不一致**：先 `t30_scope_dwg`、`t30_disk_inventory`，停止跨版句柄移植。
- **风管/风口/盘管路径不清**：`t30_disk_find` → `t30_disk_read` → `t30_system_bind`；不把近点或图面交叉当端口连接。
- **供回水不清**：`t30_disk_water` / `t30_system_bind`；不猜交叉点、流向或 DN 内径。
- **风量/静压/负荷冲突**：`t30_system_review`、`t30_network_resize`、`check_peak` 等只读复算；保留原量和候选量两列。
- **标高/碰撞/净空问题**：先区分模型几何、普通文字、剖面标高、保温和结构边界；文字靠近不证明绑定。
- **需要改图**：转受控建模技能，重新建意图、白名单、独立副本和阶段回执；本技能只交接，不执行。

## 交付给工程师

给出图号、层/区、同版句柄、坐标、截面/管径、原始字段、推导字段、SHA 和缺项。不要只给“冲突”“不合理”“建议改大”等结论，也不要把旧样件或 AI 生成的计算稿当作设计依据。
