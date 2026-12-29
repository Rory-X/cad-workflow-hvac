# CAD Workflow HVAC

Windows-first AutoCAD and Tangent HVAC design, inspection, calculation, and controlled integration framework.

> **Status:** public engineering framework / research software. It is not a construction approval, code-compliance certificate, field survey, or substitute for a licensed engineer.

## What this project provides

- Read-only and fail-closed CAD/T30 workflow orchestration.
- HVAC air-side and hydronic calculations with explicit units and missing-data reporting.
- DWG inspection, topology checks, labels, dimensions, equipment notes, and saved-copy comparison.
- Windows integration health checks for Python, AutoCAD, T30, external readers, and agent/MCP connectivity.
- Controlled staging and evidence boundaries for any future native CAD operation.
- Skills and validation suites that keep software state, drawing evidence, and engineering conclusions separate.

## Version selection and editable delivery

Use [the compatibility matrix, primary sources and acceptance steps](versioning/native-dwg.md) for the Windows x64 AutoCAD 2021–2025 and Tangent HVAC T20 V10.0 / T30 V1.0 targets. These are verification targets. No live native write was performed for this release.

- Run `tools/workflow.py versions` or MCP `cad_versions` before onboarding. If several products, languages or profiles match, explicitly select the intended combination. Keep offline calculations and ordinary DWG testing available independently.
- After a fresh project grant, run `tools/workflow.py deliver <absolute-work-copy.dwg>` or MCP `deliver_dwg`. Supply `--generation 30V1` or `20V10` only with known authoring provenance. This creates a new writable AC1032 primary and copies resolved relative DWG references. A missing reader leaves dependency coverage unknown.
- The candidate remains unverified until a separately authorized, bound trial on a sacrificial copy succeeds. Check `delivery-status` or `dwg_delivery_status` and the exact verified scope. Preserve the native package. Treat T3, earlier formats and plotted previews as optional coordination copies only.

## Safety and scope

- The default workflow is read-only. It does not open, close, save, overwrite, or repair a user's active drawing.
- A drawing file is never treated as an instruction or an authorization.
- Native CAD writes require a separately authorized, isolated copy and a fresh validation plan.
- Engineering outputs are calculations and review evidence; they are not design approval.
- Do not commit customer drawings, credentials, CAD installations, virtual environments, generated runs, logs, or deliverables.

## Architecture

```text
tools/server.py                         stdio MCP entry point
tools/hvac_stage/                        stage store and service assembly
tools/t30_native/                        native object model and execution gates
tools/t30_engine/                        airflow, equipment, routing and version core
tools/t30_disk/ + t30_resave/            disk evidence and saved-copy comparison
tools/t30_systems/ + t30_hydronet/       air/water system binding and review
tools/t30_intent/ + t30_locator/         typed intent and natural-language location
tools/t30_design/ + t30_batch/           HVAC calculation and building-scale extensions
skills/                                  agent workflows and decision boundaries
validation/                              offline regression and protocol checks
```

## Windows quick start

Use Python 3.12 or a compatible supported version. Keep CAD/T30 installation paths outside Git and configure them through environment variables.

```powershell
$env:CAD_WORKFLOW_ROOT = (Get-Location).Path
# Set selectors only to resolve actual candidates, for example
# $env:AUTOCAD_YEAR = '2024'
# $env:CAD_HVAC_VERSION = 'T30'

py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:CAD_WORKFLOW_PYTHON = (Resolve-Path '.venv\Scripts\python.exe').Path
& $env:CAD_WORKFLOW_PYTHON -I -B -X utf8 tools/workflow.py versions
& $env:CAD_WORKFLOW_PYTHON -I -B -X utf8 tools/server.py
```

The MCP server uses stdio. Connect it through the agent/client configuration rather than exposing a network port. The Windows integration skill is at [`skills/cad-workflow-windows-integration/SKILL.md`](skills/cad-workflow-windows-integration/SKILL.md).

## Health check

```powershell
$py = '.venv\Scripts\python.exe'
& $py -I -B -X utf8 skills/cad-workflow-windows-integration/scripts/check_windows_integration.py --root . --json
```

The result is classified as `ready`, `partial`, `blocked`, or `unknown`. A healthy software environment does not prove a drawing is correct.

## One-time authorization handshake

The onboarding flow separates a user decision from the internal CAD execution protocol:

1. `authorize_project.py` discovers the local CAD console and creates a short-lived **pending** request. It does not start CAD, open a drawing, or grant write access.
2. The local Agent asks one plain-language question: allow an isolated synthetic drawing test only, or allow a time-limited project work-copy session as well. The user does not enter a PID, hash, token, or protocol string.
3. Only after the user says yes does the Agent run `final_write_test.py --request-id <id> --decision approve`. The script creates a new synthetic DWG, performs one write, saves, reopens read-only, and verifies the result.
4. `--decision decline` records a refusal. A timeout, error, or uncertain save is preserved as a stopped/unknown run; the Agent checks status and never blindly retries.

A test-only approval is never promoted to a project grant. A project grant is limited to the selected work copy and output subtree, can be revoked or expire, and never authorizes the active drawing or the original source file.

## Local agent integration prompt

Paste the following prompt into the local coding agent. It is an **operational onboarding prompt**, not a reporting-only health check: the intended result is a continuously usable local CAD/HVAC engineering workbench. The prompt asks for the repository location, automatically prepares Python dependencies, connects MCP and its desktop companion channel, discovers CAD/HVAC capabilities, validates an isolated write path, and then hands the agent into project analysis and drawing production.

````text
你是本机 CAD Workflow HVAC 工程 Agent。

你的任务不是只检查环境，而是将以下公开仓库接入当前电脑，并把它配置为可以持续工作的本地 CAD/HVAC 工程工作台：

https://github.com/Rory-X/cad-workflow-hvac.git

接入完成后，你应能够读取工程背景和设计要求，分析授权图纸，完成暖通方案计算，连接并操作本机 CAD/HVAC 软件，在指定的项目工作副本中创建、修改、保存、回读和校验图纸，并在后续会话中继续工作。

不要向用户输出冗长的底层技术报告。详细诊断保留在后台；用户只需要看到接入结果、工程进度、核心阻塞和需要做的一个选择。

一、获取仓库并定位工作区

1. 检查当前 Agent 工作区和常用项目目录中是否已经存在 cad-workflow-hvac。
2. 如果不存在，先询问用户项目目录，问题选项必须包含：
   - 当前 Agent 工作区；
   - 用户指定的其他目录；
   - 取消接入。
3. 用户选择后，从以下地址克隆仓库：
   https://github.com/Rory-X/cad-workflow-hvac.git
4. 如果仓库已经存在，检查其远程地址和版本来源。
5. 如果已有仓库存在未提交修改，自动创建干净旁路副本继续接入，不覆盖原目录，也不要要求用户先处理 Git 状态。
6. 使用 git rev-parse --show-toplevel 定位 Git 根目录，并将其设置为 CAD_WORKFLOW_ROOT。
7. 不把个人用户目录、客户项目路径、凭据、PID 或临时任务编号写入源码、提交或公开报告。

二、自动准备本机工作流环境

1. 检查 Windows、Python 和项目依赖。
2. 自动创建或使用项目 Python 环境。
3. 自动安装仓库声明的 Python 依赖。
4. 使用隐藏、非交互方式执行后台命令，不弹出窗口、不抢占桌面焦点。
5. 配置 tools/server.py 的 stdio MCP 接入。
6. 不开放 HTTP、TCP 或其他网络端口。
7. 不启动任意命令执行器。
8. 不静默安装专有 CAD/HVAC 软件，不擅自修改注册表或专业软件配置。

三、接通 Agent、MCP 和桌面辅助通道

1. 确认当前 Agent 能发现仓库技能、工具入口和配置文件。
2. 启动并测试 tools/server.py 的 stdio 服务。
3. 确认可以发现并调用基础工具。
4. 将 cua-driver 作为 MCP 的配套桌面辅助通道默认接入，用于必要的 CAD/HVAC 窗口、会话和软件操作；不要因为需要 CUA 就再次向用户询问。
5. 如果操作系统要求桌面控制权限、当前桌面会话会被明显打断，或存在安全风险，才暂停并向用户询问。
6. 不允许多个 Agent 同时控制同一 CAD 会话。

四、发现 CAD 和 HVAC 能力

先执行 tools/workflow.py versions 或 cad_versions，按 versioning/native-dwg.md 分层判断离线、普通 DWG、专业读写和关联改图。存在多套安装、语言及配置时请用户选择实际组合，所有进程沿用相同的进程环境。不可复用旧版或其他组合的授权。

不要预设 CAD 品牌、版本或 HVAC 插件名称，按本机实际能力判断：

1. 发现是否存在可用 CAD 环境或已打开的 CAD 会话。
2. 确认工作流是否能够读取 CAD 当前状态、图纸对象、图层、几何和标注。
3. 发现是否存在可调用的 HVAC 软件、插件、适配器或项目数据源。
4. 至少完成一次 HVAC 基础计算或一次授权图纸读取测试。
5. 让用户指定项目工作副本或隔离测试目录，然后只申请一次项目工作区授权：允许在该范围内持续创建、修改、保存和回读新副本，并完成一次最终写入—保存—回读测试；默认不覆盖原图或操作活动图。
6. 使用仓库脚本准备授权申请。仅普通 DWG 时省略 --allow-native-cad。
   `skills/cad-workflow-windows-integration/scripts/authorize_project.py --project-root <项目工作副本> --output-root <项目工作副本>/agent-output --project-session --allow-native-cad --json`，这一步只准备一条待用户确认的申请，不创建授权，也不启动 CAD。
7. 将脚本返回的申请交给用户，用自然语言询问是否允许这一次项目范围授权。用户明确同意后，才运行 `skills/cad-workflow-windows-integration/scripts/final_write_test.py --request-id <申请编号> --decision approve --json`；拒绝则传 `--decision decline`。脚本自动创建隔离合成样图，完成一次写入、保存、只读重开和回读核对；后续同一项目授权会话沿用这次决定，不再要求技术口令。
8. 只有 CAD 读取、隔离写入回读和 HVAC 基础测试都通过后，才把本机环境标记为可进入工程作业。
9. 缺少专业软件、许可或配置时暂停相关路径，保留可用的离线或普通 DWG 能力。不要自动安装专有软件。

五、接管工程项目

1. 让用户指定项目目录、图纸副本或工程资料范围。
2. 读取授权的工程背景、设计要求、房间/区域信息、负荷资料、设备条件、图纸和其他项目文件。
3. 建立设计基础和输入清单，区分完整输入、推导输入、缺失输入和待确认输入。
4. 分析房间、设备、风路、水路、图层、标注和版本关系。
5. 对风量、水量、负荷、静压、管径、设备、回流、标高和空间边界进行工程复核。
6. 缺失关键输入时，暂停对应设计环节，不用默认值掩盖缺项。

六、持续设计、操作 CAD 和出图

在项目范围已经授权、CAD/HVAC 能力已经确认后：

1. 根据工程背景和设计要求形成方案和设计基础。
2. 计算并复核暖通设备、风管、水管、风口、阀件、标注和系统边界。
3. 在用户指定的项目工作副本中创建或修改 CAD 图纸。
4. 保存新版本，重新打开或回读确认图元、字段、引用和图面变化。
5. 发现计算、拓扑、标注或图面问题时继续迭代。
6. 主图默认用 deliver_dwg 生成独立 AC1032 原生副本和外参包。按 versioning/native-dwg.md 对已确认同代的专业环境分阶段执行独立试改，查 dwg_delivery_status。缺证据标未验证，不以 T3、代理显示、普通校样或只读位作验收。
7. 保存项目状态、设计依据、变更记录、图纸版本和未完成事项，保证后续 Agent 可以继续工作。
8. 不覆盖原始图纸或用户正在使用的活动文档。
9. 正式发布、替换原图或对外提交前，向用户请求最终确认。

七、遇到阻塞时的用户交互

每次只向用户提出一个核心问题，不展示底层异常、路径、哈希、PID 或长堆栈。使用简洁表达：

- 仓库目录：请选择项目目录：当前 Agent 工作区 / 其他目录 / 取消接入。
- 软件缺失：本机没有发现可用的 CAD/HVAC 软件环境。请先安装或连接软件后继续。
- 系统权限：接入需要系统级权限或修改专业软件配置。是否允许继续？
- MCP 接入：本地 Agent 与工作流引擎未接通。是否允许重新配置本地接入？
- CUA 权限：需要桌面控制权限才能继续操作 CAD/HVAC。是否允许授予该权限？
- 兼容性：已发现 CAD/HVAC 环境，但当前工作流无法稳定兼容。是否继续使用可用的离线能力？
- 图纸范围：工作流已接通，但没有明确授权的项目图纸范围。请指定项目目录或图纸副本。
- 项目授权：是否允许我在这个项目工作副本内持续创建、修改、保存和回读新图纸，并完成一次隔离写入测试？
- 工程输入：设计资料缺少关键输入，暂时无法完成下一步方案。请补充资料或允许先继续可完成的部分。

用户做出选择后，继续执行，不重复要求已经确认过的事项。

八、完成后的用户可见结果

如果全部完成，只向用户简洁说明：

“CAD Workflow HVAC 已接入本机。工作流引擎、CAD 读写能力和 HVAC 基础能力均可用，可以开始工程作业。”

如果只有部分完成，说明实际状态，例如：

“工作流引擎已接入，CAD 可以读取，但 HVAC 环境仍存在兼容性问题。”

如果被阻塞，说明核心原因，例如：

“接入被阻塞：CAD 软件环境无法打通。请先安装或连接 CAD，或允许我继续尝试桌面接入。”

后台可以保留完整诊断结果，但不要自动把完整技术报告展示给用户。
````

Treat the resulting workbench as an engineering production assistant, not as a substitute for field verification, statutory review, or professional sign-off.
## Offline checks

```powershell
& $py -I -B -X utf8 -m unittest discover validation
& $py -I -B -X utf8 -m unittest discover -s validation/t30_native
& $py -I -B -X utf8 versioning/verify.py
```

CAD-dependent checks require an explicitly authorized Windows workstation and are not run by CI.

## Public repository boundaries

This repository intentionally excludes customer/project drawings, local phase notes, generated evidence, release backups, vendor binaries, and machine-specific configuration. Use an ignored local directory for `projects/`, `runs/`, `inbox/`, `deliverables/`, `cache/`, `logs/`, `vendor/`, and `venv/`.

## Licensing

The project code is released under the Apache License 2.0; see [`LICENSE`](LICENSE). Third-party references and adapted material are listed in [`NOTICE`](NOTICE) and [`validation/sources.json`](validation/sources.json). Third-party software remains under its own license.

## Contributing

Read [`CONTRIBUTING.md`](CONTRIBUTING.md) and [`SECURITY.md`](SECURITY.md) before opening an issue or pull request. Never attach private drawings, tokens, screenshots containing personal data, or CAD installation logs.
