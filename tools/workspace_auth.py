"""Local user decisions for the public CAD workflow. No CAD dependency or MCP grant tool.

The host agent is trusted to relay an actual user decision. This is an application
policy, not a sandbox against programs running as the same OS account. A test
request can start one fixed probe; it is NOT a project authorization. Only a
successful project-mode probe activates that project's expiring grant.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import time

import cad_runtime

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "runs" / ".cad-access-v3"
REQUEST_TTL = 900
MAX_HOURS = 24 * 30


def check(ok, text="授权无效或范围已变化，请重新确认。"):
    if not ok:
        raise PermissionError(text)


def safe_path(value, *, existing=False):
    """Require an absolute local path. Check lexical parents BEFORE resolving."""
    path = Path(value)
    check(path.is_absolute() and '..' not in path.parts and not str(path).startswith(('\\\\', '//')))
    check(not any(ord(c) < 32 or c in '\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069' for c in str(path)))
    for part in (path, *path.parents):
        if part.name:
            check(':' not in part.name and not part.name.endswith((' ', '.')) and not part.is_reserved())
        if os.path.lexists(part):
            st = part.lstat()
            check(not part.is_symlink() and not getattr(st, 'st_file_attributes', 0) & 1024,
                  '工作路径包含链接或重解析点。')
            if part != path:
                check(part.is_dir())
            elif not part.is_dir():
                check(part.is_file() and st.st_nlink == 1)
    check(path.resolve(strict=existing) == path)
    return path


def digest(path):
    with safe_path(path, existing=True).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _directory_id(path):
    p = safe_path(path, existing=True)
    check(p.is_dir() and p != Path(p.anchor), '请指定项目工作副本目录，不要选择整个磁盘。')
    st = p.stat()
    return f'{st.st_dev}:{st.st_ino}'


def _output(project, output):
    p = safe_path(project, existing=True)
    q = safe_path(output)
    check(q != p and q.is_relative_to(p) and (not q.exists() or q.is_dir()), '请选择项目内独立的输出子目录。')
    check(not q.is_relative_to(ROOT) and not ROOT.is_relative_to(q) or q.is_relative_to(ROOT / 'runs' / 'onboarding'),
          '项目输出不能覆盖引擎、内部任务或授权目录。')
    return q


@dataclass(frozen=True)
class Grant:
    request_id: str
    mode: str
    project: str
    project_id: str
    output: str
    native: bool
    hours: int
    issued: int
    adapter: str
    adapter_sha256: str
    runtime_id: str

    @property
    def folder(self):
        return Path(self.output) / ('cad-test-' + self.request_id)

    @property
    def binding(self):
        return hashlib.sha256(self.request_id.encode('ascii')).hexdigest()

    def validate(self):
        check(re.fullmatch('[0-9a-f]{32}', self.request_id) and self.mode in ('test', 'project'))
        check(type(self.native) is bool and type(self.hours) is int and type(self.issued) is int)
        check(self.mode == 'project' and 1 <= self.hours <= MAX_HOURS or
              self.mode == 'test' and not self.native and self.hours == 0)
        check(_directory_id(self.project) == self.project_id, '项目目录已被替换。')
        _output(self.project, self.output)
        check(re.fullmatch('[0-9a-f]{64}', self.adapter_sha256))
        check(self.runtime_id == cad_runtime.binding(self.adapter, self.native),
              '主机、版本、配置或插件已变化，请重新选择并授权。')

    def question(self):
        text = ('是否确认本机 CAD 许可可用于本次测试，并允许在隔离测试目录中新建一张测试图，'
                '在合成样图上添加一个圆、保存 DWG，再只读重开核对一次？不打开你的图纸。')
        if self.mode == 'test':
            return text + ' 本次仅测试，不授权工程改图。'
        text += (f' 测试通过后，另允许在当前项目工作副本范围内持续作业 {self.hours} 小时，'
                 '只读源文件，向项目输出目录保存新版本，可随时撤销。')
        if self.native:
            text += ' 包括在许可有效、独占且没有其他文档的专业 CAD 中修改工作副本、保存关闭和只读重开。'
        return text


@contextmanager
def _store(*, create=False):
    """Keep decisions in a private runtime DB, never in a project-supplied JSON file."""
    home = safe_path(STATE)
    db = safe_path(home / 'decisions.sqlite3')
    if create:
        home.mkdir(mode=0o700, parents=True, exist_ok=True)
        safe_path(home, existing=True)
    elif not db.is_file():
        raise PermissionError('尚无授权，请先向用户申请。')
    for suffix in ('-journal', '-wal', '-shm'):
        safe_path(str(db) + suffix)
    con = sqlite3.connect(db, timeout=5)
    try:
        con.row_factory = sqlite3.Row
        con.execute('PRAGMA trusted_schema=OFF')
        with con:
            con.execute('BEGIN IMMEDIATE')
            if create:
                con.execute('''CREATE TABLE IF NOT EXISTS grants (
                   id TEXT PRIMARY KEY, payload BLOB NOT NULL, state TEXT NOT NULL,
                   started INTEGER, expires INTEGER, output_id TEXT, result_hash TEXT)''')
                con.execute('''CREATE TABLE IF NOT EXISTS imports (
                   source TEXT PRIMARY KEY, grant_id TEXT, original TEXT, sha TEXT)''')
                con.execute('''CREATE TABLE IF NOT EXISTS deliveries (
                   job TEXT PRIMARY KEY, grant_id TEXT, receipt_hash TEXT)''')
            yield con
    finally:
        con.close()


def _pack(g):
    payload = json.dumps(asdict(g), ensure_ascii=False, sort_keys=True).encode()
    if os.name == 'nt':
        import win32crypt
        return win32crypt.CryptProtectData(payload, 'CAD Workflow', str(STATE).encode(), None, None, 1)
    return payload  # portable offline tests only; live CAD requires Windows


def _unpack(row):
    check(row is not None, '找不到这次申请。')
    data = row['payload']
    if os.name == 'nt':
        import win32crypt
        data = win32crypt.CryptUnprotectData(data, str(STATE).encode(), None, None, 1)[1]
    g = Grant(**json.loads(data))
    check(g.request_id == row['id'])
    return g


def _row(con, request_id):
    return con.execute('SELECT * FROM grants WHERE id=?', (request_id,)).fetchone()


def propose(adapter, *, project_root=None, output_root=None, project_session=False,
            allow_native_cad=False, hours=8):
    check(type(project_session) is bool and type(allow_native_cad) is bool)
    check(not allow_native_cad or project_session, '仅测试不能获得工程原生写入权限。')
    check(not project_session or project_root, '持续作业需明确项目工作副本。')
    check(type(hours) is int and 1 <= hours <= MAX_HOURS)
    project = safe_path(project_root if project_root is not None else ROOT, existing=True)
    if project_session:
        check(not ROOT.is_relative_to(project), '请指定独立的项目工作副本，而不是引擎目录。')
    output = _output(project, output_root or (project / 'agent-output' if project_root is not None
                                              else ROOT / 'runs' / 'onboarding'))
    adapter = safe_path(adapter, existing=True)
    g = Grant(secrets.token_hex(16), 'project' if project_session else 'test', str(project),
              _directory_id(project), str(output), allow_native_cad, hours if project_session else 0,
              int(time.time()), str(adapter), digest(adapter), cad_runtime.binding(adapter, allow_native_cad))
    g.validate()
    with _store(create=True) as con:
        con.execute('INSERT INTO grants(id,payload,state) VALUES (?,?,?)', (g.request_id, _pack(g), 'pending'))
    return dict(status='awaiting_user', request_id=g.request_id, question=g.question(),
                mode=g.mode, runtime_id=g.runtime_id, valid_seconds=REQUEST_TTL, cad_write_verified=False)


def consume(request_id):
    """After an explicit yes: reserve this attempt *before* any file/CAD operation."""
    with _store() as con:
        row = _row(con, request_id)
        check(row is not None and row['state'] == 'pending', '申请不存在或已处理，请查状态，不要重试。')
        g = _unpack(row)
        g.validate()
        now = int(time.time())
        check(0 <= now - g.issued < REQUEST_TTL, '本次申请已过期。')
        check(not os.path.lexists(g.folder) and digest(g.adapter) == g.adapter_sha256, '测试目标或 CAD 已变化。')
        con.execute("UPDATE grants SET state='started', started=? WHERE id=?", (now, request_id))
    return g


def check_attempt(g):
    with _store() as con:
        r = _row(con, g.request_id)
        check(_unpack(r) == g and r['state'] == 'started' and 0 <= time.time()-r['started'] < 300,
              '测试已取消或超时，保留现场。')
        g.validate()
        check(digest(g.adapter) == g.adapter_sha256)
        safe_path(g.folder)


def finish(g, result_hash=None):
    with _store() as con:
        row = _row(con, g.request_id)
        check(_unpack(row) == g and row['state'] == 'started')
        if result_hash is None:
            con.execute("UPDATE grants SET state='unknown' WHERE id=?", (g.request_id,))
            return
        g.validate()
        now = int(time.time())
        check(0 <= now-row['started'] < 300 and digest(g.folder/'probe.dwg') == result_hash)
        if g.mode == 'project':
            con.execute("UPDATE grants SET state='replaced' WHERE state='active'")
        con.execute('UPDATE grants SET state=?, expires=?, output_id=?, result_hash=? WHERE id=?',
                    ('active' if g.mode == 'project' else 'tested', now + g.hours*3600,
                     _directory_id(g.output), result_hash, g.request_id))


def revoke(request_id):
    with _store() as con:
        row = _row(con, request_id)
        check(row is not None)
        check(row['state'] in ('active', 'started'), '这次申请已经结束。')
        con.execute("UPDATE grants SET state='revoked' WHERE id=?", (request_id,))
    return dict(status='revoked', active=False)


def decline(request_id):
    with _store() as con:
        row = _row(con, request_id)
        check(row is not None)
        check(row['state'] == 'pending', '这次申请已经处理，不能再拒绝。')
        con.execute("UPDATE grants SET state='declined' WHERE id=?", (request_id,))
    return dict(status='declined', active=False)


def _active(row):
    check(row is not None and row['state'] == 'active', '尚无有效项目授权。')
    g = _unpack(row)
    g.validate()
    check(g.mode == 'project' and row['result_hash'] and row['started'] <= time.time() < row['expires']
          and row['expires'] <= row['started'] + g.hours*3600 + 300, '项目授权已过期或无效。')
    check(digest(g.adapter) == g.adapter_sha256 and digest(g.folder/'probe.dwg') == row['result_hash'],
          '已验证的控制台或证据发生变化。')
    check(_directory_id(g.output) == row['output_id'], '输出目录已被替换。')
    return g


def status(request_id=None):
    if not (STATE/'decisions.sqlite3').exists():
        return dict(status='missing', active=False)
    with _store() as con:
        row = (_row(con, request_id) if request_id is not None else
               con.execute("SELECT * FROM grants WHERE state='active'").fetchone())
        if not row:
            return dict(status='missing', active=False)
        g = _unpack(row)
        state = row['state']
        if state == 'pending' and not 0 <= time.time()-g.issued < REQUEST_TTL:
            state = 'expired'
        if state == 'tested':
            g.validate()
            check(digest(g.folder/'probe.dwg') == row['result_hash'])
        if state == 'active':
            if time.time() >= row['expires']:
                state = 'expired'
            else:
                _active(row)
        return dict(status=state, active=state == 'active', mode=g.mode, request_id=g.request_id, runtime_id=g.runtime_id,
                    project_root=g.project if g.mode == 'project' else None, output_root=g.output,
                    expires_at_s=row['expires'] if g.mode == 'project' else None,
                    native_allowed=state == 'active' and g.native, active_document_write=False,
                    cad_write_verified=bool(row['result_hash']) and state in ('tested','active'),
                    native_t30_write_verified=False, can_retry=False)


def require_project(*, source=None, output=None, binding=None, native=False):
    """Read sources only within the grant. Writes always use its dedicated subtree."""
    with _store() as con:
        g = _active(con.execute("SELECT * FROM grants WHERE state='active'").fetchone())
        check(binding is None or g.binding == binding, '项目授权已切换，请重新规划。')
        check(not native or g.native, '本次授权不包括原生构件写入。')
        if output is not None:
            p = safe_path(output)
            check(p.is_relative_to(Path(g.output)), '只允许写入授权输出目录。')
        if source is not None:
            p = safe_path(source, existing=True)
            check(p.is_file() and p.suffix.lower() == '.dwg')
            if not p.is_relative_to(Path(g.project)):
                item = con.execute('SELECT * FROM imports WHERE source=? AND grant_id=?',
                                   (str(p), g.request_id)).fetchone()
                check(item is not None, '输入不在当前项目范围内。')
                original = safe_path(item['original'], existing=True)
                check(original.is_relative_to(Path(g.project)) and digest(original) == item['sha'] == digest(p),
                      '项目源文件或登记副本已变化。')
    return g


def delivery_key(grant, job_id, *, fingerprint_file=None):
    """Trusted engine store only. Never import a decision from an exported receipt."""
    with _store() as con:
        check(_active(_row(con, grant.request_id)) == grant and grant.native)
        if fingerprint_file is not None:
            check(re.fullmatch("[0-9a-f]{64}", fingerprint_file))
            con.execute("INSERT INTO deliveries VALUES (?,?,?)", (job_id, grant.request_id, fingerprint_file))
        row = con.execute("SELECT receipt_hash FROM deliveries WHERE job=? AND grant_id=?",
                          (job_id, grant.request_id)).fetchone()
        check(row, "缺少本次验收的可信记录。")
        return row["receipt_hash"]


def import_copy(source):
    """Materialize just one user-selected DWG for the restricted inbox adapter."""
    p = safe_path(source, existing=True)
    g = require_project(source=p, native=True)
    check(p.is_relative_to(Path(g.project)) and 0 < p.stat().st_size <= 64 * 1024**2)
    key = digest(p)
    dest = safe_path(ROOT/'inbox'/('wf-'+secrets.token_hex(10))/'source.dwg')
    dest.parent.mkdir(parents=True, exist_ok=False)
    _copy_new(p, dest, key)
    with _store() as con:
        check(_active(_row(con,g.request_id)) == g)
        con.execute('INSERT INTO imports VALUES (?,?,?,?)', (str(dest), g.request_id, str(p), key))
    return dict(source=str(dest), source_sha256=key, can_write=False)


def _copy_new(src, dest, key):
    with safe_path(src, existing=True).open('rb') as a, safe_path(dest).open('xb') as b:
        shutil.copyfileobj(a,b)
        b.flush()
        os.fsync(b.fileno())
    check(digest(dest) == key == digest(src), '版本已变化，副本未核实。')


def export_verified(source, job_dir, binding, key, *, native):
    """Engine-owned runs/ is a spool, not an authorization for every job there."""
    check(job_dir.parent == ROOT/'runs' and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}', job_dir.name),
          '内部任务目录不在受控 runs 根目录。')
    g = require_project(source=source, binding=binding, native=native)
    dest = Path(g.output)/(job_dir.name+'.dwg')
    require_project(output=dest, binding=binding, native=native)
    _copy_new(job_dir/'result.dwg', dest, key)
    require_project(output=dest, binding=binding, native=native)
    return str(dest)
