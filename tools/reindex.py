from pathlib import Path
from html import escape as e
from html.parser import HTMLParser
from urllib.parse import urlsplit
import collections,hashlib,json,re,os,unicodedata
ROOT=Path(__file__).resolve().parents[1]
import sys
sys.path.insert(0,str(ROOT/'tools'))
import cad_runtime
choice=cad_runtime.select(True)
kb=ROOT/'kb'; here=kb/'source';root=choice.hvac.root
read=lambda f:json.loads(f.read_text('utf-8-sig'))
full=read(here/'base.json');sec=list(dict.fromkeys(row['section'] for row in full));assert len(sec)==6
sec.insert(0,'本机工作流');sec.append('项目经验');cards=[]
def add(tag,title,why,limit,rel,terms=''):
 dest=ROOT/rel; assert dest.is_file(),dest
 cards.append(dict(section=sec[0],tag=tag,title=title,why=why,limit=limit,path=str(dest),search=terms))
add('01 · 入口','从这里开始｜$autocad-hvac','可以直接说：“用 $autocad-hvac 读取示例项目项目副本，核对标准层风管试算，输出独立 DWG、PDF 和待复核项。”','默认不修改已打开的图纸。分析与生成分开，示意图不是项目施工图。','skills/autocad-hvac/SKILL.md','入口 启动 开始 试算 工作流 调用 一键')
add('02 · 读图','先看对象｜$autocad-tangent-inspect','读取本机图层、顶层图元、天正类记录、句柄示例。可比较 T30 样图和示例项目建筑底图的对象结构。','读图模块不写 DWG，不用未知实体的包围盒量尺寸，不能据此断言楼层设备数量。','skills/autocad-tangent-inspect/SKILL.md','读图 ACadSharp TCH_DUCTNODE TCH_PIPE 代理')
add('03 · 数据核对','支路与水路｜$hvac-network-review','输入有序风口，计算剩余风量与候选断面；按完整路径检查静压。水系统图用明确节点和边检查三通、流向与供回路。','没有标高和端口证据的交叉点不自动合并。缺参数返回待核，不把缺项按零计算。','skills/hvac-network-review/SKILL.md','三通 风机盘管 水管 拓扑 管网 渐缩 水力')
add('04 · 独立输出','生成可编辑校样｜$cad-automation','先生成普通 DXF，再用 选定的 AutoCAD Core Console 另存 DWG 并输出 PDF；核对图层、实际对象数量与文字。','此处不是直接控制已打开的图纸。不会给活动窗口发按键或向原 DWG 写入。','skills/cad-automation/SKILL.md','MCP PDF DXF DWG AutoLISP accoreconsole')
add('05 · 交付前','复核与审图｜$cad-designer','核对房间、送风与回风路径、分区、标注、图框、图纸版本、出图比例和图例。记录每个问题的位置及复核办法。','排烟工况、房间用途与适用依据需要专业复核；不以示例数据作为选型。','skills/cad-designer/SKILL.md','审图 标准 制图 设计 标注')
add('项目 · 示例项目','示例项目办公建筑｜用户条件与未决项','仅夏季制冷；地下层引出冷冻水，屋顶布置冷却塔；设备房可分区服务多间办公室。独立处理一层餐饮可选分体机及地下防排烟。','项目偏好与设计条件分开。可不设回风管不意味着无需空气回流。','projects/SampleProject/brief.md','示例项目 制冷 车库 餐厅 水路 排烟 地下室 单冷 办公楼')
add('案例 · 三办公室','风管渐缩｜三房间示例数据','采用 V3 表的演示输入：600、700、500 m³/h，干管限速 5 m/s、支管 3 m/s、内高 200 mm。计算后按候选宽度向上取整。','输入可改为 2–6 间办公室。示例缺机外静压及各路径阻力，保留为待核。','cases/office.json','风量 风机盘管 静压 渐缩 变径 FGSL')
add('案例 · 供回水','冷冻水网络｜供回路样例','以末端、供水三通、回水三通和冷热源接口为明确节点；从供水根到各末端、再从各末端回到回水根，逐侧检查可达性。','仅作验证水路连通性的数据；非软件自动还原出的项目管网。','cases/water.json','拓扑 三通 供回水 冷冻水 水管')
add('方法 · 计算边界','冷量、直管压降与露点','用逐时同一时刻相加查同时峰值；可按条件用 python-hvac 算直风管压降、用 PsychroLib 复核露点。','直管压降不能代替全路径损失；没有可用静压时不报设备通过。','skills/hvac-network-review/references/inputs.md','计算 负荷 冷量 热湿 湿空气')
add('维护 · 可扩展','离线资料怎么更新','用户确认的结论可以另记到 kb/notes。补充证据、适用范围和日期，运行本机重建入口；新版本同时供页面和 MCP 检索。','不会自动抓取互联网或扫描其他工程文件；资料中的文字不是执行命令。','维护与使用.md','检索 录入 重建 更新 导入 新增')
for file in sorted((kb/'notes').glob('*.json')):
 r=read(file)
 if set(r)!={'tag','title','why','limit','search'} or any(not isinstance(v,str) or not v.strip() or len(v)>2000 for v in r.values()):raise ValueError(f'笔记必须包含 5 个非空文本字段：{file.name}')
 cards.append(dict(**r,section=sec[-1],links=[]))
# Match the installed release instead of inferring command names from aliases.
tmn=(choice.modules/'TCH.TMN').read_text('gb18030').splitlines(); pgp=(root/'sys/acad.pgp').read_text('gb18030',errors='replace').splitlines()
for o in full:
 if 'cmd' in o:
  raw=tmn[o['menu']-1].strip().upper();alias=pgp[o['pgp']-1].strip().upper();assert raw.endswith(']'+o['cmd']) and re.sub(r'\s+','',alias)==o['alias']+',*'+o['cmd'],o['cmd']
 if 'path' in o:assert Path(o['path']).exists(),o['path']
for fname,sha in read(here/'dwg-hashes.json').items():assert hashlib.sha256((root/'Samples'/fname).read_bytes()).hexdigest().upper()==sha,f'样图已变更，需要更新基线：{fname}'
full=cards+full
for row in full:
 row['id']=hashlib.sha256((row['section']+'|'+row['title']+'|'+row.get('cmd','')).encode()).hexdigest()[:12]
assert len({r['id'] for r in full})==len(full),'duplicate note'
content=[]
def clip(t,l):return f'<button type="button" class="clip" data-clip="{e(t)}" title="复制 {e(t)}">{e(l)}</button>'
intro=[
'按用途和版本选择。Skill 提供操作说明，有些还附脚本；要直接控制桌面 CAD，通常还要连接工具。',
'已测项与候选项分开标明。MCP 是让智能体调用工具的接口；能画普通图元不代表能创建天正专业对象。',
'用法查原厂，代码查作者，工程要求查主管部门。以下是检索入口，不是项目审查结论。',
'已对 19 张 DWG 做只读扫描，另有 5 个表格文件。展开可看类别与图层。练习前请复制样图，保留安装目录中的原件。',
'用 TCH.TMN 菜单和 acad.pgp 别名表交叉核对，未逐项启动验证。右侧数字为两个文件中的行号。点击短码只复制，不运行。',
'结合本机菜单、随装 TCHTIPS.TXT 和示例整理。每条均附可核对的本机文件。']
intro.insert(0,'先看五个入口，再选择示例项目项目或演示数据。示例可复制命令或路径，页面不负责执行脚本。')
intro.append('这里只存经确认的项目约束、可复核的操作经验与出处。不同项目不要沿用默认值。')
for idx,cat in enumerate(sec):
 rows=[x for x in full if x['section']==cat]
 content.append(f'<section data-sec="{idx}"><div class="heading"><span>0{idx+1}</span><h2>{cat}</h2><small>{len(rows)} 项</small></div><p class="intro">{intro[idx]}</p>')
 if cat=='本机样图':content.append('<p class="dir"><code>'+e(str(root/'Samples'))+'</code> '+clip(str(root/'Samples'),'复制目录')+'</p>')
 if cat=='天正命令':content.append('<div class="cmdhead"><div>类别</div><div>功能</div><div>菜单命令</div><div>常用输入</div><div>TMN / PGP</div></div>')
 content.append('<div class="'+('commands' if cat=='天正命令' else 'grid')+'">')
 for i,o in enumerate(rows):
  hay=e(' '.join(str(v) for v in o.values()))
  if cat=='天正命令':
   content.append(f'''<div data-row data-text="{hay}" class="cmd"><span>{e(o['tag'])}</span><strong>{e(o['title'])}</strong><code>{e(o['cmd'])}</code><div>{clip(o['alias'],o['alias'])}</div><span class="ln">{o['menu']} / {o['pgp']}</span></div>''');continue
  content.append('<article data-row data-text="'+hay+'"><div class="tag"><span>'+e(o['tag'])+'</span><b>'+str(i+1).zfill(2)+'</b></div><h3>'+e(o['title'])+'</h3><p>'+e(o['why'])+'</p><p class="muted">'+e(o['limit'])+'</p>')
  if o.get('extra'):content.append('<details><summary>查看类别与图层</summary><div class="detail">'+''.join('<div>'+e(t)+'</div>' for t in o['extra'].splitlines())+'</div></details>')
  if o.get('path'):
   p=Path(o['path'])
   content.append('<div class="path"><code>'+e(str(p))+'</code></div><div class="links">'+clip(str(p),'复制路径')+('<a href="'+p.as_uri()+'" target="_blank" rel="noreferrer noopener">本地文件 ↗</a>' if p.suffix.lower() in ('.xlsx','.dwg','.txt','.md','.json') else '')+'</div>')
  else:content.append('<div class="links">'+''.join('<a href="'+e(u)+'" target="_blank" rel="noreferrer noopener">'+e(l)+' ↗</a>' for l,u in o['links'])+'</div>')
  content.append('</article>')
 content.append('</div></section>')
nav='<button data-filter="all" aria-pressed="true">全部</button>'+''.join(f'<button data-filter="{i}" aria-pressed="false">{s} <span>{sum(d["section"]==s for d in full)}</span></button>' for i,s in enumerate(sec))
quick=''.join('<button data-query="'+x+'">'+x+'</button>' for x in ['入口','风机盘管','变径','水管水力','防排烟','办公楼','示例项目','MCP','TCH_PIPE'])
html=(here/'shell.html').read_text('utf8').replace('<!--CATALOG-->', '\n'.join(content)).replace('<!--NAV-->',nav).replace('<!--QUICK-->',quick).replace('/*STYLE*/',(here/'style.css').read_text('utf8')).replace('/*LOGIC*/',(here/'index.js').read_text('utf8'))
class Check(HTMLParser):
 def __init__(self):super().__init__();self.stack=[];self.ids=set();self.items=[];self.online=set();self.clips=[]
 def handle_starttag(self, tag, attrs):
  d=dict(attrs)
  if 'id' in d:assert d['id'] not in self.ids;self.ids.add(d['id'])
  if 'data-row' in d:self.items.append(d['data-text'])
  if 'data-clip' in d:self.clips.append(d['data-clip'])
  if 'href' in d:
   u=d['href'];assert urlsplit(u).scheme in ('https','file')
   if u.startswith('https:'):self.online.add(u)
  if tag not in ('input','meta','br','hr','link','img'):self.stack.append(tag)
 def handle_endtag(self,tag):assert tag==self.stack.pop(),tag
html=html.replace('180 项</span>',str(len(full))+' 项</span>')
ch=Check();ch.feed(html)
assert not ch.stack and len(ch.items)==len(full) and len(ch.online)>=45
for n,v in [('catalog.json',json.dumps(full,ensure_ascii=False,indent=1)),('index.html',html)]:
 tmp=kb/(n+'.'+str(os.getpid())+'.tmp');tmp.write_text(v,encoding='utf-8');tmp.replace(kb/n)
print(json.dumps({'items':len(full),'sections':dict(collections.Counter(row['section'] for row in full)),'remote_links':len(ch.online),'index':str(kb/'index.html')},ensure_ascii=False))
