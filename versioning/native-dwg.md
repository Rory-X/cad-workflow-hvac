# 原生 DWG 交付与版本选择

核对日期为 2026-12-29。以下“候选”表示具备继续验证的条件，未经过写入、保存、重开和试改的组合一律不承诺可用。

## 建议的数量与边界

- **1 个主格式**。保留已保存的 AutoCAD 2018 DWG（AC1032），每张主图只交一个原生版本。现阶段输入必须是 AC1032，其他格式先停下评估迁移，不自动重存。整个相对目录包一起移交，保留图层、块定义和实例、布局、嵌套引用、原生对象、设备字段、系统关系及标注的原始字节。
- **5 代宿主**。先验 Windows x64 完整版 AutoCAD 2021–2025。共同文件格式减少了重复交付，但不同宿主还要分别核验 ObjectARX、ActiveX、语言和插件。首轮以 2024 简中 + T30 V1.0 回归，再验证 R25 边界和 R24 早期版。
- **2 代专业环境**。T30 暖通 V1.0 和存量 T20 暖通 V10.0。接收方优先使用与成图方相同的完整版、补丁、宿主、配置和字库，核实许可和所有外部依赖。记录源代际来自成图记录或制图方明确确认，不能从 AC1032 或当前机器反推。跨代保存要从独立副本开始，未经双方验证不替换主图。
- **默认 0 份降级副本**。若接收方只能读旧版，可按需另备 1 份 2013 格式（AC1027，面向 AutoCAD 2013–2017）或 T3 普通图元协调图，另标用途与丢失项。PDF 仅校阅。这些版本需另行用获准且支持的原厂工具制作，本实现不会自动降版、转 T3、炸开或生成代理替代品。普通送风校样也不能充当原生主图。

## 依据和证据强度

1. Autodesk [DWG 文件格式兼容说明](https://help.autodesk.com/view/ACADWEB/ENU/?caas=caas%2Fsfdcarticles%2Fsfdcarticles%2FAutoCAD-drawing-file-format.html)、[2018–2026 格式边界](https://help.autodesk.com/view/ACD/2026/ENU/?guid=GUID-DFA28251-6C3E-408C-97B6-FE9BA3350E82)和[文件头代码表](https://help.autodesk.com/view/ACADWEB/ENU/?caas=caas%2Fsfdcarticles%2Fsfdcarticles%2Fdrawing-version-codes-for-autocad.html)分别说明版本读写关系与格式标识。格式代码表列举的年份较早，2025 采用 2018 格式另有兼容说明。文件头只能做初筛。
2. Autodesk [ObjectARX 兼容表](https://help.autodesk.com/view/ACD/2025/ENU/?guid=GUID-C21B8F00-C7DE-4E44-8006-D5DC99199F31)按宿主列出可用 SDK，R24 内兼容有方向，R25.0 必须走新 ABI。另见 [ActiveX 类型库表](https://help.autodesk.com/cloudhelp/2025/ENU/AutoCAD-Customization/files/GUID-927E71C2-E515-438E-9D7A-246D97BEF93F.htm)、[2021 ProgID](https://help.autodesk.com/cloudhelp/2021/PTB/AutoCAD-ActiveX/files/GUID-D0D0AB15-2082-44D0-B8FF-3340079E6B45.htm) 和 [2025 ProgID](https://help.autodesk.com/cloudhelp/2026/DEU/AutoCAD-ActiveX/files/GUID-04540D3A-CC2C-4560-9B4B-11566814B5A2.htm)。共享大版本号不能证明各小版本插件通用。
3. [北京天正下载中心](https://tangent.com.cn/xzzx)的 T30 暖通 V1.0 互联版条目列出 64 位 Windows 10/11 和 AutoCAD 2013–2025，并注明 Win11 平台限制。单独的插件面向看图、打印。[天正暖通产品说明](https://tangent.com.cn/tzt30nt)介绍专业设计数据、标注与设备选型功能。这些均未给出自动化接口兼容保证。核对时官网没有同等明确的 T20 暖通 V10.0 平台表，也没有 T20/T30 双向无损保证。因此 T20 的前四组是工程验证目标，2025 + T20 暂停专业操作。不得依据非官方安装包判定许可或认证范围。
4. Autodesk [自定义对象与代理](https://help.autodesk.com/view/ACDLT/2026/ENU/?guid=GUID-6515268E-3D71-4CBC-8D3C-2059CFAA4E38)解释缺少对应应用时的代理和受限编辑。[天正图形导出操作记录](https://jingyan.baidu.com/article/e3c78d64abfad23c4c85f5ae.html)及[另一专业的导出问答](https://bbs.co188.com/thread-10550800-1-1.html)属于二手资料，支持把 T3 视为常见的基本图元交换方式，无法证明每个暖通对象具体如何转换。T3 与 DWG 保存年份、文件系统只读位相互独立。基本图元在有写权限且图层等未锁定时通常仍能修改，但可能丢失参数、设备身份、连接和自动更新。未检出专业实体也可能源于普通图或读取器覆盖不足，不能据此断言曾转 T3，更不能靠修改文件属性恢复专业数据。

## 交叉验证矩阵

| AutoCAD | 发布号 / ProgID 后缀 | ObjectARX SDK 范围 | T20 V10.0 | T30 V1.0 |
|---|---|---|---|---|
| 2021 | R24.0 / .24 | 2021 | 待核 | 厂商平台范围内，待测 |
| 2022 | R24.1 / .24.1 | 2021–2022 | 待核 | 厂商平台范围内，待测 |
| 2023 | R24.2 / .24.2 | 2021–2023 | 待核 | 厂商平台范围内，待测 |
| 2024 | R24.3 / .24.3 | 2021–2024 | 待核 | 简中安装和声明只读核对，写入待测 |
| 2025 | R25.0 / .25 | 2025 | 专业阻断，保留普通能力 | 需独立 sys25x64，待测 |

**本轮真实 CAD 保存和专业试改均为 0 组**。只读检查在一台 R24.3 简中环境确认注册项、产品版本、程序签名、许可服务运行状态、THvac30V1 搜索路径、必需 ARX 文件与 24 系列类型声明。没有接管桌面或打开工程图。该机无 R25 宿主，单独读取 25 系列库返回 TYPE_E_CANTLOADLIBRARY，不能据此推断配齐 2025 后的行为。历史记录、单机授权、测试回执都不能给另一组合背书。十种合成组合用于测试选择逻辑。

| 接收条件 | 显示与打印 | 普通几何修改 | 暖通原生编辑 | 自动联动 |
|---|---|---|---|---|
| 纯 CAD 或代理图形 | 可能缺项 | 视权限和对象而定 | 不承诺 | 不承诺 |
| 仅适用的看图插件 | 以实际显示为准 | 视权限而定 | 不推断 | 不推断 |
| T3 或已扁平化 | 复核字体、图层、符号 | 基本图元通常可改 | 已丢失的语义不能恢复 | 无保证 |
| 同代专业软件 | 核对全部布局、外参 | 需可写环境 | 看真实属性试改和重开 | 需逐项验证关联变化 |

## 本机选择和授权

先运行 `python -I -B -X utf8 tools/workflow.py versions` 或 MCP `cad_versions`。结果保留在本地。根据候选只在当前进程设置下列变量。CLI、后台进程和 MCP 使用同一环境，已有 MCP 进程需要在新环境中重新启动。

| 选择 | 变量和判据 |
|---|---|
| 宿主 | `AUTOCAD_YEAR`、`AUTOCAD_PRODUCT`、`AUTOCAD_LANGUAGE` 可缩小范围。读取 HKLM AutoCAD 发布和产品键、HKCU 对应 Profiles、产品 LCID。可指定 `AUTOCAD_INSTALL_ROOT`、`AUTOCAD_EXE`、`AUTOCAD_CORE_CONSOLE`，同时指定时必须同目录。非注册安装需要显式语言，只允许普通路径。 |
| 天正 | `CAD_HVAC_VERSION=T20` 或 `T30`，`CAD_HVAC_PROFILE` 为候选中的确切名称。检查 HKLM 两种视图的 Tangent/THvac/20V10 或 30V1 的 Location。可指定 `T20_INSTALL_ROOT`、`T30_INSTALL_ROOT`。无注册根必须有同代标准名称的配置和对应搜索路径。自定义配置需显式选定且安装已注册。 |
| 二进制与接口 | 检查 x64 PE、产品版本而非数字文件主版本、Core Console 同构建、版本化 ProgID、TGStart、INI、sys24x64 或 sys25x64 和对应 PipeBaseCom。只读 REGKIND_NONE 验证风管、管件、设备、标注接口的 IID、DISPID、类型及读写签名。仅连接已运行的唯一宿主，复核进程、启动时间、语言、配置和实际已加载模块。绝不自动注册、调整安全加载选项或切换活动图。 |
| 能力 | 无 CAD 可用离线计算。无天正、缺少适配器或多配置时仍可在唯一宿主上测试普通 DWG。选择冲突不猜最新版。其他发布号仅报告，扩展时添加 HOSTS、TANGENT、接口契约与相应正反测试。历史 T30 命令、固定字库和实验任务有自身的语言、版本、样件与源码门禁。 |

按 [Windows 接入技能](../skills/cad-workflow-windows-integration/SKILL.md) 使用新的项目授权。仅有普通能力时省略 `--allow-native-cad`。合成测试仅证明这一套配置的普通写入和只读重开。项目授权另有源、输出、有效期、撤销及原生范围约束。v3 授权记录绑定机器、宿主、版本、语言、模块、配置和文件摘要，旧库不沿用。许可、签名、软件保护和用户批准相互独立。

## 默认导出与验收复现

1. 由获准的成图方在**项目工作副本**内保存并关闭一张独立验收样图。使用同代暖通软件，构建带图层、块和属性、布局、设备型号、风管尺寸与标高、双向端口、引用风量的专业标注及相对 DWG 外参的样图。记录源代际、所用程序构建和对照值。另备去掉设备型号、断开端口、缺外参、T3、锁层和未加载插件等反例。不要拿已有工程原图做试验。
2. 运行 `tools/workflow.py deliver <已保存工作副本绝对路径> --generation 30V1` 或 MCP `deliver_dwg(source, generation)`。T20 用 `20V10`，未知时省略。输出目录在授权输出子树内，`drawings` 镜像项目内所需的相对目录，`candidate.json` 是本地检查记录。主图保持已保存文件的字节，不对专业图执行 SAVEAS 或通用转存。创建新文件后验证独立写访问并逐文件核对哈希。输入单文件限 64 MiB，总计 256 MiB、64 个文件。拒绝文档锁、受保护文件、链接或越界。未经授权不改写、覆盖或打开源图。
3. 完整预检需用户独立提供仓库固定哈希的 ACadSharp 3.8.67 net10.0 库到 `bin/ACadSharp.dll` 和 PowerShell 7.6。缺库时只复制主图并报告依赖未核，禁止正式移交。绝对/网络/越界引用、循环、未加载、影像、PDF、数据链接及专业外参等均需另行处理，外参不得悄悄绑定或丢弃。图层状态、图形代理、纸空间视口、字体、打印样式和专业资源仍须由接收方在独立环境检查。包内普通相对 DWG 外参需逐一检验实际解析路径。
4. 仅在 `awaiting_native_trial` 下复核冻结计划。优先选与尺寸标注唯一双向互指的矩形风管，在试验副本将宽度 Hvac_R2 增加 1 mm。仅观察标注 S1 是否按 S0 模板自动更新，不主动改字。无配对时仅试改首个风管 Hvac_R27 增加 1，不能通过联动验收。确认选中的是可见且未锁定的模型空间风管、值与单位含义相符。由操作者确认本次许可依据及**唯一、非提权、空闲、零文档**的同代专用宿主。试用、教育或无法证明两种软件均允许本次用途时不可按商业交付验收。命令中的 PID、散列由本地 Agent 从本轮核验和回执取得，不向用户索要协议串。
5. 获准后分阶段执行下面的本地命令。第一步只签发 90 秒挑战。确认本次试改后才运行第二步。禁止自动回答、复用挑战或失败重发。MCP 不提供批准或试改入口。

```powershell
& $py -I -B -X utf8 tools/workflow.py delivery-challenge $job --review-sha256 $review --pid $hostPid --license-confirmed --basis $basis
# 本轮批准后单次执行
& $py -I -B -X utf8 tools/workflow.py delivery-verify $job --review-sha256 $review --pid $hostPid --license-confirmed --basis $basis --challenge-sha256 $challenge --approve-trial
& $py -I -B -X utf8 tools/workflow.py delivery-status $job
```

6. 实机桥接只读重开新主图，在独立试验包读取同一基准。比较层、块、布局、外参、对象句柄和类型、已覆盖几何、所有可读的 Hvac_ 无参属性和按句柄归一化的关联。仅在试验包执行固定 setter，核实 DBMOD、保存、关闭、再次只读重开、精确差异和主图复读。无法读取、锁层、目标未改变、出现意外差异、源或依赖变化均不通过。保存或关闭异常时保留现场，查状态，未经人工确认不得再发。正式主图永不混入测试值。
7. `verified_native_air` 仅覆盖该文件与组合中的宽度试改、互指邻接和引用该风管的专业标注文字同步。它要求识别到有对应语义的关联项，缺证据返回 `linkage_unverified` 或停止。这个判据仍待真机检验，不宣称所有天正版本均按这些字段联动。专业水系统、未知构件、未覆盖对象或其他联动需求不能据此放行。原生字节保留、单项编辑证据和完整工程验收分别记录。MCP `dwg_delivery_status` 按当前项目核查可信回执、文件和授权。跨机领取时重复第 1–6 步并按接收方需求抽测型号、标高、关联标注、设备表和系统拓扑；发布另需确认。

## 自动化检查

使用 Python 3.12。Windows 需要 pywin32，原生离线套件另需项目测试依赖。测试只创建临时合成文件，不包含厂商代码或项目图。

```powershell
& $py -I -B -X utf8 -m unittest discover validation
& $py -I -B -X utf8 -m unittest discover -s validation/t30_native
& $py -I -B -X utf8 -m unittest discover -s validation/t30_identity
& $py -I -B -X utf8 versioning/verify.py
git diff --check
```

首条只覆盖顶层兼容套件，历史目录需要逐个指定。本轮在独立环境得到以下结果。

| 检查 | 结果 |
|---|---|
| 兼容、外参、授权漂移、模拟试改和差异判定 | 20 项通过 |
| t30_native | 22 项通过，跳过未发布 H13、示例工程及实机探测 3 项 |
| t30_identity | 17 项通过，3 项失败，2 项错误。基线 31229bb 单独复跑得到同样 5 项问题，均为 Stop 历史测试，涉及未公开归档、运行目录和封存任务名称 |
| stdio | 初始化、134 个工具枚举、cad_versions 和 check_peak 合成 3 kW 回读通过 |
| Windows 接入 | partial。缺固定 DWG 库、部分 Python 依赖、当前项目写入证据与已授权样图 |

不得伪造历史材料或取消门禁来通过测试。厂商 DLL、注册表值、运行日志及项目验证包均不随源码发布。
