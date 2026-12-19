# AutoCAD 2024 与天正暖通 T30｜资源与版本限制

检索日期：2026-12-12。下列链接指向原作者、厂商或主管部门。阅读 GitHub 源文档不代表在本机安装或跑通；只有标注本机实测的 ACadSharp 读取路径已在本次工作验证。

推荐顺序：先看天正随附的办公楼、水路和防排烟图，再借用管网拓扑与审图清单。只有需要联动桌面 CAD 时，才评估 R24.3 桥接项目。

## Skill 与案例

### cad_skill｜核对供回水连接

暖通水路 · 优先读。有四个协作 Skill。先读 build-cad-pipe-topology：区分真实三通和投影交叉，按设备端口核对供回水，再用平面图与轴测图补齐证据。

**限制**：轴测图有随库案例；作者标明普通平面及机房原理图等路径仍属实验性。适合查漏接，不是自动设计器。

[项目与案例](https://github.com/chzhou007/cad_skill) · [拓扑规则](https://github.com/chzhou007/cad_skill/blob/main/skills/build-cad-pipe-topology/SKILL.md)

### cad-automation 与 cad-designer

中文基础 · 优先读。前者收录 AutoLISP、Python COM、图块、标注和批处理经验；后者覆盖图层、样板、出图和自查。先学读对象，再做一张标准层的标注样例。

**限制**：两份 Skill 属于同一项目。按资料查用，不默认执行安装命令；其中的规范摘要不能替代暖通规范。

[自动化篇](https://github.com/delancy827/cad-skills/blob/master/cad-automation/SKILL.md) · [制图篇](https://github.com/delancy827/cad-skills/blob/master/cad-designer/SKILL.md)

### autocad-tianzheng-hvac

天正专用 · 需适配。作者提供面向天正暖通 T30 的会话检查、对象索引和排障流程。可借鉴先检查当前配置、图层和句柄，再执行专业操作的顺序。

**限制**：示例针对 AutoCAD 2026、25.1、SYS25x64；本机是 2024、24.3、SYS24x64。还依赖另备的 autocad_tianzheng MCP 服务，只有本仓库不够。

[工作说明](https://github.com/summer521521/AutoCAD_Tianzheng_plugin/blob/main/skills/autocad-tianzheng-hvac/SKILL.md) · [依赖要求](https://github.com/summer521521/AutoCAD_Tianzheng_plugin) · [启动器源码](https://github.com/summer521521/AutoCAD_Tianzheng_plugin/blob/main/scripts/start-autocad-tianzheng-mcp.ps1)

### tianzheng-dwg-parse

天正读图 · 参考。先圈定楼层与图框，再用块、文字、图例三方校验；避免把展开块与插入点算两遍。提供 T3 副本、Core Console、DXF 的分层处理经验。

**限制**：主要案例是 T20/T8 与弱电图。DWG 文件头只说明格式，不能单独证明已经转为 T3；T30 暖通属性要回原生图核验。

[Skill 原文](https://github.com/hwdemtv/tianzheng-dwg-parse/blob/main/SKILL.md) · [项目与示例](https://github.com/hwdemtv/tianzheng-dwg-parse)

### cad-drawings｜找修改、比图、查漏字

版本校对。可按块名、属性和图层检索，比较不同版本，检查图纸空间及文字溢出。建议先对导出到独立目录的两个 DXF 副本做差异检查。

**限制**：直接读取 DXF 依赖 ezdxf；DWG 通常先转换，原生 DWG 修改或出正式 PDF 另需 CAD 的 COM 接口与授权。

[Skill 原文](https://github.com/numikel/cad-drawings/blob/main/skills/cad-drawings/SKILL.md) · [项目与示例](https://github.com/numikel/cad-drawings)

### dwg-shentu｜问题清单与局部放大

暖通会审。借用暖通章节，对照系统说明、设备表、机房、洞口与标高。记录楼层、图号、位置、证据、问题与处理建议，不在总览缩略图上猜小字。

**限制**：部分图像流程使用 macOS 工具，不能原样搬到这台 Windows 上。只采用核对方法，不将结论当作正式审查。

[审图清单](https://github.com/mrpansir-wq/dwg-shentu/blob/main/SKILL.md) · [运行条件](https://github.com/mrpansir-wq/dwg-shentu)

### dwg-drawing-reader｜中文文字与尺寸

备选读图。支持抽取文字、尺寸、表格以及导出 CSV 或 XLSX，适合复核中文图纸的标注、设备表或门窗表。

**限制**：处理 DWG 需要 ODA 转换器，可能在输入旁生成同名 DXF；限定在独立工作副本目录。没有验证天正原生参数。

[Skill 原文](https://github.com/kasc0206/dwg-reader-skill/blob/main/SKILL.md)

### cad-edit｜无界面 DWG 批处理

后台出图 · 先审代码。用 AutoCAD 自带的 accoreconsole.exe 处理图签、说明、引线和批量出图。可借鉴按句柄定位、保存前备份、再出 PDF 复看的步骤。

**限制**：查到 core.py 会降低 SECURELOAD、指定 en-US，默认搜索位置也偏向 C 盘。不建议原样运行。保留安全设置、中文环境和 E 盘路径。

[Skill 原文](https://github.com/xy425yi/claude-cad-skill/blob/main/skills/cad-edit/SKILL.md) · [核对源码](https://github.com/xy425yi/claude-cad-skill/blob/main/skills/cad-edit/scripts/core.py)

### APS Skills｜功能区与插件开发

Autodesk 官方 · 开发。acad-cuix-builder 可生成带按钮和命令的功能区；acad-dotnet 说明插件结构、调试与打包。可在常用命令稳定后考虑制作工具栏。

**限制**：acad-dotnet 明确针对 AutoCAD 2027 / .NET 10。本机 2024 的进程内插件应以 .NET Framework 4.8 为准；不要照搬新版本编译配置。

[官方目录](https://github.com/autodesk-platform-services/skills) · [功能区](https://github.com/autodesk-platform-services/skills/blob/main/skills/acad-cuix-builder/SKILL.md) · [版本说明](https://github.com/autodesk-platform-services/skills/blob/main/skills/acad-dotnet/SKILL.md)

## 工具与项目

### ACadSharp｜直接盘点 DWG

本机已测 · 只读。本机工作区已有 3.8.67。读取时保留未知实体，可列出 TCH 类、图层与样例句柄。已对天正随附的 19 张图进行默认模式与保留模式的比较。

**限制**：未知实体没有可用的几何包围盒，写文件时会被跳过。仅用于摸清对象分布，不据此回写含天正对象的原图。

[项目主页](https://github.com/DomCR/ACadSharp) · [读取配置](https://github.com/DomCR/ACadSharp/blob/master/src/ACadSharp/IO/CadReaderConfiguration.cs) · [未知实体](https://github.com/DomCR/ACadSharp/blob/master/src/ACadSharp/Entities/UnknownEntity.cs)

### autocad-2024-mcp｜连接桌面 CAD

本机联动 · 首选候选。cafedaily 的桥接项目专门面向 R24.3，支持指定 CAD 进程、图层检查、普通绘图、尺寸与导出。宜先在空白图测试读取，再以样图副本核对天正记录。

**限制**：需本机进程内插件和 Node.js 20+。此机 Node.js 22.6.0 已存在，常用位置未检出完整构建工具链。未验证对天正专用实体的读写，也不能直接代替专用 MCP。

[项目与测试步骤](https://github.com/cafedaily/autocad-2024-mcp) · [2024 兼容表](https://help.autodesk.com/cloudhelp/2024/ENU/AutoCAD-Customization/files/GUID-A6C680F2-DE2E-418A-A182-E4884073338A.htm)

### ezdxf｜图层处理与局部预览

DXF 分析。对已导出的 DXF 做元素筛选、图层分拆和区域预览。适合放大风口附近的文字、比对图签、检查标注重叠。

**限制**：不直接读原始二进制 DWG。预览对复杂文字、三维视口有局限；正式出图以原生 CAD 打印结果为准。

[绘图模块](https://ezdxf.readthedocs.io/en/stable/addons/drawing.html) · [转换接口](https://ezdxf.readthedocs.io/en/stable/addons/odafc.html)

### python-hvac｜冷负荷与管网算例

暖通计算。重点查 cooling_load_calc、fluid_flow 和 air_diffusion，参考冷负荷计算、送风组织及管网阻力的建模方法。适合独立复算一个送风支路。

**限制**：不生成天正构件。示例的气象条件、局部阻力数据来源和使用工况不等于示例项目项目输入。

[源码与模块](https://github.com/TomLXXVI/python-hvac) · [侧送风算例](https://github.com/TomLXXVI/python-hvac/blob/master/docs/examples/air_diffusion/script_02b.py)

### PsychroLib｜核对焓湿过程

湿空气计算。可从 Python 或 Excel 中复核露点、湿度和焓值；适合检查夏季新风除湿计算中的单位与输入。

**限制**：先确认 SI 单位、当地大气压力及相对湿度的表示法；不替代设备选型。

[项目主页](https://github.com/psychrometrics/psychrolib) · [算例](https://github.com/psychrometrics/psychrolib/blob/master/docs/examples.md?plain=1)

### AutoLispExt｜写与调试 LISP

Autodesk 开发工具。官方 VS Code 扩展提供 AutoLISP 编辑与调试，适合把已验证的图层检查、属性提取和重复标注做成可维护脚本。

**限制**：扩展不会自动理解天正风管。先用普通线和块验证，再决定是否扩展到 T30。

[项目主页](https://github.com/Autodesk-AutoCAD/AutoLispExt)

### MgdDbg｜查看 DWG 数据库

对象检查 · 开发备查。ADN-DevTech 的 .NET 示例。可以参考它怎样检查对象、字典、类与扩展数据，用于排查普通图块和专业实体的差异。

**限制**：原项目开发环境较早。若需实装，应匹配 2024 版本引用并单独验证；不承诺能解读天正私有字段。

[源码](https://github.com/ADN-DevTech/MgdDbg)

## 知识库与依据

### T30 暖通｜软件功能与平台范围

天正官方。查风管水力、空调水路、防烟分区与计算结果回填。当前 V1.0 互联版下载页列出的平台是 AutoCAD 2013–2025，包含本机 2024。

**限制**：区分 T30、基于 Revit 的 TR30 和基于其他 CAD 的产品；看图插件不是完整专业软件。

[功能说明](https://tangent.com.cn/tzt30nt) · [平台范围](https://tangent.com.cn/xzzx)

### 示例项目市住建局｜防火分区示意图模板

示例项目 · 制图与会审。穗建消防〔2026〕637 号，2026-10-27 发布。附件含防火分区示意图制图参考模板、消防设计会审记录表。办公室拟改设备房，先与建筑、结构、水、电统一房间功能及位置。

**限制**：防火分区示意图和暖通防烟分区图不是一回事。参考模板解决表达问题，不直接给出本项目分区结论。

[通知及两个附件](https://zfcj.gz.gov.cn/gkmlpt/content/11/11072/post_11072544.html)

### 广东省消防设计审查疑难问题解析

广东 · 防排烟案例。2023 年 3 月版第四章为暖通专题。PDF 第 139 页起查机房与地下空间；第 146 页第 2.20 问讨论地下车库排烟兼平时排风，2.24 问讨论风管穿越。

**限制**：按房间真实用途和项目适用范围检索，不能把某种机房的答案套用到所有设备房。旧答疑与后续标准有冲突时核对新要求。

[第四章起页](https://zfcxjst.gd.gov.cn/attachment/0/518/518519/4152746.pdf#page=139) · [车库专题](https://zfcxjst.gd.gov.cn/attachment/0/518/518519/4152746.pdf#page=146)

### 消防设施与建筑防火｜查条文替代关系

住建部 · 规范核对。查 GB 55036-2022、GB 55037-2022 的公告与附件。对照 GB 51251-2017 时，注意前者公告列出了被废止的相关强制性条文。

**限制**：只作为查证入口，不表示已完成规范适用性审查。消防计算与施工图仍需按适用版本及当地要求复核。

[消防设施通用规范](https://www.mohurd.gov.cn/gongkai/zc/wjk/art/2022/art_17339_767704.html) · [建筑防火通用规范](https://www.mohurd.gov.cn/gongkai/zc/wjk/art/2023/art_17339_770016.html) · [防烟排烟技术标准](https://www.mohurd.gov.cn/gongkai/zc/wjk/art/2019/art_17339_240707.html)

### DATAEXTRACTION｜图块与清单核对

Autodesk 2024 · 中文。用数据提取向导选择对象和属性，导出 CSV 或表格；保存 DXE 设置便于多层复用。可先做普通设备图块清单，再与天正材料统计对照。

**限制**：确认是否包含布局、嵌套块和外参，避免把图例与实际设备混计。缺少属性时标记待核，不能默认为零。

[数据提取向导](https://help.autodesk.com/cloudhelp/2024/CHS/AutoCAD-Core/files/GUID-D1433C93-0E7F-46D0-8D05-78DF3626B146.htm) · [对象范围](https://help.autodesk.com/cloudhelp/2024/CHS/AutoCAD-Core/files/GUID-BDC14AAD-FABB-4EC3-BDAA-51A178790A98.htm)

### AutoLISP｜筛选与中文环境

Autodesk · 开发文档。按图层和类型选择实体。跨语言调用 AutoCAD 内置命令和关键字时，使用下划线前缀，例如 _.LINE。这个规则不自动适用于天正自定义命令。

**限制**：加载任何第三方程序前核对源码与可信来源，保留安全加载保护；不要为运行示例放宽安全策略。

[选择集](https://help.autodesk.com/cloudhelp/2024/ENU/AutoCAD-AutoLISP-Reference/files/GUID-43715289-5715-4F96-8D48-3169FA26777A.htm) · [国际化](https://help.autodesk.com/cloudhelp/2024/ENU/AutoCAD-MAC-AutoLisp/files/GUID-D156B6ED-B1B4-42CB-BE1D-CA251BFC08C3.htm) · [加载说明](https://help.autodesk.com/cloudhelp/2024/CHS/AutoCAD-Customization/files/GUID-4E633A41-30EA-4C6B-ABC5-11F58970E1EE.htm)

### 代理对象、版本与 COM

Autodesk · 对象与连接。先分清普通图元与自定义对象。若缺少创建它的应用，代理只提供有限功能。2024 对应 AutoCAD.Application.24.3 和 .NET Framework 4.8。

**限制**：已注册 COM 类型不等于已登录，能显示代理图形不等于能编辑风量。代理概念页来自 2025 帮助，版本号另按 2024 文档核对。

[代理对象](https://help.autodesk.com/cloudhelp/2025/CHS/AutoCAD-Core/files/GUID-6515268E-3D71-4CBC-8D3C-2059CFAA4E38.htm) · [COM 标识](https://help.autodesk.com/cloudhelp/2024/CSY/OARX-DevGuide-Managed/files/GUID-BFFF308E-CC10-4C56-A81E-C15FB300EB70.htm) · [.NET 对照](https://help.autodesk.com/cloudhelp/2024/ENU/AutoCAD-Customization/files/GUID-A6C680F2-DE2E-418A-A182-E4884073338A.htm)

### Lee Mac｜AutoLISP 实用程序库

作者原站 · 代码经验。按任务查 Block Counter、批量块属性修改、区域面积、标注重叠和 ssget 选择集。标准或动态块可尝试导出 CSV，与设备表交叉检查。

**限制**：普通图块数量不是 T30 专业设备数量。使用前查看每个程序的兼容性、源码与授权。

[程序目录](https://www.lee-mac.com/programs.html) · [块计数](https://www.lee-mac.com/blockcounter.html) · [选择集经验](https://www.lee-mac.com/ssget.html)

### Autodesk 中文论坛｜看已接受的解答

中文问答。检索时加上版本和具体症状，如 AutoCAD 2024、中文 SHX、外部参照、图层不打印、布局比例。

**限制**：只把讨论帖作为排错线索，优先核对官方帮助；不要把私有 DWG 发到公共论坛。

[中文论坛](https://forums.autodesk.com/t5/autocad-zong-he-zhong-wen-lun-tan/bd-p/autocad-zh-cn)

### 天正暖通操作与风机盘管加新风

视频目录 · 辅助学习。可按章节标题检索风管水力、房间负荷、设备连管及风机盘管加新风。适合先了解操作顺序，再用本机样图练习。

**限制**：仅核到公开视频标题和选集索引，未播放；部分为早期教程，界面和规范以实际环境为准。

[操作选集](https://www.bilibili.com/video/BV1vs4113773) · [风盘与新风](https://www.bilibili.com/video/BV1iooNYbEYJ/)
