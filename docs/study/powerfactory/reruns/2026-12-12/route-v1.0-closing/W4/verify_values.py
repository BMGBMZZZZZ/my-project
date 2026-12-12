from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sys
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from html.parser import HTMLParser
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
NUMBER = re.compile(r'(?<![A-Za-z\d_.])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?![\d])')
HAN = {'两':2,'二':2,'三':3,'四':4,'五':5,'六':6,'七':7,'八':8,'十':10,'一':1,'零':0}
HAN_COUNT = re.compile(r'(?<![一二三四五六七八九十第])([两二三四五六七八十])(?=个(?:原晚|原保持|三相|两相|区外|金属性|高阻|故障|点)|组(?:原窗|晚分位|金属性|高阻)|小时)')
META = re.compile(r'(?<![A-Za-z0-9])(?:V\d+(?:\.\d+)+|N[−–-]1(?:[−–-]1)?|3I[₀0]|[A-Z][A-Za-z_]*\d+(?:[._-]\d+)*[A-Za-z]*(?:/\d+)?|(?:87[LTB]|50BF|51[-−][UD]|67)(?=\s*(?:后备|方向|原|可|扩大|与|的|研究|在|保护|两端|均|也|电流|/|，|。|\||失去|方案)))(?![A-Za-z0-9])')
NAV = re.compile(r'(?:总报告|第|图册第|§)\s*\d+(?:\.\d+)*(?:(?:\s*[/、～–至]\s*§?\s*)\d+(?:\.\d+)*)*\s*(?:章|节|页|行)|(?:总报告\s*)?§\d+(?:\.\d+)*(?:[、，]\s*§?\d+(?:\.\d+)*)*')
STD = re.compile(r'(?:IEC|ISO|IEEE|GB\s*/?\s*T?|DL\s*/?\s*T?)\s*[A-Z]*\s*\d[\d.\/:：—-]*(?:\s*[-—:：]\s*\d+)*')
# Markdown hyperlinks are navigation metadata; labels remain visible for technical prose.
def visible(line):
    line = re.sub(r'\[([^\]]*)\]\((?:<[^>]*>|[^)]*)\)',r'\1',line)
    line = re.sub(r'\[([^\]]*)\]\[[^\]]+\]',r'\1',line)
    return line

def normalize(text):
    return str(HAN[text]) if text in HAN else text.replace(',','').replace('—','-').replace('：',':')

def numeric_tokens(line):
    mask=re.split(r'(?:证据入口|证据　|依据　|来源　)',visible(line),maxsplit=1)[0]
    # Section numbers, signatures, reference labels and dates are managed as metadata.
    if re.match(r'^\s*(?:\[|证据入口|阶段证据|证据索引|<div|【证据)',mask):
        return [],mask
    if re.search(r'(?:年\s*\d{1,2}\s*月\s*\d{1,2}\s*日)',mask) and len(mask)<80:
        return [],mask
    if mask.startswith('#'):
        mask=mask.lstrip('#').strip()
        mask=re.sub(r'^\d+(?:\.\d+)*[.、　\s]+(?!kV|项|号)', '', mask)
    mask=re.sub(r'^\s*\d+(?:\.\s+|、\s*)','',mask)
    def blank(m): return ' '*len(m.group())
    work=mask
    for p in (r'\([^()]*总报告\s*§[^()]*\)',r'（[^（）]*总报告\s*§[^（）]*）',r'\b(?:E\d{2}|W[1-4])\s*第?\s*[\d、，–—～-]+\s*行',r'(?:E|W)\d+[：:]\s*[\d–,、 -]+',r'第\s*\d+(?:\.\d+)*\s*[章节行]',r'(?:1|2|7)\s*(?=号)',STD,NAV,META,r'(?<!\d)(?:87|50|51)(?=[A-Z])',r'(?<!\d)67(?=\s*(?:统一|退出|扩|无|可|后备|方向|研究|与|均|两端|/|，|。|初始))'):
        work=re.sub(p,blank,work)
    hits=sorted(list(NUMBER.finditer(work))+list(HAN_COUNT.finditer(work))+list(STD.finditer(mask)),key=lambda m:m.start())
    return [(normalize(m.group()),m.start(),m.end()) for m in hits],mask

def fingerprint(s):
    return hashlib.sha256(s.encode('utf-8')).hexdigest()

def body_rows(path):
    for number,line in enumerate(path.read_text(encoding='utf-8-sig').splitlines(),1):
        yield number,line

def read_csv(path):
    with path.open(encoding='utf-8-sig',newline='') as f:
        return list(csv.DictReader(f))

def source_ledger():
    ledger={}
    for r in read_csv(HERE/'归档证据行.csv'):
        ledger[r['编号']+':'+r['原行']]=(r['原始路径'],r['原行'],r['原文'])
    for r in read_csv(HERE/'补充源行.csv'):
        ledger[r['键']]=(r['原始路径'],r['原行'],r['原文'])
    return ledger

def output_bytes(rows):
    buffer=io.StringIO(newline='')
    writer=csv.writer(buffer,lineterminator='\n')
    writer.writerow(['文件','行','行内序号','核查对象','提取值','来源值','单位或适用对象','来源文件','源行','源行取值位置','源证据上下文','比较口径','是否一致'])
    writer.writerows(rows)
    return buffer.getvalue().encode('utf-8-sig')

def expected_value(raw, rule):
    value=Decimal(normalize(raw))
    if rule=='exact': return value
    if rule.startswith('round:'):
        places=int(rule.split(':')[1]); return value.quantize(Decimal(1).scaleb(-places),rounding=ROUND_HALF_UP)
    if rule.startswith('scale:'):
        return value*Decimal(rule.split(':')[1])
    raise ValueError('未知比较规则 '+rule)

class Article(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stack=[]
        self.rows=defaultdict(list)

    def handle_starttag(self,tag,attrs):
        attr=dict(attrs)
        if tag in ('meta','link','hr','br','img','input'): return
        hide=tag in ('style','script','footer','head') or attr.get('class') in ('sources','clock','kicker') or re.match(r'^[xy]tick_',attr.get('id',''))
        self.stack.append((tag, bool(hide) or bool(self.stack and self.stack[-1][1])))

    def handle_endtag(self,tag):
        for j in range(len(self.stack)-1,-1,-1):
            if self.stack[j][0]==tag:
                del self.stack[j:]
                return

    def handle_data(self,data):
        if self.stack and self.stack[-1][1]: return
        data=data.strip()
        if not data: return
        data=re.sub(r'(?:图|表)\s*F6-\d+\s*','',data)
        self.rows[self.getpos()[0]].append(data)

def content_rows(path):
    if path.suffix=='.html':
        doc=Article()
        doc.feed(path.read_text(encoding='utf-8-sig'))
        return sorted((i,' ｜ '.join(t)) for i,t in doc.rows.items())
    return body_rows(path)

def documents():
    result=[]
    for part in ['F1','F2','F3','F4','F5','F6']:
        for path in sorted((ROOT/part).glob('*')):
            if path.name=='修改清单.md': continue
            if path.suffix in ('.md','.html'): result.append(path)
    return result

def context_key(line):
    # A new measurement, different unit, swapped roles or moved evidence needs review.
    tokens,visible_text=numeric_tokens(line)
    parts=[];previous=0
    for value,start,end in tokens:
        parts.extend([visible_text[previous:start],'♦']);previous=end
    parts.append(visible_text[previous:])
    return fingerprint(''.join(parts))

def engineering_fields(ledger):
    """Extract named columns or recompute published statistics only from frozen records."""
    used=set()
    def line(key):
        used.add(key)
        return ledger[key][2]
    def csv_set(prefix):
        rows=[]
        for key in sorted((k for k in ledger if k.startswith(prefix+':')),key=lambda k:int(k.split(':')[1])):
            rows.append((key,next(csv.reader([line(key)]))))
        headers=rows[0][1]
        return [(key,dict(zip(headers,values))) for key,values in rows[1:]]
    def put(name,values,field,result):
        keys=list(values)
        path=ledger[keys[0]][0]
        origins=','.join(ledger[key][1] for key in keys)
        if len({ledger[k][0] for k in keys})>1:
            path=' + '.join(ledger[k][0]+':'+ledger[k][1] for k in keys)
            origins='各文件所列行'
        ledger['复算:'+name]=(path,origins,field+' = '+str(result))

    r=csv_set('E21')
    for name,label in [('重要','IMPORTANT'),('一般','GENERAL')]:
        rows=[(k,v) for k,v in r if v['口径']=='离网与恢复' and v['序列']=='ISL_NIGHT_Y0001' and v['间隔']=='LOAD_II_'+label]
        assert len(rows)==1,(rows,label)
        k,v=rows[0]
        for fname,col in [('逐时下限','下限_A'),('现行门槛','向上取整10A'),('原始门槛','原研究值_A')]:
            put(name+fname,[k],'首年离网/恢复Ⅱ段 '+col,v[col])

    for mode,key in [('基准频偏','RAWFA:367'),('同下垂频偏','RAWFB:367'),('调下垂频偏','RAWFC:367')]:
        raw=line(key)
        if '"max_frequency_abs_deviation_hz"' not in raw: raise ValueError(key+' 频偏字段不匹配')
        val=Decimal(raw.partition(':')[2].strip().rstrip(','))
        if mode=='基准频偏': base=val
        else: put(mode,['RAWFA:367',key],('A1 5 ms / B1 2.5 ms' if mode=='同下垂频偏' else 'A1 与 B1 均 5 ms')+'，(A1−B1)/A1 × 100%', (base-val)/base*100)

    rows=csv_set('RAWSOC')
    selected=[(k,v) for k,v in rows if v['mode']=='e4_peak_reusing_hourly_shape' and v['losses_proportional']=='0.02']
    if len(selected)!=1: raise ValueError('7 号 E4 两小时窗选行不唯一')
    k,v=selected[0]
    put('七号预留',[k],'E4 逐时 2% 附加 reserve_rounded_up_percent',v['reserve_rounded_up_percent'])
    put('七号附加',[k],'E4 逐时 losses_proportional × 100%',Decimal(v['losses_proportional'])*100)
    rows=csv_set('E06')
    for k,v in rows:
        if v['scenario']=='essential30':
            if v['essential_deficit_windows']!='0': raise ValueError('T4 必保两小时出现不足窗口')
            put('T4预留',[k],'essential30 reserve × 100%，必保不足窗为零',Decimal(v['reserve'])*100)
    for field,func,tag in [('upstream_coord_floor_a',max,'主变实流下限'),('upstream_near_ceiling_a',min,'主变近备上限')]:
        rows=csv_set('WK4')
        winner=func(rows,key=lambda t:Decimal(t[1][field]))
        put(tag,[k for k,v in rows],field+' 逐故障 '+func.__name__+'，控制行 '+ledger[winner[0]][1],winner[1][field])
    for label,col in [('四台下限','上级配合下限_A'),('四台上限','上级灵敏上限_A')]:
        k,v=next((k,v) for k,v in csv_set('RAWFOUR') if k=='RAWFOUR:6')
        put(label,[k],col+' 四台 1.5 In 窗口',v[col])

    rows=csv_set('W1PF')
    hits={'高阻保持':[], '高阻晚分':[], '金属正确':[]}
    for k,v in rows:
        t=v['实际分位_s']
        if v['组别']=='高阻' and t=='' and v['观察结论']=='观察窗内保持合位': hits['高阻保持'].append(k)
        if v['组别']=='高阻' and t and Decimal(t)>2: hits['高阻晚分'].append(k)
        if v['组别']=='金属性对照' and t and Decimal(t)<=2 and v['其余开关']=='保持合位': hits['金属正确'].append(k)
    for name,keys in hits.items(): put(name,keys,'W1 PF 同组记录 count '+name,len(keys))
    rows=csv_set('PAIR')
    for fault,label in [('LL','两相'),('LLG','两相接地')]:
        for gate in ['名义','偏差']:
            matches=[(k,v) for k,v in rows if v['故障']==fault and v['门组合']==gate and v['同点结论']=='同点通过']
            k,v=max(matches,key=lambda a:Decimal(a[1]['电阻_ohm']))
            put('高阻'+label+gate,[k],gate+' '+fault+' 同点通过 max(电阻_ohm)',v['电阻_ohm'])
    rows=csv_set('W2PF')
    for label,fault,criterion in [('三相分位','3PH','分位后告警'),('两相初警','LL','初始告警')]:
        subset=[(k,v) for k,v in rows if v['故障']==fault and v[criterion]=='1']
        if fault=='3PH': subset=[(k,v) for k,v in subset if v['本馈线实际分位_s']]
        put(label,[k for k,v in subset],fault+' count('+criterion+'=1)',len(subset))
    for n,label in [(2,'四台重要分位'),(8,'单台一般分位')]:
        k,v=next((k,v) for k,v in rows if k=='W2PF:'+str(n))
        put(label,[k],'本馈线实际分位_s；'+v['馈线']+'，三相',v['本馈线实际分位_s'])
    rows=csv_set('E26')
    hits=[k for k,v in rows if v['复核']=='证据不足']
    put('E4不足',hits,'复核=证据不足 count',len(hits))
    put('切区八对',[k for k,v in csv_set('E25')],'原区组缺测数据行 count',len(csv_set('E25')))
    for frm,case in [('1.0','单台起动'),('1','起动惯量')]:
        target='shaft_MW_per_LF' if case=='单台起动' else 'inertia_s'
        rows=[(k,v) for k,v in csv_set('MSTART') if v['screen']=='通过']
        k,v=max(rows,key=lambda a:Decimal(a[1]['shaft_MW_per_LF']))
        put(case,[k],'START 已通过最大单台轴功率档，'+target,v[target])
    for name,field in [('接地残流下限','metallic_min_a'),('接地残流上限','metallic_max_a')]:
        k,v=next((k,v) for k,v in csv_set('GND') if v['option']=='coil_over_8pct')
        put(name,[k],'coil_over_8pct '+field,v[field])
    for key,field,scale,precision,tag in [('GATE:8','minimum_line_pu',1,2,'BC10低压'),('GATE:20','minimum_line_pu',1,2,'LF2低压'),('GATE:9','negative_pu',1,2,'负序许可'),('GATE:11','pickup_A',1,0,'BC10电流'),('GATE:23','pickup_A',1,0,'LF2电流'),('GATE:12','timer_s',1000,0,'BC10延时'),('GATE:24','timer_s',1000,0,'LF2延时')]:
        raw=line(key); assert '"'+field+'"' in raw,(key,raw)
        val=Decimal(raw.partition(':')[2].strip().rstrip(','))*scale
        put(tag,[key],field+' × '+str(scale),val.quantize(Decimal(1).scaleb(-precision),rounding=ROUND_HALF_UP))
    for limit in ('1.1','1.5'):
        k,v=next((k,v) for k,v in csv_set('S2CHAIN') if v['方式']=='I01_ES2' and v['段']=='2' and v['上级']=='BC35' and v['限流倍数']==limit and v['下级为原候选']=='True')
        put('串联实流下限'+limit,[k],'I01_ES2 Ⅱ段 BC35 E2级差下限_A',v['E2级差下限_A'])
        put('串联上限'+limit,[k],'I01_ES2 Ⅱ段 BC35 灵敏上限_A',v['灵敏上限_A'])
    return used

def compare(write=False):
    profile=json.loads((HERE/'参数取证映射.json').read_text(encoding='utf-8'))
    ledger=source_ledger()
    engineering_fields(ledger)
    frozen=profile['证据摘要']; profile=profile['逐行']
    for key,hashvalue in frozen.items():
        source,lineno,ex=ledger[key]
        if fingerprint(ex)!=hashvalue: raise ValueError(key+' 冻结证据行发生变化')
        if not key.startswith('复算:') and source.startswith(('W1/','W2/')) and (ROOT/source).is_file():
            live=(ROOT/source).read_text(encoding='utf-8-sig').splitlines()[int(lineno)-1]
            if live!=ex: raise ValueError(key+' 包内原始记录与冻结摘录不符')
    reports=[]
    problems=[]
    seen=set()
    for path in documents():
        doc=path.relative_to(ROOT).as_posix()
        for line_num,line in content_rows(path):
            tokens,statement=numeric_tokens(line)
            if not tokens: continue
            rowid=f'{doc}:{line_num}'
            record=profile.get(rowid)
            if not record:
                problems.append(f'{rowid} 新发现的数值行尚无证据映射')
                continue
            seen.add(rowid)
            context_ok=context_key(line)==record['语境']
            if not context_ok: problems.append(f'{rowid} 参数对象或单位发生变化')
            if len(tokens)!=len(record['参数']):
                problems.append(f'{rowid} 数值个数改变')
            for i,(point,selection) in enumerate(zip(tokens,record['参数']),1):
                key,start,end,rule,label=selection
                source,sline,excerpt=ledger[key]
                observed,left,right=point
                raw=excerpt[start:end]
                good=normalize(raw)==observed if rule=='literal' else expected_value(raw,rule)==Decimal(observed)
                consistent=good and context_ok
                if not consistent: problems.append(f'{rowid} 第{i}项 {observed} 与 {key} 核查差异')
                reports.append([doc,line_num,i,statement[max(0,left-16):min(len(statement),right+22)],observed,raw,label,source,sline,f'{start+1}–{end}',excerpt[max(0,start-22):end+27],rule,'一致' if consistent else '不一致'])
    for missing in sorted(set(profile)-seen):
        problems.append(missing+' 原数值行缺失')
    result=output_bytes(reports)
    if not problems and write:
        (HERE/'数值比对.csv').write_bytes(result)
    if not write and (not (HERE/'数值比对.csv').exists() or (HERE/'数值比对.csv').read_bytes().replace(b'\r\n',b'\n')!=result):
        problems.append('留存比对表缺失或与本次扫描结果不同')
    for problem in problems[:24]: print(problem,file=sys.stderr)
    print(f'核对 {len(reports)} 项，{len(seen)} 个数值行；异常 {len(problems)} 项')
    return 1 if problems else 0

if __name__=='__main__':
    parser=argparse.ArgumentParser(description='从冻结原证据指定字段重读并逐行比较结项材料。默认只读。')
    parser.add_argument('--write',action='store_true',help='全部一致时生成数值比对.csv')
    sys.exit(compare(parser.parse_args().write))

