---
name: cad-workflow-windows-integration
description: 接入或迁移 CAD_WORKFLOW_ROOT 到 Windows 工作站时，统一检查本机软件依赖、CAD/T30 宿主、当前 agent/MCP 工作流健康度，并把图纸证据与暖通工程反馈接入到可追溯报告；适用于安装、迁移、故障接管和交接，不默认改图或写入活动 CAD。
---

# CAD Workflow Windows 接入与健康接管

把本技能当作 `CAD_WORKFLOW_ROOT` 的单一接入入口。目标不是只确认 Python 能 import，而是确认 **软件环境、项目源码、当前 agent 接入、CAD/T30 宿主、图纸数据边界和暖通工程反馈链** 是否能够闭合，并输出可复核的接入报告。

## 总原则

- **默认只读、先接管健康状态再接管任务**：不打开、关闭、切换、保存、重开或修改活动图纸；不把读取、试算、模拟或历史回执当作写入授权。
- **路径先于命令**：先确认项目根目录和版本来源，再运行检查。默认根目录是 `CAD_WORKFLOW_ROOT`；若用户指定其他副本，必须先核实其绝对路径、SHA-256 和是否为授权副本。
- **环境问题与工程问题分离**：缺少 AutoCAD/T30、Python 包、注册表配置或 agent 接入时，报告为环境阻塞；风量、管径、标高、供回水、负荷或图纸冲突时，报告为工程待核，不能用“环境通过”替代设计结论。
- **安全边界**：涉及 `projects/`、`inbox/`、`runs/`、`deliverables/` 的图纸或回执只按用户明确范围读取；禁止上传图纸、日志、账号、密钥、虚拟环境和第三方安装目录到 GitHub。
- **证据分层**：`静态源码`、`离线模拟`、`磁盘 DWG`、`原生重开`、`当前 CAD 内存`、`现场/工程批准` 分开列示。任何一层都不能伪装成另一层。

## 何时启用

- 新 Windows 电脑接入本框架或迁移 `CAD_WORKFLOW_ROOT`。
- 当前 agent / MCP 不能调用工作流，或需要判断是 agent、Python、MCP、CAD、T30 还是工程数据的问题。
- 需要把本机 CAD 图纸、天正构件、暖通台账、风水计算或设计变更反馈接回统一工作流。
- 需要交接给另一台 Windows 主机、另一个 agent 或另一个工程师。

不用于直接编辑活动 DWG、绕过授权、自动修复 CAD、代替施工图审查或代替消防/暖通专业签审。

## 标准接管流程

### 1. 建立接入上下文

记录以下字段：

- `project_root`：规范化绝对路径，通常为 `CAD_WORKFLOW_ROOT`。
- `source_revision`：Git 分支、HEAD、标签、工作树是否干净。
- `agent_identity`：当前 agent 名称/模型（若宿主提供）；没有就写 `unknown`，不猜。
- `requested_scope`：环境自检、只读图纸接入、设计复算、交接，还是用户另行授权的隔离试验。
- `authorized_paths`：允许读取的项目/样图/副本路径；缺失时只检查框架，不触碰图纸。

### 2. 运行 Windows 环境预检

优先运行只读脚本：

```powershell
$py = 'CAD_WORKFLOW_ROOT/venv/Scripts/python.exe'
& $py -I -B -X utf8 CAD_WORKFLOW_ROOT/skills/cad-workflow-windows-integration/scripts/check_windows_integration.py --root CAD_WORKFLOW_ROOT --json
```

若没有项目虚拟环境，用系统 Python 仅做诊断，并在报告中标 `noncanonical_python=true`。Windows 非交互执行必须使用隐藏 shell；脚本内的子进程也必须设置 `CREATE_NO_WINDOW`，不能弹出控制台或抢焦点。

预检至少覆盖：

- Windows 版本、位数、PowerShell、Python 版本和项目解释器。
- `validation/requirements-lock.txt` 中的关键包：`mcp`、`pydantic`、`numpy`、`openpyxl`、`ezdxf`、`PyMuPDF`、`psychrolib`、`python-hvac`、`pywin32`。
- `AUTOCAD_INSTALL_ROOT/accoreconsole.exe`、`acad.exe`。
- `T30_INSTALL_ROOT/TGStart.exe`、`sys24x64` 关键 ARX、`sys/ThvacUserData.ini` 和 `THvac30V1` 配置。
- `CAD_WORKFLOW_ROOT/bin/ACadSharp.dll` 及其固定 SHA-256。
- 关键源码、技能入口、知识库索引、项目快照和 `validation/sources.json`。
- `tools/server.py` 的静态导入烟测与 `t30_native/reader.py --list` 的只读健康结果。

### 3. 接入当前 agent / MCP 工作流

- 先确认 agent 能读到项目技能和 `tools/server.py`，再确认它是否能调用 `autocad_hvac` 的 stdio 服务。
- 不要把“能启动 agent”当成“已接入 CAD”；至少要有 `server_import_ok`、`native_reader_ok`、`cad_doctor_ok` 三项独立结果。
- 如果 `t30_native/reader.py --list` 因组件 SHA、版本锁、未登记文件或工作树漂移失败，报告 `integration_blocked`，不要通过删除文件、改哈希或跳过自锁来“修复”。
- 如果存在另一个 agent、插件或 MCP 服务，记录其名称、入口和是否只读；不同 agent 不得同时控制同一 CAD 会话。
- 接入成功后，所有后续请求仍按本框架的工具和证据边界路由，不直接调用任意 shell、任意 COM 或未登记脚本。

### 4. 接入 CAD/T30 宿主

先运行 `cad_doctor` 或等价只读诊断，再按需运行 `t30_session_status`。检查结果要拆开：

- 软件是否存在。
- 版本是否是本框架核验的 AutoCAD 2024 / R24.3 与 T30 `THvac30V1`。
- 关键 ARX、INI、字体和外部读图器是否存在、哈希是否正确。
- 注册表 profile 是否指向 `thvac\\sys24x64`。
- 当前是否有 `acad.exe` / `accoreconsole.exe` / 天正宿主进程。
- 当前文档数量、活动图是否可读、是否 dirty；dirty 或活动原图存在时默认停止写操作。
- 许可状态只能按桥接器的六态结果报告；“未注册版”标题不能自行推断为可写或不可写。

缺少软件时，可以继续做源码和离线回归诊断，但不能声称 CAD 集成完成。

### 5. 接入图纸与暖通工程反馈

只对明确授权的图纸副本执行以下分层流程：

1. `t30_scope_dwg` / `t30_disk_inventory`：先取文件版本、覆盖度和 SHA-256。
2. `t30_disk_find` / `inspect_dwg` / `t30_disk_read`：只读构件、图层、文字、端点和几何。
3. `t30_system_bind` / `t30_system_review`：将盘管、风口、风管、供回水、房间和台账绑定；缺失信息保持空项，不补零。
4. `$hvac-engineering-design`、`$hvac-network-review`：做负荷、风量、静压、逐时峰值、回流、水量和设备边界复算。
5. `$hvac-design-review` / `tools/t30_review`：将工程问题按 `environment`、`drawing`、`topology`、`design_input`、`approval_missing` 分类。
6. 若需要原生重开或写入：停止在接入技能，转到相应的受控技能和独立授权流程；本技能不发写入许可。

### 6. 形成接管报告

报告至少包含：

- `summary.status`：`ready`、`partial`、`blocked` 或 `unknown`。
- `environment`：软件、依赖、路径、版本、许可和进程状态。
- `agent_integration`：agent identity、skill discoverability、MCP import、reader、doctor 和冲突 agent。
- `drawing_scope`：允许的副本、SHA、读取工具、未读路径和数据敏感性。
- `engineering_feedback`：房间/分区/设备/风水网络/负荷/标高/图面问题，逐项带证据层级。
- `next_actions`：按优先级列出人工安装、源码修复、授权副本、工程补数或专业审查。
- `refusal_reasons`：任何不能继续的原因，不用“通过”掩盖阻塞。

报告只能写到本轮新建的 `runs/<唯一目录>` 或用户指定的安全输出目录；不要覆盖旧回执。禁止把完整 DWG、用户项目名、凭据或秘密写入报告。

## 状态判定

- **ready**：项目源码完整；关键依赖和宿主可核；agent/MCP 健康；没有未解释的自锁漂移；后续图纸范围已明确。
- **partial**：源码和离线能力可用，但 CAD/T30、授权副本或工程输入缺失；可以继续离线工作，不能宣称端到端接入。
- **blocked**：路径不可信、源码自锁失败、关键依赖缺失、活动图 dirty/不可读、许可不明、或请求要求越过授权边界。
- **unknown**：检查结果不完整、进程状态无法取得或外部证据不一致；保留现场，先补证据。

## 相关资料路由

- Windows 预检和失败分级：阅读 [references/windows-integration-contract.md](references/windows-integration-contract.md)。
- 报告字段和状态机：阅读 [references/health-report-schema.md](references/health-report-schema.md)。
- CAD 图纸、暖通数据和工程反哺：阅读 [references/engineering-feedback.md](references/engineering-feedback.md)。
- 需要运行确定性环境检查：使用 [scripts/check_windows_integration.py](scripts/check_windows_integration.py)。

## 交接规则

- 交给另一个 agent 时，交接 `project_root`、`source_revision`、`health_report` 路径、`authorized_paths`、`blocked_reasons` 和未完成的工程输入；不交接活动 CAD PID、旧写入票据或未经核验的句柄。
- 交给工程师时，优先给出可复核的 DWG SHA、图号、句柄、字段和缺项，不把模型建议写成设计批准。
- 交给 GitHub 发布流程时，只交源码 staging 和清单，不交 `projects/`、`runs/`、`deliverables/`、`inbox/`、`cache/`、`logs/`、`vendor/`、`venv/`。
