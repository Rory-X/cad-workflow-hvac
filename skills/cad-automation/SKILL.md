---
name: cad-automation
description: 针对已选 Windows AutoCAD 的自动化绘图、独立 DXF/DWG 输出和 PDF 校样及 AutoLISP、COM、块属性、图层代码查阅。涉及天正专业对象时须先核查代理实体。
---

# CAD 自动化｜本机适配

默认走 `autocad_hvac` MCP 的受限工具。只读用 `inspect_dwg`；用户要求独立送风校样时用 `make_air_sheet`。选择输入与工程案例的具体步骤见 `CAD_WORKFLOW_ROOT\skills\autocad-hvac\references\routes.md`。自定义技术问题按需查 [Delancy 代码与制图经验摘编](references/delancy.md)，保留 [原许可](references/LICENSE)，示例不能直接视作授权操作或经过本地验证。

- 先查 `cad_versions`，使用唯一选定的已签名 Core Console 和匹配语言。原生主图使用 `deliver_dwg` 和[独立验收](../../versioning/native-dwg.md)。以下只适用于另行请求的普通校样。生成独立的普通 DXF 后再另存 AC1032 DWG，中文强制核对，PDF 使用 `DWG To PDF.pc3` 和匹配当前语言的纸张名。后台日志偶见 GETPFX 或打印戳记日志提示；核实真正输出和图层，不能只看退出码。
- 既有 T30 图含未知对象时，禁止用通用读取器转存母图。若需要新一类绘图动作，先以合成副本做小样，验证单位、坐标系、布局、字体、选区与结果后再处理用户明确允许的副本。先给用户确认缺少的参数。
- 不连接不明确的活动图，不关闭用户已有文档，不注入任意命令，不更改安全加载、信任路径或系统策略。需要交互时明确给出最小人工操作，不能把普通 CAD 图元说成天正智能构件。
