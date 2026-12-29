"""Bounded access for the workstation. All process invocations use fixed lists, no command string."""
from pathlib import Path
import hashlib,subprocess,re,os,shutil,unicodedata,json,datetime,uuid,importlib.metadata,sys
from eng import BASE,require
import cad_runtime
PROJECT=BASE/'projects/SampleProject'
SHELL=next((p for p in (Path.home()/'.codex/bin/hidden-shell/pwsh.exe',Path('POWERSHELL_INSTALL_ROOT/pwsh.exe'),Path(shutil.which('pwsh') or '')) if p.name and p.is_file()),Path('POWERSHELL_INSTALL_ROOT/pwsh.exe'));SCAN=BASE/'skills/autocad-tangent-inspect/scripts/Inspect-Dwg.ps1'
read=lambda f:json.loads(Path(f).read_text('utf-8-sig'))
def write(f,data):
    f=Path(f)
    with f.open('x',encoding='utf-8') as stream:json.dump(data,stream,ensure_ascii=False,indent=2,allow_nan=False)
    return str(f)

def digest(f):
    with f.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()

def pick(s,ext):
    require(isinstance(s,str) and len(s)<500 and '\x00' not in s and '\n' not in s and '\r' not in s,'本地文件名无效')
    if s=='SampleProject' and ext in {'.dwg','.xlsx'}:p=PROJECT/('building.dwg' if ext=='.dwg' else 'air-v3.xlsx')
    elif s.startswith('sample:') and ext=='.dwg' and s[7:] in read(BASE/'kb/source/dwg-hashes.json'):p=cad_runtime.select(True).hvac.root/'Samples'/s[7:]
    else:
        require(Path(s).is_absolute() and '..' not in Path(s).parts,'请用本机允许目录的绝对路径或登记别名。')
        p=Path(s)
    require(p.suffix.lower()==ext and not p.is_reserved(),'文件类型不匹配')
    allow=[BASE/'inbox',BASE/'projects',BASE/'runs',BASE/'cases']
    if not any(p.is_relative_to(d) for d in allow):
        allow.append(cad_runtime.select(True).hvac.root/'Samples')
    require(any(p.is_relative_to(d) for d in allow),'文件未在允许目录，请先复制到工作区 inbox')
    for a in [*reversed(p.parents),p]:
        require(not (getattr(a.lstat(),'st_file_attributes',0)&1024),'拒绝重解析路径')
    p=p.resolve(strict=True);require(any(p.is_relative_to(d) for d in allow) and p.is_file() and p.stat().st_size<=100*1024**2,'输入超出本工具范围')
    return p

def scan(source,find_text='',layer='',full=False):
    src=pick(source,'.dwg');before=digest(src); require(isinstance(find_text,str) and len(find_text)<=80 and (not find_text or not find_text.startswith('-')) and not any(ord(c)<32 or c=='"' for c in find_text),'检索词包含不支持的字符')
    command=[str(SHELL),'-NoProfile','-NonInteractive','-File',str(SCAN),'-Drawing',str(src),'-ReaderDll',str(BASE/'bin/ACadSharp.dll'),'-Json']
    if find_text:command+=['-FindText',find_text]
    proc=subprocess.run(command,capture_output=True,stdin=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW,timeout=90,cwd=BASE)
    if proc.returncode:raise RuntimeError('读取失败（文件被锁、无效、环境不符或读取器不支持），未回写。'+proc.stderr.decode('utf-8','replace')[-320:])
    out=json.loads(proc.stdout.decode('utf-8-sig'));require(out['sha256'].lower()==before==digest(src),'读取时输入发生变化，结果作废。')
    require(out['totalRecords']==sum(sum(a.values()) for a in out['topLevelByLayer'].values()),'顶层分组不一致')
    out['unchanged']=True
    if full:return out
    resp={k:out[k] for k in ['name','sha256','dwgVersion','totalRecords','unknownRecords','tchRecords','textMatchCount','scope','caution','unchanged']}
    if find_text:resp['textSample']=out['textSample'][:12]
    resp['layerCount']=len(out['layerDefinitions']); resp['layerNames']=out['layerDefinitions'][:100];resp['sampled']=len(out['layerDefinitions'])>100 or out['textMatchCount']>12 or len(out['unknownClasses'])>60
    resp['classes']=[{k:r[k] for k in ['className','records','exampleHandleHex']} for r in out['unknownClasses'][:60]]
    if layer:resp['requestedLayer']={'name':layer,'defined':layer in out['layerDefinitions'],'recordTypes':out['topLevelByLayer'].get(layer,{}),'classes':{r['className']:r['layers'][layer] for r in out['unknownClasses'] if layer in r['layers']}}
    return resp

def index_search(query,section='',limit=7):
    def norm(s):return unicodedata.normalize('NFKC',s).casefold().strip()
    require(isinstance(query,str) and len(query)<161 and type(limit)==int and 1<=limit<=20,'关键词过长或返回条数不在 1–20')
    rows=read(BASE/'kb/catalog.json');keys=norm(query).split();found=[]
    for r in rows:
        if section and norm(section) not in norm(r['section']):continue
        text=norm(' '.join(str(x) for x in r.values())); hot=[norm(r.get(k,'')) for k in ('title','cmd','alias','tag','search')]
        if not all(k in text for k in keys):continue
        score=sum(300 if k in hot[:3] else 70 if k in hot[0] else 25 if k in hot[3] else 10 if k in hot[4] else 1 for k in keys)
        item={k:v for k,v in r.items() if k not in ('search','extra')}
        if 'cmd' in r:item['evidence']=f"TCH.TMN:{r['menu']} / acad.pgp:{r['pgp']}（菜单和别名，不表示已执行）"
        if r.get('extra'):item['evidence']='\n'.join([s for s in r['extra'].splitlines() if any(k in norm(s) for k in keys)][:3])[:650]
        found.append((score,item))
    return {'hits':len(found),'items':[o for _,o in sorted(found,key=lambda x:-x[0])[:limit]],'index':str(BASE/'kb/index.html')}

def doctor():
    import cad_interfaces
    runtime=cad_interfaces.report()
    paths=[SHELL,SCAN,BASE/'bin/ACadSharp.dll',BASE/'kb/index.html']
    prof=len(runtime["native_candidates"])==1
    selected=runtime["native_candidates"][0] if prof else {}
    legacy=selected.get("release")=="24.3" and selected.get("profile")=="THvac30V1"
    snapshot=PROJECT/'source.json'
    if snapshot.is_file():
        files=read(snapshot);bad=[n for n,v in files.items() if not (PROJECT/n).is_file() or digest(PROJECT/n)!=v['sha256']]
        snapshot_state='verified' if not bad else 'changed'
    else:
        bad=[];snapshot_state='not_present'
    lib=BASE/'bin/ACadSharp.dll';hash_ok=lib.exists() and digest(lib)=='35dd60d4f18ac6eedf5caf70e279ec572b34548993aaf2b50c8a2bdeaa4ef1f5'
    catalog=BASE/'kb/catalog.json';rows=read(catalog) if catalog.is_file() else [];skills=sorted(f.parent.name for f in (BASE/'skills').glob('*/SKILL.md'))
    packages={}
    for name in ['mcp','ezdxf','python-hvac','psychrolib','openpyxl','PyMuPDF']:
        try: packages[name]=importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError: packages[name]=None
    return dict(missing=[str(p) for p in paths if not p.exists()],profile_detected=prof,profile_R243_THvac30V1=legacy,runtime=runtime,reader_hash_ok=hash_ok,project_snapshot_state=snapshot_state,project_snapshot_changed=bad,skills=skills,kb_items=len(rows),menu_items=sum('cmd' in row for row in rows),kb_catalog_state='verified' if catalog.is_file() else 'not_present',packages=packages,backend='See runtime candidates and scoped evidence. No active document takeover.')

def rundir():
    runs=BASE/'runs';require(not runs.is_junction() and not runs.is_symlink() and runs.resolve()==runs and BASE.resolve()==BASE,'拒绝不明确的输出目录')
    runs.mkdir(exist_ok=True);path=runs/(datetime.datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:9]);path.mkdir(exist_ok=False);return path

def core(folder,stem,input_file,commands):
    import workspace_auth as auth
    from cad_probe import find_core
    grant=auth.require_project()
    choice=cad_runtime.select()
    engine=find_core()
    require(engine==choice.console==Path(grant.adapter),'CAD 组合不一致')
    auth.safe_path(input_file,existing=True)
    require(folder.parent==BASE/'runs' and folder.resolve()==folder and input_file.parent==folder and input_file.is_file() and not input_file.is_symlink(),'只允许本轮新建的输出文件')
    require(engine.exists() and stem in ('save','plot'),'引擎不可用或动作未登记')
    scr=folder/(stem+'.scr');log=folder/(stem+'.log');err=folder/(stem+'.err');require(not scr.exists() and not log.exists(),'不可复用任务目录')
    with scr.open('xb') as f:f.write(('\r\n'.join(commands)+'\r\n').encode('gbk' if choice.language=='zh-CN' else 'utf-8'))
    with log.open('xb') as a,err.open('xb') as b:
        auth.require_project(binding=grant.binding)
        p=subprocess.run([str(engine),'/i',str(input_file),'/s',str(scr),'/l',choice.language],stdout=a,stderr=b,stdin=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW,timeout=100,cwd=folder)
    msg=log.read_bytes().decode('utf-16-le','replace');require(p.returncode==0 and '未知命令' not in msg and 'unknown command' not in msg.lower() and '_.QUIT' in msg,'后台 CAD 没有完成任务；检查 '+str(log))
    notices=[]
    if 'GETPFX' in msg:notices.append('后台 CAD 启动时报告 GETPFX，校样只使用普通图元，不依赖该天正功能。')
    if '戳记日志' in msg:notices.append('CAD 未能追加打印戳记日志。PDF 独立检查页数、图幅与内容。')
    return notices
