"""Cross-check archived electrical paths and dispatch changes. No PF imports."""
from pathlib import Path
from collections import Counter,defaultdict
import csv,math,sys,json
N=Path(__file__).resolve().parent
D=N.parent/'tr4_closeout_20261212'
sys.path.insert(0,str(D))
from audit_core import data,rows,num,HAND,sha
def write(name,items):
    with (N/name).open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,list(items[0]))
        w.writeheader()
        w.writerows(items)
def index(filename,key):
    return {r[key]:r for r in rows(HAND/'build'/filename)}
sw=index('switch.csv','switch_id')
line=index('line.csv','line_id')
loads=index('load.csv','load_id')
mot=index('motor.csv','motor_id')
tr=index('transformer.csv','tr_id')
modes={r['mode_id'][3:]:r for r in rows(HAND/'modes.csv')}
sections={r['section_id']:r for r in rows(D/'02_PF断面与SOC.csv')}
act=data(D/'t4_protect_失灵隔离终态.csv')
def graph(mode,opened,restore=False):
    t=modes[mode]
    edges=[]
    def yes(k):return t[k]=='1' and k not in opened
    for k in ['SW_TIE_NEW_35','SW_TIE_LOAD_35','SW_TIE_LOAD_10','SW_PCC_NEW_35','SW_PCC_MINE_35']:
        if yes(k): edges.append((sw[k]['bus'],sw[k]['other_bus']))
    for h in ('I','II'):
        tag='LINE_STATION_'+h
        if yes('SW_'+tag) and not any('CB_ST35_'+h+'_'+end in opened for end in ('NEW','LOAD')):
            edges.append((line[tag]['from_bus'],line[tag]['to_bus']))
        tag='TR_MAIN_'+h
        if not(mode in ('M22','M23') and h=='I') and yes('SW_'+tag+'_HV') and yes('SW_'+tag+'_LV'):
            edges.append((tr[tag]['hv_bus'],tr[tag]['lv_bus']))
    if restore:
        # Idealised secondary link only. No new source introduced.
        edges.append(('BUS_LOAD_10_I','BUS_LOAD_10_II'))
    src={dict(MINE='BUS_GRID_35_MINE',NEW='BUS_GRID_35_NEW',ISLAND='BUS_NEW_35_I')[t['pcc']]}
    while True:
        after=src|{a for a,b in edges if b in src}|{b for a,b in edges if a in src}
        if src==after:break
        src=after
    return tuple(int('BUS_LOAD_10_'+s in src) for s in ('I','II'))
def powers(s,live):
    p=q=px=qx=0.
    for k,r in {**loads,**mot}.items():
        if live[int(r['bus'].endswith('_II'))]:continue
        a=-num(s,k+'_p_mw')
        b=a*(math.tan(math.acos(num(r,'cos_phi')))if k in mot else num(r,'q_rated_mvar')/num(r,'p_rated_mw'))
        p+=a;q+=b
        if k in mot or k.endswith('_IMPORTANT'):px+=a;qx+=b
    return {k:round(v,6) for k,v in [('失去负荷_MW',p),('必保_MW',px),('必保_Mvar',qx),('必保_MVA',math.hypot(px,qx)),('全负荷_MVA',math.hypot(p,q))]}
out=[]
for a in act:
    m=a['方式']
    s='S006' if m=='M21' else 'S003'
    assert num(sections[s],'GEN_A_p_mw')==num(sections[s],'GEN_B_p_mw')==0
    assert graph(m,set())==(1,1)
    cut=set(a['外部隔离接点'].split(';'))
    live=graph(m,cut)
    assert live==(int(a['第一段带电']),int(a['第二段带电'])),(m,a,live)
    out.append(dict(**a,断面=s,前置='OUT_TR_MAIN_I' if m in ('M22','M23') else 'NONE',
           供电路径校验='一致',**powers(sections[s],live)))
write('08_失灵后供电通路与负荷.csv',out)
both=[r for r in out if r['两段均失电']=='1']
assert len(both)==2
extra=[]
for row in both:
    m=row['方式']
    cut=set(row['外部隔离接点'].split(';'))
    assert graph(m,cut,True)==(0,0)
    for k,s in sections.items():
        if s['state']!='G':continue
        assert num(s,'GEN_A_p_mw')==num(s,'GEN_B_p_mw')==0
        extra.append(dict(方式=m,断面=k,来源=s['group'],时刻=s['hour'],前置=row['前置'],事故='站间Ⅱ回负荷端拒分',两段间增加无源联络后可达='均不可达',**powers(s,(0,0)),类型='归档动作对应断面' if k=='S003'else '沿用隔离接点的静态推演'))
assert len(extra)==66
write('08_双段失电负荷包络.csv',extra)
src=data(D/'04_首选与PF映射.csv')
groups=defaultdict(list)
for r in src:groups[r['section'],r['chosen_mode'],r['event']].append(r)
mat={(r['断面'],r['方式'],r['事故']):r for r in rows(D/'05_全矩阵比对.csv')}
assert len(groups)==1302
eq={(r['断面'],r['方式'],r['潮流事故'])for r in rows(N/'t4/44行前置事故比对.csv') if r['三字段一致']=='1'}
changes={r['断面']:r for r in rows(N/'02_并网断面回查.csv')}
u52={(r['year'],r['hour']):r for r in rows(N/'05_B52逐时调度.csv')}
sections52=[]
for k,r in changes.items():
    b=u52[r['年度'],r['小时']]
    sections52.append(dict(**r,B52储能_MW=b['bess_MW'],B52计划购电_MW=b['grid_MW'],B52期初SOC=b['SOC_start'],B52期末SOC=b['SOC_end']))
write('02_两档移峰断面对照.csv',sections52)
reg=[]
for key,rs in groups.items():
    k,m,e=key
    r=mat[key]
    has=(key in eq)
    prior=any(int(z['trace_same_mode_section'])>0 for z in rs)
    u=changes.get(k)
    delta=num(u,'修正储能_MW')-num(u,'原始储能_MW') if u else 0.
    info='原交接'
    if abs(delta)>1.e-6:info='出力变化，复验潮流及关联保护'
    elif u and abs(num(u,'修正期初SOC')-num(u,'原B期初SOC'))>1.e-6:info='仅起点变化，更新电量'
    v52=u52[u['年度'],u['小时']] if u else None
    delta52=num(v52,'bess_MW')-num(u,'原始储能_MW') if u else 0.
    assert (abs(delta52)>1e-6)==(abs(delta)>1e-6)
    reg.append(dict(断面=k,方式=m,事故=e,外网条件=' '.join(z['availability']for z in rs),映射行数=len(rs),
        最大支路=r['最大支路'],原负载率_pct=r['负载率_pct'],原超额定=r['超过额定'],
        原追踪前置='三项同' if has else ('方式断面同，事故异' if prior else '方式或断面异'),
        B50相对原储能变化_MW=round(delta,6),B52相对原储能变化_MW=round(delta52,6),变更影响=info,B52期初SOC=v52['SOC_start'] if u else '',B50期初SOC=u['修正期初SOC'] if u else ''))
assert sum(r['映射行数']for r in reg if r['原追踪前置']!='方式或断面异')==44 and sum(r['映射行数'] for r in reg if r['原追踪前置']=='三项同')==7
write('04_首选工况关联与变更影响.csv',reg)
u=[r for r in reg if r['断面']=='S003']
write('05_S003变更后复验.csv',u)
print('S003',len(u),sum(r['映射行数']for r in u),sum(bool(r['原超额定']) for r in u),Counter(r['原追踪前置']for r in u))
print('all',Counter(r['原追踪前置']for r in reg), Counter(r['变更影响']for r in reg))
print('cut',both[0],max(extra,key=lambda r:r['必保_MVA']))
print('P',min(r['必保_MW']for r in extra),max(r['必保_MW']for r in extra))
