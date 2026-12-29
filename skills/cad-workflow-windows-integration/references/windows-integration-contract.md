# Windows 接入契约

## 固定检查顺序

1. 路径解析与文件身份：`Path.resolve()`、拒绝重解析点和非预期符号链接。
2. Git/源码状态：记录 `HEAD`、分支、标签、工作树差异；不要把未提交修改默认为稳定版本。
3. Python 运行时：优先 `CAD_WORKFLOW_ROOT/venv/Scripts/python.exe -I -B -X utf8`；验证 `sys.flags.isolated`、`dont_write_bytecode`、UTF-8 模式和解释器绝对路径。
4. 依赖包：按锁文件和实际 import 分列；版本缺失或包名映射失败要报告，不要自动升级。
5. 运行 `authorize_project.py --versions` 或 MCP `cad_versions`，按[交付矩阵](../../../versioning/native-dwg.md)检查宿主、语言、配置、ARX、INI、接口、ACadSharp 和隐藏执行入口。多套组合由用户选择，授权随环境变化失效。
6. agent/MCP：技能可见性、`tools/server.py` 导入、`t30_native/reader.py --list`、`cad_doctor`，不附着活动图。
7. 仅处理项目授权副本，先核源文件和依赖，再读取、绑定、复算。主图走 `deliver_dwg`。只有独立试改重开和 `dwg_delivery_status` 均通过才报告对应范围的证据。

## Windows 安全要求

- 非交互 PowerShell 使用项目规定的隐藏入口：`<LOCAL_USER_HOME>/.codex/bin/hidden-shell/pwsh.exe`，`login=false`，`tty=false`。
- Python `subprocess` 使用参数数组，不拼接命令字符串；Windows 子进程设置 `CREATE_NO_WINDOW`。
- 不启动可见终端、不抢桌面焦点、不用浏览器或屏幕坐标替代原生 CAD 证据。
- 任何可能改变 DWG、进程、注册表、用户配置或项目目录的动作都必须转为显式授权流程。

## 失败分级

| 现象 | 级别 | 处理 |
|---|---|---|
| 项目根目录不存在、路径发生重解析、关键源码缺失 | `blocked` | 停止所有 CAD/图纸动作 |
| 依赖包缺失或 `reader.py` 自锁失败 | `blocked`（离线可继续） | 记录精确错误；不删文件、不改 PIN 绕过 |
| AutoCAD/T30 缺失但源码和离线测试可用 | `partial` | 可做离线审查，不宣称端到端接入 |
| 活动图 dirty、PID/文档不唯一、许可状态未知 | `unknown` 或 `blocked` | 保留现场，停止写入和重开 |
| 图纸字段或设计输入缺失 | `partial` | 列 `missing`，不补零、不猜房号/标高/风向 |
