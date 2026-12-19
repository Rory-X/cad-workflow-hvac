# 1.18.0 · 多室改量、标注与存图复核

### 1. 如何检查

- 在隐藏非交互环境运行 `CAD_WORKFLOW_ROOT/venv/Scripts/python.exe -I -B -X utf8 CAD_WORKFLOW_ROOT/validation/releases/flow-1_18-20261214/verify_installation.py`。`verified`、`registration_unchanged`、`h14_disk_evidence_intact` 必须为真，`h15_folder_exists` 必须为假。只校磁盘，不接触 CAD 或改变配置。任何问题保留现场，停止动作，不自动修复或放宽检查。
- 新注册连接核 `cad_doctor.stage.flow.version=1.18.0`，`first=t30_flow_review`、`compare=t30_flow_compare`、`read_only=11`。保留 `stage.notes.version=1.17.0`、`stage.host_identity.version=1.16.0` 和 `stage.intent_replay.version=1.16.1`。主服务 131 个工具，120 个声明只读，原来 11 个动作签名不增加、不放宽。当前连接未更新不代表已加载新服务；不需要重启 CAD。备用 `tools/t30_multizone/reader.py --list` 列七项，`tools/t30_dimchain/reader.py --list` 列四项。
- 只读复核：`validation/t30_checkpoint/protocol.py`，`validation/t30_multizone/test_handoff.py` 与 `validation/t30_multizone/handoff_rpc.py --registered`。去掉 `--registered`，先用主服务取得原来源票据，再以独立连接核对。三版尺寸链协议需另有批准的工作副本和各自完整摘要。`proof/` 文件为候选阶段留存的只读证据，不是用户项目原生写入结果。

### 2. 运行边界与版本

- 上版 273 项、纳入已独立验证的 21 项、新增 4 项合计 298 项，169 项为执行依赖。原字节备份 42 项；以 `baseline.json`、`installed.json`、`replaced.json`、`added.json` 和 `backup/` 为准。三份只读引导程序校验同一规范化清单，对自身、另两份程序以及 `t30_circuit/reader.py`、`t30_engine/jobs.py` 共五处摘要位作复核。每个入口仍核文件本身。不得手改清单或删除依赖校验。
- `t30_multizone` 升至 `multizone-0.2.0`。同室多口余数并列改用实际 WCS 顺序，不再按句柄。0.1 方案与局阻包不能复用。`t30_flow_review` 只合并明确指定的末端风量，`t30_flow_compare` 只核同源磁盘差异。联动试算的几何、原尺寸文字线索、风量文字建议及机外压力比较均不是现场操作许可。不能把原生历史单项回执当新联动、选集、改径或工程验收。
- H14 原任务永久中止封存，不得再次准备、执行、关闭工作文档、补写、换目录或修改回执；H15 仍缺前序验收及本次许可。软件回退须另获批准并在无在办任务、隔离客户端后操作。先在独立位置按 `replaced.json` 和 `backup/` 验原字节，保留 `added.json` 中新增程序但隔离出运行路径；最后还原 `tools/t30_engine/jobs.py` 并核上版 1.17.0 及当时的两个独立入口。不得在运行目录强制切分支、重打标签、回滚 `runs`、恢复已消耗请求或覆盖工作图。
