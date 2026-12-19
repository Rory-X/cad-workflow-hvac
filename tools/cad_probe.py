"""One plain-CAD smoke test. No project drawing, running desktop, general commands or COM."""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import re
import stat
import subprocess

import workspace_auth as auth


def find_core():
    """Prefer an explicit installation, otherwise require a unique registered console."""
    if os.name != 'nt':
        raise RuntimeError('实机测试需要 Windows。')
    import winreg

    configured = os.environ.get('AUTOCAD_CORE_CONSOLE')
    root = os.environ.get('AUTOCAD_INSTALL_ROOT')
    if configured or root:
        candidates = {Path(configured) if configured else Path(root)/'accoreconsole.exe'}
    else:
        candidates = set()
        def subkeys(key):
            return [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SOFTWARE\Autodesk\AutoCAD') as base:
                for name in subkeys(base):
                    with winreg.OpenKey(base, name) as release:
                        for edition in subkeys(release):
                            try:
                                with winreg.OpenKey(release, edition) as entry:
                                    loc = winreg.QueryValueEx(entry, 'AcadLocation')[0]
                                    path = Path(loc)/'accoreconsole.exe'
                                    if path.is_absolute() and path.is_file():
                                        candidates.add(path)
                            except OSError:
                                continue
        except OSError:
            pass
    if not candidates:
        raise RuntimeError('没有找到支持隔离写入的 CAD 后台引擎。')
    if len(candidates) != 1:
        raise RuntimeError('发现多个 CAD 安装，请指定要使用哪一个。')
    exe = auth.safe_path(candidates.pop(), existing=True)
    auth.check(exe.name.lower() == 'accoreconsole.exe' and exe.is_file() and (exe.parent/'acad.exe').is_file())
    # Do not run a binary from a checkout, project, PATH or the current directory by name.
    ps = Path(os.environ['ProgramFiles'])/'PowerShell/7/pwsh.exe'
    if not ps.is_file():
        ps = Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    command = ("$s=Get-AuthenticodeSignature -LiteralPath $env:CAD_WF_CHECK_EXE; "
               "if($s.Status -ne 'Valid' -or $s.SignerCertificate.Subject -notmatch '(?:^|, )O=\"?Autodesk, Inc\\.'){exit 1}; "
               "if((Get-Service AdskLicensingService -ErrorAction SilentlyContinue).Status -ne 'Running'){exit 2}")
    result = subprocess.run([str(ps), '-NoProfile', '-NonInteractive', '-Command', command],
                            env={**os.environ, 'PSModulePath': str(ps.parent/'Modules'), 'CAD_WF_CHECK_EXE': str(exe)}, stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=25, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode == 2:
        raise RuntimeError('CAD 许可服务未就绪，请先在本机检查许可。')
    auth.check(result.returncode == 0, '无法确认本机 CAD 引擎的来源。')
    return exe


def prepare(**options):
    if importlib.util.find_spec('ezdxf') is None:
        raise RuntimeError('请先补齐项目 Python 依赖。')
    if os.name == 'nt' and importlib.util.find_spec('win32crypt') is None:
        raise RuntimeError('请先补齐 Windows 项目依赖。')
    return auth.propose(find_core(), **options)


def _console(g, source, script, *, readonly):
    folder = g.folder
    auth.check_attempt(g)
    exe = auth.safe_path(g.adapter, existing=True)
    src = auth.safe_path(folder/source, existing=True)
    scr = auth.safe_path(folder/('verify.scr' if readonly else 'write.scr'))
    with scr.open('x', encoding='ascii', newline='\r\n') as stream:
        stream.write(script + '\n_.QUIT\n')
    argv = [str(exe), '/i', str(src), '/s', str(scr)]
    if readonly:
        # Core Console's /readonly support varies by installation. Use an OS-level
        # read-only file and a read-only script instead of claiming a flag was honored.
        src.chmod(stat.S_IREAD)
    # No implicit retry: the first process could have saved before an error or timeout.
    proc = subprocess.run(argv, cwd=folder, stdin=subprocess.DEVNULL, capture_output=True,
                          creationflags=subprocess.CREATE_NO_WINDOW, timeout=90)
    if proc.returncode != 0:
        raise RuntimeError('CAD 后台进程未正常退出。')
    raw = proc.stdout
    return raw.decode('utf-16-le' if b'\x00' in raw[:160] else 'utf-8', 'replace')


def _probe(g):
    import ezdxf
    auth.check_attempt(g)
    auth.check(find_core() == Path(g.adapter), 'CAD 安装已变化。')
    folder = g.folder
    folder.mkdir(parents=True, exist_ok=False)
    auth.safe_path(folder, existing=True)
    seed, result = folder/'seed.dxf', folder/'probe.dwg'
    drawing = ezdxf.new('R2010', units=4)
    drawing.modelspace().add_line((0,0), (100,0))
    with seed.open('x', encoding='ascii') as stream:
        drawing.write(stream)
    before = auth.digest(seed)
    auth.check(set(folder.iterdir()) == {seed})
    # Only fixed strings and an integer generated internally are embedded in the script.
    # Keep the synthetic geometry physically reasonable while remaining deterministic.
    radius = 10 + (int(g.request_id[:8], 16) % 990)
    write = (f'''(entmake '((0 . "CIRCLE") (8 . "0") (10 50.0 25.0 0.0) (40 . {radius}.0)))\n'''
             '''(command "_.SAVEAS" "_2018" (strcat (getvar "DWGPREFIX") "probe.dwg"))''')
    _console(g, 'seed.dxf', write, readonly=False)
    auth.check(auth.digest(seed) == before)
    with auth.safe_path(result, existing=True).open('rb') as stream:
        auth.check(stream.read(11) == b'AC1032'+b'\0'*5 and result.stat().st_size > 1024)
    written = auth.digest(result)
    # A second, read-only process checks both original and new geometry. Split the
    # success marker so a command echo by itself cannot count as a readback.
    check = '\n'.join([
        '''(setq a (ssget "_X" '((0 . "LINE") (410 . "Model"))) b (ssget "_X" '((0 . "CIRCLE") (410 . "Model"))))''',
        '''(setq x (entget (ssname a 0)) y (entget (ssname b 0)))''',
        '''(setq ok (and (= (strcase (getvar "DWGNAME")) "PROBE.DWG") (= 4 (getvar "INSUNITS")) (= 1 (sslength a)) (= 1 (sslength b)) (= 2 (sslength (ssget "_X" '((410 . "Model")))))))''',
        '''(setq ok (and ok (equal (cdr (assoc 10 x)) '(0.0 0.0 0.0) 1e-6) (equal (cdr (assoc 11 x)) '(100.0 0.0 0.0) 1e-6)))''',
        f'''(if (and ok (equal (cdr (assoc 10 y)) '(50.0 25.0 0.0) 1e-6) (= (cdr (assoc 40 y)) {radius}.0)) (princ (strcat "WF_VERIFIED_" "{g.request_id}")))''',
    ])
    msg = _console(g, 'probe.dwg', check, readonly=True)
    marker = 'WF_VERIFIED_' + g.request_id
    # Core Console echoes the evaluated princ result twice on some localized builds;
    # the exact marker cannot be produced by the echoed source expression because
    # the prefix and request id are separate AutoLISP strings. One or more markers
    # therefore proves the branch ran without depending on console echo count.
    auth.check(marker in msg and auth.digest(result) == written
               and auth.digest(seed) == before, '重新打开后图元不匹配。')
    return written


def decide(request_id, decision):
    auth.check(isinstance(request_id, str) and re.fullmatch('[0-9a-f]{32}', request_id))
    if decision == 'decline':
        return auth.decline(request_id)
    auth.check(decision == 'approve', '需要用户对本次申请明确答复。')
    g = auth.consume(request_id)
    try:
        key = _probe(g)
        auth.finish(g, key)
    except Exception as exc:
        try:
            auth.finish(g)
        except PermissionError:
            pass  # concurrent revocation wins
        return dict(status='unknown', cad_write_verified=False, native_t30_write_verified=False,
                    can_retry=False, error=type(exc).__name__,
                    message='本次 CAD 保存或重开核对没有完成。已保留现场，请查状态，不自动重试。')
    return dict(**auth.status(request_id), execution_mode='cad_core_console',
                result=str(g.folder/'probe.dwg'), sha256=key, read_only_reopen=True,
                deliverable_eligible=False, engineering_approved=False)
