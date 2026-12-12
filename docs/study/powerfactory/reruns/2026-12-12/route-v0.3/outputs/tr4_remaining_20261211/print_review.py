"""Rebuild the printable extract from the single V0.3 register. Requires reportlab, pypdf and Windows fonts."""
import re
from pathlib import Path
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
from reportlab.lib.colors import HexColor
from reportlab.pdfbase import pdfmetrics as fm
from reportlab.pdfbase.ttfonts import TTFont
from pypdf import PdfReader

HOME=Path(__file__).resolve().parent
SOURCE=HOME.parents[1]/'docs/TR4-PF后续完整任务计划-v0.3.md'
PDF=HOME/'TR4-PF结项评审稿-剩余工况续核.pdf'
txt=SOURCE.read_text(encoding='utf-8-sig')
reg,con=txt.split('## ② ',1)
con,lim=con.split('## ③ ',1)
table=[s.strip('| ').split(' | ') for s in reg.splitlines() if re.match(r'^\| [楼王张孙]\d ',s)]
assert len(table)==18 and all(len(r)==6 for r in table)
assert [r[-1] for r in table]==['有条件销项']*15+['结项后']*3
points=[r for r in con.splitlines() if re.match(r'^\d+\. ',r)]
blocks=[r for r in lim.splitlines() if r.startswith('**')]
assert len(points)==8 and len(blocks)==3
for n,fn in [('R','msyh.ttc'),('B','msyhbd.ttc')]:
    fm.registerFont(TTFont(n,'C:/Windows/Fonts/'+fn,subfontIndex=0))
W,H=A4
M=34
T=W-2*M
ink='#132F41'
teal='#006D68'
body='#213B4C'
muted='#496471'
accent='#9C4E1B'
rule='#BBCFD0'
c=canvas.Canvas(str(PDF),pagesize=A4,pageCompression=1,invariant=1)
c.setTitle('TR4 矿区微电网｜18 项专家意见、核心结论与移交')
c.setAuthor('TR4 项目研究稿')
def clean(s):
    return re.sub(r'\[([^\]]+)\]\[[^\]]+\]',r'\1',s).replace('**','').strip().replace('–','-').replace('−','-')
def put(x,y,s,f='R',size=10,col=body,right=False):
    c.setFont(f,size)
    c.setFillColor(HexColor(col))
    (c.drawRightString if right else c.drawString)(x,y,clean(s))
def line(x,y,x2,color=rule,lw=.55):
    c.setStrokeColor(HexColor(color));c.setLineWidth(lw);c.line(x,y,x2,y)
def wrap(s,w,fs=10,f='R'):
    a=[]
    buf=''
    tokens=re.findall(r'[a-zA-Z0-9]+(?:[.,/%-][a-zA-Z0-9]+)*%?|.',clean(s))
    for item in tokens:
        if not buf and item.isspace():continue
        if fm.stringWidth(buf+item,f,fs)>w and buf:
            if item in '。；，、：）】》％？。' and len(buf)>1:
                tail=re.search(r'[A-Za-z0-9.,%/]+$|.$',buf).group()
                if len(tail)<len(buf):
                    buf=buf[:-len(tail)]
                    item=tail+item
            elif buf[-1] in '（《【':
                item=buf[-1]+item
                buf=buf[:-1]
            a.append(buf.rstrip())
            buf=''
        buf+=item.lstrip() if not buf else item
    if buf.strip():a.append(buf.rstrip())
    assert all(fm.stringWidth(x,f,fs)<=w+.1 for x in a),a
    return a
def draw_lines(x,y,ls,fs=10,lead=15,col=body,f='R'):
    for t in ls:
        put(x,y,t,f,fs,col)
        y-=lead
    return y
def head(no,title,section,subtitle,hh=H):
    c.setPageSize((W,hh))
    c.bookmarkPage('p'+str(no))
    c.addOutlineEntry(title,'p'+str(no))
    put(M,hh-32,'TR4   /   矿区微电网一二次设计与系统仿真','B',9,teal)
    put(W-M,hh-32,'V0.3     续核      2026.12.11','R',8.7,muted,True)
    line(M,hh-42,W-M,teal,1.1)
    put(M,hh-74,title,'B',19.6,ink)
    put(W-M,hh-73,section,'B',10,teal,True)
    put(M,hh-96,subtitle,'R',9.1,muted)
    line(M,37,W-M)
    put(M,21,'研究用  /  供内部评审，工程定值须经有权专业单位审定签发','R',8,muted)
    put(W-M,21,f'{no:02d}   /   05','B',8.5,teal,True)
def row_layout(row,fs):
    num,subject,obs,src,cond,status=row
    label,step=subject.split(' · ')
    l=wrap(label,94,9.1,'B')
    a=wrap(obs,220,fs)
    r=wrap('依据  '+clean(src),220,8.1)
    d=wrap(cond,181,fs)
    height=max(35+len(l)*12, len(a)*fs*1.43+len(r)*11.5+4, len(d)*fs*1.43)
    return (height,num,l,step,a,r,d,status)
groups=[(0,5,'18 项专家意见销项表','保护配合与供电路径','18 项意见已核对。15 项有条件销项，3 项结项后移交，整项正式签认 0 项。'),
        (5,11,'系统运行与整定依据','技术核查','按方案、运行方式和故障点引用结果。整点统计、静态相量及装置动作记录分开判定。'),
        (11,18,'签认凭证与结项后移交','责任与移交','王 2、王 6、孙 1、孙 2 由项目负责人登记凭证。楼 1、楼 4、孙 3 保留原排期，实际交接待记。')]
for pg,(lo,hi,title,tag,sub) in enumerate(groups,1):
    head(pg,title,tag,sub)
    y=H-115
    for x,label in [(M,'意见与步骤'),(M+109,'目前结论与依据'),(M+345,'成立条件或待补凭证')]:
        put(x,y-12,label,'B',9.2,teal)
    y-=21
    line(M,y,W-M,teal,.85)
    for fs in [10.1,9.9,9.7,9.5,9.3,9.1,8.9]:
        rr=[row_layout(r,fs) for r in table[lo:hi]]
        slack=(y-58-sum(r[0] for r in rr))/len(rr)
        if slack>=12:break
    assert slack>=10,(pg,slack)
    share=min(slack,55)
    for h,num,l,step,obs,sources,cond,status in rr:
        top=y-share/2-8
        put(M,top,num,'B',11.2,ink)
        put(M+31,top,'步骤 '+step,'R',8.2,muted)
        v=draw_lines(M,top-16,l,9.1,12,ink,'B')
        put(M,v-4,status,'B',8.4,teal if status=='有条件销项' else accent)
        left=draw_lines(M+109,top,obs,fs,fs*1.43)
        draw_lines(M+109,left-4,sources,8.1,11.5,muted)
        draw_lines(M+345,top,cond,fs,fs*1.43)
        y-=h+share
        line(M,y,W-M)
    assert y>=56,(pg,y)
    print(pg,fs,round(y,1))
    c.showPage()
head(4,'核心结论与成立前提','八步方法核验','T4 转供和接地、2 号母差、7 号保守限流，按研究工况引用。')
def parse(s):
    m=re.search(r'\*\*(.+?)\*\*\s*(.*)',s)
    return clean(m[1]),clean(re.sub(r'(?:\[[^\]]+\]\[[^\]]+\][、 ]*)+$','',m[2]))
items=[parse(s) for s in points]
for fs in [10.4,10.2,10,9.8,9.6]:
    items2=[(wrap(title,T-32,11.4,'B'),wrap(s,T-32,fs)) for title,s in items]
    full=sum(len(title)*16+len(ls)*fs*1.44 for title,ls in items2)
    space=(H-115-53-full)/8
    if space>10:break
assert space>=7,space
y=H-115
for i,(titles,ls) in enumerate(items2,1):
    line(M,y,W-M)
    y-=space/2+10
    put(M,y,f'{i:02d}','B',10.4,teal)
    y=draw_lines(M+32,y,titles,11.4,16,ink,'B')
    y=draw_lines(M+32,y,ls,fs,fs*1.44)
    y-=space/2-10
assert y>=51,y
print('points',fs,y)
c.showPage()
half=H/2
head(5,'局限与结项后事项','移交摘要','现有计算保留原始口径。实际签认、交付版号和接收记录在 18 项原表登记。',half)
items=[parse(s) for s in blocks]
for fs in [10,9.8,9.6,9.4,9.2]:
    sets=[(title,wrap(raw,T-97,fs)) for title,raw in items]
    space=(half-113-48-sum(len(lines)*fs*1.45 for title,lines in sets))/len(sets)
    if space>=10:break
assert space>=7,space
y=half-113
for title,ls in sets:
    line(M,y,W-M)
    y-=space/2+9
    put(M,y,title.rstrip('。'),'B',10.5,teal)
    y=draw_lines(M+97,y,ls,fs,fs*1.45)
    y-=space/2-9
print('limits',fs,y)
assert y>=46
c.showPage()
c.save()
pdf=PdfReader(str(PDF))
assert len(pdf.pages)==5
content=''.join(p.extract_text() for p in pdf.pages)
assert all(num in content for num,*rest in table)
assert all(s in content for s in ('主接线优先','613.32','5.445','467.94','2.09','热稳定','结项后事项'))
print('PDF verified',len(content),PDF.stat().st_size)
