"""Dimensionally explicit pre-checks. No network, file mutations or implicit engineering defaults."""
from pathlib import Path
from collections import Counter,defaultdict
import re,hashlib,importlib.util,math,os,warnings,json
from decimal import Decimal,ROUND_CEILING
BASE=Path(__file__).resolve().parents[1]
os.environ['MPLBACKEND']='Agg'; os.environ['MPLCONFIGDIR']=str(BASE/'cache/mpl')

def require(condition,msg):
    if not condition:raise ValueError(msg)

def num(n,name,lo=0,hi=1e7,allow_zero=False):
    require(type(n) in (float,int) and math.isfinite(n) and (lo<=n if allow_zero else lo<n) and n<=hi,'输入范围错误：'+name)
    return n

def text(v,limit=16):
    require(isinstance(v,str) and 0<len(v.strip())<=limit and re.fullmatch(r'[A-Za-z0-9\u3400-\u9fff _（）().·-]+',v),'名称仅允许常用中文、数字、字母及简单符号，不能含命令或控制字符')
    return v.strip()

def ducts(cfg):
    allowed={'rooms','main_ms','branch_ms','height_mm','widths_mm','available_pa','case'}
    require(isinstance(cfg,dict) and set(cfg)<=allowed,'未识别的风管参数，参见 cases/office.json')
    rooms=cfg.get('rooms');require(isinstance(rooms,list) and 2<=len(rooms)<=6,'按气流顺序给出 2–6 个房间；末间直送。')
    h=num(cfg.get('height_mm'),'内高',0,3000);v=num(cfg.get('main_ms'),'干管上限',0,50);vb=num(cfg.get('branch_ms'),'支管上限',0,50)
    ws=cfg.get('widths_mm');require(isinstance(ws,list) and 1<=len(ws)<=100,'请给出候选净宽列表')
    widths=sorted(set(num(w,'候选净宽',0,10000) for w in ws));require(all(int(x)==x for x in [*widths,h]),'宽高应为整毫米')
    demand=[];paths=[];missing=[];notes=[];junctions=[];segments=[];labels=set()
    for i,r in enumerate(rooms,1):
        require(isinstance(r,dict) and set(r)<={'name','flow_m3h','path_pa','fresh_m3h','exhaust_m3h'},'房间输入字段不符')
        label=text(r.get('name'),12);require(label not in labels,'请用房号区分重名房间');labels.add(label)
        demand.append(num(r.get('flow_m3h'),label+' 送风量',0,1e6))
        loss=r.get('path_pa');fresh=r.get('fresh_m3h');exhaust=r.get('exhaust_m3h');balance=None
        if loss is not None:num(loss,'完整路径总阻力',0,1e5)
        else:missing.append(label+'：完整最不利路径阻力未给')
        for k,n in [('单独送入新风',fresh),('排风或转移风',exhaust)]:
            if n is not None:num(n,k,0,1e6,True)
        if None not in (fresh,exhaust):
            balance=round(demand[-1]+fresh-exhaust,4)
            if balance<0:notes.append(label+'：需核实转移补风，不能把负值当回风')
        else:missing.append(label+'：独立新风或排出风量未给，回流待核')
        path=[f'S{j}' for j in range(1,i+1)]+([f'B{i}'] if i<len(rooms) else [])
        paths.append(dict(room=label,flow_m3h=demand[-1],segments=path,path_pa=loss,return_balance_m3h=balance))
    def size(k,q,velocity):
        area=Decimal(str(q))*1000000/(3600*Decimal(str(velocity))*int(h))
        minimum=int(area.to_integral_value(rounding=ROUND_CEILING));w=next((int(x) for x in widths if x>=minimum),None)
        require(w is not None,f'{k} 需要至少 {minimum} mm，候选最大宽度不够；不强制套用上限。')
        actual=q*1e6/3600/w/h;aspect=max(w/h,h/w)
        if aspect>4:notes.append(f'{k}：长短边比超过 V3 试算的提示值 4，需复核')
        return dict(id=k,flow_m3h=round(q,5),limit_ms=velocity,min_width_mm=minimum,width_mm=w,height_mm=int(h),actual_ms=round(actual,4),aspect=round(aspect,2))
    for i,q in enumerate(demand):
        remaining=math.fsum(demand[i:]);seg=size(f'S{i+1}',remaining,v if i<len(rooms)-1 else vb)
        if i and seg['width_mm']>segments[-1]['width_mm']:notes.append(f"{seg['id']}：为满足末段风速需要变宽，不强制渐缩")
        segments.append(seg)
        if i<len(rooms)-1:junctions.append(dict(node=f'T{i+1}',inlet=remaining,outlets=[q,math.fsum(demand[i+1:])],residual=round(remaining-q-math.fsum(demand[i+1:]),7)))
    segments+=[size(f'B{i+1}',q,vb) for i,q in enumerate(demand[:-1])]
    available=cfg.get('available_pa');required=margin=None
    if available is not None:num(available,'机外静压',0,1e5)
    else:missing.append('缺少同档、同风量下设备机外可用静压')
    if all(p['path_pa'] is not None for p in paths):required=max(p['path_pa'] for p in paths)
    if None not in (available,required):margin=round(available-required,4)
    state='待核实' if margin is None else ('静压不足' if margin<0 else '已覆盖所填阻力，仍需复核工况和噪声')
    return dict(case=text(cfg.get('case','独立风管试算'),32),flow_m3h=round(math.fsum(demand),5),segments=segments,terminals=paths,junctions=junctions,available_pa=available,required_pa=required,margin_pa=margin,pressure=state,missing=missing,review=notes,scope='单区、顺次分支、末端直送。净尺寸试选，不含保温与检修净空；不作为选型或施工依据。')

def v3(path):
    import openpyxl,zipfile
    with zipfile.ZipFile(path) as z:
        require(len(z.infolist())<500 and sum(x.file_size for x in z.infolist())<50*1024**2,'工作簿超出核对范围')
    book=openpyxl.load_workbook(path,read_only=True,data_only=False,keep_links=False)
    try:
        s=book['风管渐缩试算'];row=list(s.iter_rows(min_row=1,max_row=26,min_col=1,max_col=11,values_only=True)); val=lambda r,c:row[r-1][c-1]
        require([val(i,2) for i in range(14,19)]==['S1','S2','S3','B1','B2'] and str(val(11,3))!='None','仅处理匹配的 V3 模板')
        rooms=[]
        for i in range(3):
            loss=row[23+i][3:9]; ls=[num(v,'阻力分项',0,1e5,True) for v in loss if v is not None]
            rooms.append(dict(name=val(6+i,3),flow_m3h=val(6+i,4),path_pa=sum(ls) if len(ls)==6 else None,fresh_m3h=val(6+i,5),exhaust_m3h=val(6+i,6)))
        return dict(rooms=rooms,main_ms=val(11,3),branch_ms=val(11,5),height_mm=val(11,7),widths_mm=list(row[20][1:11]),available_pa=val(11,9),case='示例项目办公楼 V3 试算示例')
    finally:book.close()

def peak(matrix):
    require(isinstance(matrix,dict) and 1<=len(matrix)<=100,'需要分区逐时负荷')
    for name,values in matrix.items():
        text(name,32);require(isinstance(values,list) and len(values)==24,'每区需要按同一设计日 00–23 时输入 24 个冷量值')
        for x in values:num(x,'逐时冷量 kW',0,1e7,True)
    totals=[round(math.fsum(q),6) for q in zip(*matrix.values())];return {'hourly_kw':totals,'peak_kw':max(totals),'peak_hours':[i for i,v in enumerate(totals) if v==max(totals)],'sum_separate_peaks_kw':sum(max(q) for q in matrix.values()),'scope':'只输入同日同一冷源服务的互不重叠分区，不含独立分体机。缺失不作零。'}

def thermo(flow_m3h,width_mm,height_mm,length_m,roughness_mm,temperature_c,pressure_pa,rh_pct):
    for n,k,cap in [(flow_m3h,'风量',1e6),(width_mm,'宽',1e4),(height_mm,'高',1e4),(length_m,'长度',1e4),(roughness_mm,'粗糙度',10),(pressure_pa,'绝对气压',120000),(rh_pct,'相对湿度 百分数',100)]:num(n,k,0,cap)
    num(temperature_c,'气温',-40,65,True);require(pressure_pa>=40000 and flow_m3h*1e6/(3600*width_mm*height_mm)<=50,'复核绝对压力、风量和毫米单位，超出本工具校核范围')
    with warnings.catch_warnings():
        warnings.filterwarnings('ignore',message='CoolProp could not solve for quantity.*sigma.*')
        from hvac import Quantity as Q
        from hvac.fluids import Fluid
        from hvac.fluid_flow.conduit import Duct, Rectangular
        import psychrolib as psy
        air=Fluid('Air')(T=Q(temperature_c,'degC'),P=Q(pressure_pa,'Pa'))
        section=Rectangular.create(height=Q(height_mm,'mm'),width=Q(width_mm,'mm'))
        d=Duct.create(length=Q(length_m,'m'),wall_roughness=Q(roughness_mm,'mm'),fluid=air,cross_section=section,volume_flow_rate=Q(flow_m3h,'m**3/hr'))
        psy.SetUnitSystem(psy.SI);dp=psy.GetTDewPointFromRelHum(temperature_c,rh_pct/100);drop=float(d.pressure_drop.to('Pa').m);vel=float(d.velocity.to('m/s').m)
        require(all(math.isfinite(v) for v in (vel,dp,drop)) and drop>0,'无法得到可信直管阻力')
        return dict(velocity_ms=round(vel,5),friction_pa=round(drop,4),dewpoint_c=round(dp,3),basis='python-hvac：直风管、干空气物性；PsychroLib SI：露点。未计弯头、三通、阀件、末端及回风路径。')

def water(graph):
    require(isinstance(graph,dict) and set(graph)=={'nodes','edges'},'需要 nodes 与 edges')
    rows=graph['nodes'];edges=graph['edges'];require(isinstance(rows,list) and isinstance(edges,list) and 3<=len(rows)<=800 and len(edges)<=2000,'图规模异常')
    nodes={};connections=defaultdict(set);radj=defaultdict(set);pairs=set();problems=[];by_sect=defaultdict(set);seen=defaultdict(set)
    for n in rows:
        require(isinstance(n,dict) and set(n)=={'id','type'},'请用 id 与 type 描述每个节点');key=text(n['id'],32);ty=n['type'];require(ty in ('supply_root','return_root','terminal','tee','junction','valve') and key not in nodes,'节点重复或类型未知：'+key);nodes[key]=ty
    groups={ty:[n for n,v in nodes.items() if v==ty] for ty in ('supply_root','return_root','terminal')}
    require(len(groups['supply_root'])==len(groups['return_root'])==1 and groups['terminal'],'按单个分区核查：需一对供回水根及至少一个末端')
    for e in edges:
        require(isinstance(e,dict) and set(e)=={'from','to','system'},'每一段需 from、to、system')
        a,b,st=e['from'],e['to'],e['system'];require(st in ('supply','return') and a in nodes and b in nodes and a!=b,'端点不存在、自环或系统类型有误')
        require((a,b,st) not in pairs and (b,a,st) not in pairs,'重复或反向重复管段');pairs.add((a,b,st));connections[(st,a)].add(b);radj[(st,b)].add(a);by_sect[st].update((a,b));seen[a].add(st);seen[b].add(st)
        forbidden=('return_root' if st=='supply' else 'supply_root')
        if forbidden in (nodes[a],nodes[b]) or nodes[b]=='supply_root' or nodes[a]=='return_root' or (st=='supply' and nodes[a]=='terminal') or (st=='return' and nodes[b]=='terminal'):problems.append(f'{a} → {b}：接口方向或所属系统不符')
    f=BASE/'vendor/cad_skill/skills/build-cad-pipe-topology/scripts/junction_validation.py';require(hashlib.sha256(f.read_bytes()).hexdigest()=='458d75a093161ce35ad8a3dd7c2c744a3827c5c7add07e5b2fbd8f68e5bbd1ec','三通检查模块版本不匹配')
    spec=importlib.util.spec_from_file_location('junction_validation',f); m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    probe=m.compare({'nodes':[dict(node_id=k,node_type=t) for k,t in nodes.items()],'edges':[dict(start_node_id=a,end_node_id=b,system=st) for a,b,st in pairs]}, {'nodes':[],'edges':[]})
    problems += [f'{n}：三通不满足三个连接' for n in probe['new_unexplained_degree_exceptions']]
    for k,t in nodes.items():
        if t not in ('terminal','supply_root','return_root') and len(seen[k])!=1:problems.append(f'{k}：中间节点跨系统或孤立')
        if t=='terminal' and (len(radj[('supply',k)])!=1 or len(connections[('return',k)])!=1):problems.append(f'{k}：需一供一回，缺管或多接')
        if t in ['valve','junction'] and any(len(connections[(st,k)])!=1 or len(radj[(st,k)])!=1 for st in seen[k]):problems.append(k+'：串接点应有一进一出')
    def reach(index,st,seeds):
        found=set(seeds);q=list(found)
        while q:
            h=q.pop();fresh=index[(st,h)]-found;found.update(fresh);q.extend(fresh)
        return found
    for st in ('supply','return'):
        start=groups[st+'_root'];end=groups['terminal'];forward,reverse=(connections,radj) if st=='supply' else (radj,connections)
        ok=reach(forward,st,start)&reach(reverse,st,end)
        for k in sorted((set(start+end)|by_sect[st])-ok):problems.append(f'{k}：{st} 未形成完整路径')
        for k in sorted(by_sect[st]):
            if k not in start and len(reverse[(st,k)])!=1:problems.append(f'{k}：{st} 存在多路径、反向或悬空，需复核')
    return dict(nodes=len(rows),edges=len(edges),terminals=len(groups['terminal']),tee_exceptions=probe['new_exception_details'],issues=sorted(set(problems)),status='需复核' if problems else '输入拓扑自洽',scope='单供单回树状分区。按给定连接核查；不推测交叉点，不代表真实图纸已连通或完成水力平衡。')
