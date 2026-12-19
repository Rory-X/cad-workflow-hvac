# 接入健康报告字段

建议输出 JSON，供 agent 交接和人工复核：

```json
{
  "schema": "cad-workflow-windows-integration.v1",
  "summary": {"status": "ready|partial|blocked|unknown", "project_root": "CAD_WORKFLOW_ROOT"},
  "source_revision": {"branch": "main", "head": "...", "dirty": false, "tags": ["v1.18.0"]},
  "environment": {
    "os": {}, "python": {}, "dependencies": {}, "autocad": {}, "t30": {}, "reader": {}
  },
  "agent_integration": {
    "agent_identity": {}, "skill": {}, "server_import": {}, "native_reader": {}, "cad_doctor": {}
  },
  "drawing_scope": {"authorized_paths": [], "sha256": [], "unread_paths": [], "sensitivity": "project_data|sample|none"},
  "engineering_feedback": [{"id": "", "category": "", "evidence_layer": "", "status": "", "missing": [], "next_action": ""}],
  "next_actions": [],
  "refusal_reasons": []
}
```

## 状态写法

- `ready` 只表示接入证据闭合，不表示设计合规或可直接写图。
- `partial` 代表离线/源码链可用但宿主、授权副本或工程输入未齐。
- `blocked` 代表继续执行会越过安全或证据边界。
- `unknown` 代表证据冲突或无法稳定读取，不能降级为通过。

## 证据层级

`source_static`、`offline_simulation`、`disk_dwg`、`native_reopen`、`live_cad_readonly`、`field_or_approval`。报告中的每个工程问题都必须有一个证据层级和来源路径/摘要；没有证据就列 `missing`。
