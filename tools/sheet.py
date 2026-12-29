"""System diagram from explicit ordered terminals. The only native input is the DXF created here."""
from localcad import *
from eng import ducts,v3
import csv

def label(q):return f'{q:g}'
def drawing(folder,calc):
    import ezdxf
    from ezdxf.enums import TextEntityAlignment as Align
    from ezdxf.colors import RGB
    from ezdxf import bbox
    d=ezdxf.new('R2010',units=4);ms=d.modelspace();d.styles.add('WF_HAN',font='simhei.ttf');d.header['$LWDISPLAY']=1
    layers={'WF-FRAME':('#143746',50),'WF-GRID':('#9fb5bc',18),'WF-AIR':('#076965',50),'WF-BRANCH':('#117297',35),'WF-NOTE':('#465d69',25),'WF-ALERT':('#a95322',35)}
    for lname,(color,weight) in layers.items():
        lay=d.layers.add(lname,color=7,lineweight=weight);lay.rgb=RGB.from_hex(color)
    def attr(layer):return {'layer':'WF-'+layer}
    def line(x,y,X,Y,c='GRID'):ms.add_line((x,277-y),(X,277-Y),dxfattribs=attr(c))
    def rect(x,y,X,Y,c='GRID'):ms.add_lwpolyline([(x,277-y),(X,277-y),(X,277-Y),(x,277-Y)],close=True,dxfattribs=attr(c))
    def txt(x,y,t,h=3.2,c='NOTE',center=False,w=1):
        ms.add_text(t,height=h,dxfattribs={**attr(c),'style':'WF_HAN','width':w}).set_placement((x,277-y),align=Align.MIDDLE_RIGHT if center=="right" else (Align.MIDDLE_CENTER if center else Align.MIDDLE_LEFT))
    def chevron(x,y,down=False,c='AIR'):
        if down:line(x-1.65,y-2.5,x,y,c);line(x+1.65,y-2.5,x,y,c)
        else:line(x-2.5,y-1.65,x,y,c);line(x-2.5,y+1.65,x,y,c)
    rooms=calc['terminals'];n=len(rooms);seg={it['id']:it for it in calc['segments']};width=lambda s:f"{s['width_mm']}×{s['height_mm']}";flow=lambda s:label(s['flow_m3h']);ratio=lambda s:f"{s['actual_ms']:.2f}"
    rect(0,0,400,277,'FRAME');line(0,28,400,28,'FRAME');line(303,0,303,28,'GRID')
    txt(10,9,'暖通工作流   /   送风系统试算',3.3,'AIR');txt(10,20,calc['case'],5.4,'FRAME');txt(313,9,'HVAC  /  SA-01      A3',3.45,'FRAME');txt(313,19,'校核示意   ·   非施工图',3.6,'ALERT')
    txt(10,40,'01   送风路径',4.3,'FRAME');txt(68,40,'按气流方向排列     /     风量 m³/h     /     净宽 × 净高 mm',3.05);txt(319,40,'不按比例   NTS',3.2,'NOTE')
    # Schematic only: line widths represent relative size, not scaled geometry.
    rect(10,61,55,90,'AIR');txt(32.5,68,'设备房',3.6,'AIR',True);txt(32.5,75,'FCU-01',3.7,'FRAME',True);txt(32.5,83,flow(calc)+' m³/h',3.0,'AIR',True)
    xs=[55+(i+1)*308/n for i in range(n)];y=75;last=55;last_t=None
    for i,(x,term) in enumerate(zip(xs,rooms),1):
        s=seg['S'+str(i)];b=seg.get('B'+str(i));mid=(x+last)/2;thick=1.6+2.4*s['width_mm']/max(v['width_mm'] for v in seg.values());start=last
        if last_t is not None:
            for sign in (1,-1):line(last,y+sign*last_t,last+7,y+sign*thick,'AIR')
            start+=7
        for sign in (1,-1):line(start,y+sign*thick,x,y+sign*thick,'AIR')
        txt(mid,55,f"S{i}   {flow(s)}",3.55,'AIR',True);txt(mid,63,width(s),3.1,'FRAME',True);chevron(mid+1.2,y);line(x,y-thick,x,y+thick,'AIR')
        ms.add_circle((x,277-y),1.35,dxfattribs=attr('AIR'))
        line(x,y+thick,x,107,'BRANCH');chevron(x,102,True,'BRANCH')
        txt(x-4.6,88,(f"B{i}  {flow(b)}" if b else '末段直送'),2.95,'BRANCH','right')
        if b:txt(x-4.6,95,width(b),2.8,'NOTE','right')
        w=min(36,308/n-3);rect(x-w/2,107,x+w/2,114,'BRANCH');line(x-w/2,107,x+w/2,114,'BRANCH');line(x-w/2,114,x+w/2,107,'BRANCH')
        txt(x,122,term['room'],min(3.35,(308/n-8)/max(1,len(term['room']))*.75), 'FRAME',True)
        last=x;last_t=thick
    txt(10,106,'各出口汇总',3.15,'NOTE');txt(10,116,flow(calc)+' m³/h',4.15,'AIR');line(10,131,390,131,'GRID')
    txt(10,141,'02   断面与风速',4.1,'FRAME'); txt(117,141,'S：沿程管段      B：分支管段      末间由最后一段直接送风',3.05)
    cols=[10,75,99,135,183,220,246,282,332,390];ty=150;rh=min(13,65/n);bottom=ty+11+rh*n
    for x in cols:line(x,ty,x,bottom)
    for yy in [ty,ty+11]+[ty+11+rh*i for i in range(1,n+1)]:line(10,yy,390,yy,'AIR' if yy in (ty,ty+11,bottom) else 'GRID')
    tops=['服务房间','管段','风量','净尺寸','风速 m/s','分支','风量','净尺寸','风速 m/s']
    for j,t in enumerate(tops):txt((cols[j]+cols[j+1])/2,ty+5.5,t,3.15,'AIR',True)
    for i,term in enumerate(rooms,1):
        s=seg[f'S{i}'];b=seg.get(f'B{i}');values=[term['room'],s['id'],flow(s),width(s),ratio(s)]+([b['id'],flow(b),width(b),ratio(b)] if b else ['直送','-','-','-'])
        for j,t in enumerate(values):txt((cols[j]+cols[j+1])/2,ty+11+(i-.5)*rh,t,3.15,'FRAME' if j in [0,1,5] else 'NOTE',True)
    y3=bottom+9;txt(10,y3,'03   复核条件',4.1,'FRAME');txt(75,y3,'机外静压：'+calc['pressure'],3.5,'ALERT');txt(10,y3+9,'本图仅表达分支关系与风量分配，不表示实际走向、可用净高或工程量；风量与设备接口需按实际工况核定。',3.05)
    if y3<220:
        txt(10,y3+18,'共用一台盘管时须逐房间核对空气回流路径。静压取最不利完整路径，不能把并联支路的阻力相加。',3.05)
    line(0,259,400,259,'FRAME');txt(10,268,'CAD Workflow   /   送风系统校样     ·     普通 CAD 图元，不含天正智能构件',3.1,'FRAME');txt(335,268,'SA-01     /     01',3.35,'AIR')
    audit=d.audit();require(not audit.errors and not audit.fixes,'DXF 结构预检不通过')
    d.header['$EXTMIN']=(0,0,0);d.header['$EXTMAX']=(400,277,0);ms.dxf.extmin=(0,0,0);ms.dxf.extmax=(400,277,0)
    dest=folder/'air.dxf';require(not dest.exists(),'任务路径冲突');d.saveas(dest)
    check=ezdxf.readfile(dest); require(len(check.modelspace())==len(ms) and not check.audit().errors,'DXF 回读不一致')
    return dest,len(ms),set(layers)

def deliver(cfg):
    import workspace_auth as auth
    auth.require_project()
    language=cad_runtime.select().language
    require(language in ('zh-CN','en-US'),'当前语言未适配 PDF 纸张名，请使用普通 DWG 流程')
    media='ISO full bleed A3 (420.00 x 297.00 '+('毫米' if language=='zh-CN' else 'MM')+')'
    calc=ducts(cfg);folder=rundir();write(folder/'inputs.json',cfg);write(folder/'result.json',calc)
    with (folder/'segments.csv').open('x',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f);writer.writerow(['编号','段风量 m³/h','限速 m/s','最小净宽 mm','试选宽 mm','净高 mm','实际风速 m/s','长短边比']);writer.writerows(row.values() for row in calc['segments'])
    dxf,num,expected=drawing(folder,calc);dwg=folder/'air.dwg';pdf=folder/'air.pdf'
    log=core(folder,'save',dxf,['_.ZOOM','_E','_.SAVEAS','_2018',str(dwg),'_.QUIT'])
    require(dwg.is_file() and dwg.stat().st_size>5000,'DWG 未生成，见 '+str(folder))
    r=scan(str(dwg),'送风系统试算',full=True);require(r['dwgVersion']=='AC1032' and r['textMatchCount']==1 and expected<=set(r['layerDefinitions']) and r['totalRecords']==num,f"DWG 实体或图层回读不符：{r['totalRecords']}/{num}；{r['textMatchCount']}，见 {folder}")
    log+=core(folder,'plot',dwg,['_.-PLOT','_Y','','DWG To PDF.pc3',media,'_M','_L','_N','_W','-9,-9','409,286','_F','_C','_N','.','_Y','_A',str(pdf),'_N','_Y','_.QUIT','_Y'])
    require(pdf.is_file() and pdf.stat().st_size>5000 and digest(dwg)==r['sha256'].lower(),'PDF 未生成或 DWG 变化')
    import pymupdf as mu
    with mu.open(pdf) as doc:
        page=doc[0];pix=page.get_pixmap(matrix=mu.Matrix(1.1,1.1),alpha=False);pix.save(folder/'preview.png');size=[round(v*25.4/72,1) for v in [page.rect.width,page.rect.height]];ink=sum(1 for a in pix.samples[::15] if a<225)
        require(len(doc)==1 and all(abs(a-b)<1 for a,b in zip(size,[420,297])) and ink>800,'PDF 页数、尺寸或内容异常')
    verify={'result':'独立校样生成并回读','paper_mm':size,'modelspace_records':num,'dwg_header':r['dwgVersion'],'layers':sorted(expected),'tch_records':r['tchRecords'],'startup_notices':sorted(set(log)),'sha256':{f.name:digest(f) for f in [dwg,dxf,pdf,folder/'result.json',folder/'inputs.json']}}
    write(folder/'verify.json',verify)
    return {'deliverable_eligible':False,'native_hvac':False,'folder':str(folder),'dwg':str(dwg),'pdf':str(pdf),'check':verify,'flow_m3h':calc['flow_m3h'],'pressure':calc['pressure'],'unresolved':calc['missing']+calc['review'],'scope':calc['scope']}
