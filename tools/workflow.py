"""Workstation entry point. Offline unless Autodesk itself requests its normal licensing checks."""
from pathlib import Path
import argparse,sys,json
sys.path.insert(0,str(Path(__file__).resolve().parent))
from eng import ducts,water,thermo,peak,v3,require
from localcad import BASE,PROJECT,read,write,digest,pick,scan,doctor,index_search

def run_SampleProject():
    checks=doctor()
    require(not checks['missing'] and not checks['project_snapshot_changed'] and checks['reader_hash_ok'],'安装环境或示例项目副本变更，请先运行 doctor 并比对来源。')
    src=scan('SampleProject','办公室','通风空调系统');src.pop('textSample',None)
    x=pick('SampleProject','.xlsx');before=digest(x);cfg=v3(x);calc=ducts(cfg);require(before==digest(x),'工作簿变化')
    refs=[index_search(k,'天正命令',1)['items'][0] for k in ['FGHZ','BZFK','FGSL','BJ','SGSL','FYFQ','FPYJS']]
    from sheet import deliver
    res=deliver(cfg); folder=Path(res['folder']);require(before==digest(x) and src['sha256'].lower()==digest(pick('SampleProject','.dwg')),'原始输入已经变化，须重新核对。')
    write(folder/'context.json',{'dwg':src,'v3_sha256':before,'command_sources':refs,'project_scope':str(PROJECT/'brief.md')})
    types=src['requestedLayer']['recordTypes'];lines=['# 示例项目办公楼｜送风工作流核对单','', '**用途：本机工作流验证，不是施工图。** 这张系统示意图按 V3 讨论表生成，不是从建筑原图自动复原的管线，也没有写入原图。','', '## 1. 输入与范围','',f"- DWG：{src['layerCount']} 个图层定义，模型空间顶层读到 {src['totalRecords']:,} 条记录。通风空调系统层共 {sum(types.values())} 条："+'，'.join(f'{k} {v}' for k,v in types.items())+'。',f"- 顶层天正类 {src['tchRecords']} 条；包含“办公室”的文本 {src['textMatchCount']} 条。这里只是匹配数，不能当作房间数量；块、布局或外参未展开。",'- Excel：取自《示例项目办公建筑_风管渐缩与冷量核对_v3.xlsx》的“风管渐缩试算”输入，不读公式结果作为设计依据。两份工作副本读取前后哈希一致。','', '## 2. 计算与校样','',f"- 合计风量：{calc['flow_m3h']:g} m³/h。前段采用干管限速，最后一段直送按支管限速。机外静压：**{calc['pressure']}**。",'- 试算表中每条路径按独立完整阻力比较，不能累加并联路径。','', '| 管段 | 风量 m³/h | 限速 m/s | 净宽 × 净高 mm | 实际 m/s |','|---|---:|---:|---:|---:|']
    for s in calc['segments']:lines.append('| {id} | {flow_m3h:g} | {limit_ms:g} | {width_mm} × {height_mm} | {actual_ms:.2f} |'.format(**s))
    lines+=['',f"- 已另存 [DWG](air.dwg)、[DXF](air.dxf)、[A3 PDF](air.pdf)，并回读 {res['check']['modelspace_records']} 个普通模型空间对象；试算表见 [CSV](segments.csv)。",'- [输入](inputs.json) · [计算细节](result.json) · [图层和命令出处](context.json) · [输出核验](verify.json)','', '## 3. 未决条件','']+['- '+x for x in res['unresolved']]+['- 待确认设备静压曲线、检修净空、回流路径、噪声与新风需求；额定冷量不能单独证明多房间送风可用。','- 地下车库与机房防排烟另核用途、分隔与补风，不把本次空调送风试算套作消防计算。','', '## 4. 天正复核入口','']+[f"- `{x['alias']}` {x['title']}：{x['evidence']}" for x in refs]+['','### 后台环境记录','']+['- '+s for s in res['check']['startup_notices']]
    report=folder/'核对单.md'; report.write_text('\n'.join(lines)+'\n',encoding='utf8');res['report']=str(report);res['source_unchanged']=True;return res

def cli():
    parser=argparse.ArgumentParser(description='本机暖通校核与独立出图');sub=parser.add_subparsers(dest='mode',required=True)
    for m in ['doctor','SampleProject']:sub.add_parser(m)
    sub.add_parser('versions')
    delivery=sub.add_parser('deliver')
    delivery.add_argument('source',type=Path)
    delivery.add_argument('--generation',choices=('20V10','30V1'))
    sub.add_parser('delivery-status').add_argument('job_id')
    for phase in ('delivery-challenge','delivery-verify'):
        p=sub.add_parser(phase)
        p.add_argument('job_id')
        p.add_argument('--review-sha256',required=True)
        p.add_argument('--pid',type=int,required=True)
        p.add_argument('--basis',required=True)
        p.add_argument('--license-confirmed',dest='confirmed',action='store_true')
        if phase=='delivery-verify':
            p.add_argument('--challenge-sha256',required=True)
            p.add_argument('--approve-trial',action='store_true')
    a=sub.add_parser('search');a.add_argument('query');a.add_argument('--section',default='');a.add_argument('--limit',type=int,default=7)
    a=sub.add_parser('inspect');a.add_argument('source');a.add_argument('--find',default='');a.add_argument('--layer',default='');a.add_argument('--full',action='store_true')
    for m in ['air','water','state','peak','sheet','v3']:sub.add_parser(m).add_argument('source')
    x=parser.parse_args();m=x.mode
    if m=='doctor':return doctor()
    if m=='versions':
        from cad_interfaces import report
        return report()
    if m=='deliver':
        from dwg_delivery import package
        return package(x.source,x.generation)
    if m=='delivery-status':
        from dwg_delivery import status
        return status(x.job_id)
    if m in ('delivery-challenge','delivery-verify'):
        import native_acceptance
        fn=native_acceptance.verify if m=='delivery-verify' else native_acceptance.challenge
        return fn(**{k:v for k,v in vars(x).items() if k!='mode'})
    if m=='search':return index_search(x.query,x.section,x.limit)
    if m=='inspect':return scan(x.source,x.find,x.layer,x.full)
    if m=='SampleProject':return run_SampleProject()
    if m=='v3':return ducts(v3(pick(x.source,'.xlsx')))
    p=pick(x.source,'.json');require(p.stat().st_size<1000000,'JSON 过大');payload=read(p)
    if m=='sheet':
        from sheet import deliver
        return deliver(payload)
    if m=='state':return thermo(**payload)
    return {'air':ducts,'water':water,'peak':peak}[m](payload)
if __name__=='__main__':
    try:print(json.dumps(cli(),ensure_ascii=False,indent=2,allow_nan=False))
    except Exception as exc:print(f'未完成：{type(exc).__name__} {exc}',file=sys.stderr);sys.exit(1)
