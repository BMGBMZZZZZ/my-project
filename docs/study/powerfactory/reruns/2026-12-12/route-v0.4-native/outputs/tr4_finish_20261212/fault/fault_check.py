"""回查已有 T4 同键原表。无 PF 调用。Python 3.10+，直接运行本文件。"""
from pathlib import Path
from csv import DictReader, DictWriter
from math import hypot, sqrt, isclose
from collections import Counter
from hashlib import sha256
HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]
K=ROOT/'outputs/tr4_v03_20261211/t4_module_cards'
S=ROOT/'outputs/tr4_full_closure_20261211/step6'
HAND=ROOT/'TR4_T4_my-project/docs/study/results/pf_handover/T4'
def read(p):
    with p.open(encoding='utf-8-sig',newline='') as f: return list(DictReader(f))
def save(name,rows):
    with (HERE/name).open('w',encoding='utf-8-sig',newline='') as f:
        w=DictWriter(f,fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)
files=dict(feeder=K/'k4_island_feeders.csv',station=K/'k4_island_station_line.csv')
pf=read(K/'t1_pf_faults.csv')
k4={k:read(p) for k,p in files.items()}
hit=read(S/'abc_pf_model_comparison.csv')
abc=read(S/'abc_crosscheck.csv')
sec={s['section_id']:s for s in read(HAND/'sections.csv')}
t2={int(s['source_line']):s for s in read(K/'t2_feeder_points.csv') if s['origin']=='PF' and s['mode']=='M21' }
line=next(x for x in read(HAND/'build/line.csv') if x['line_id']=='LINE_STATION_I')
z=hypot(float(line['r_ohm_per_km']),float(line['x_ohm_per_km']))
alias={'F_I_IMPORTANT':'LOAD_I_IMPORTANT','F_I_GENERAL':'LOAD_I_GENERAL','LINE_I_05':'0.05','LINE_I_50':'0.50','LINE_I_95':'0.95'}
def key(x):
    return x['section'], int(x['bess_count']),alias.get(x['location'],x['location']),x['fault'],float(x.get('pcs_limit_pu') or x['pcs_limit'])
def match(a,b):
    assert isclose(float(a),float(b),rel_tol=1e-10,abs_tol=1e-9),(a,b)
idx={key(x):x for x in abc if float(x['negative_gain'])==0.5}
assert len(hit)==len(set(map(key,hit)))==len(idx)==648
assert set(map(key,hit))=={key(x) for x in pf if x['mode']=='M21'}
out=[]
p0=[1014,1010,1038,1042,1050,1046,1074,1078,1030,1034,510,582,942,978]
for x in hit:
    i=int(x['pf_source_line'])
    r=pf[i-2]
    k=k4[x['domain']][int(x['k4_source_line'])-2]
    assert key(r)==key(k)==key(x)
    assert (r['mode'],r['event'],r['method'],r['valid'],r['ldf_valid'],r['rc'],r['errors'])==('M21','NONE','complete','1','1','0','0')
    assert k['mode']=='T4-M21' and k['valid']=='1' and x['valid']=='True'
    assert r['warnings']==x['pf_warning_count']
    f=float(r['fault_current_ka'])
    a=float(idx[key(x)]['phase_fault_max_ka'])
    match(f,x['pf_max_fault_ka'])
    match(a,x['phase_fault_max_ka'])
    match(max(float(k['i'+ph+'_ka']) for ph in 'abc'),x['k4_fault_max_ka'])
    match(f-a,x['signed_pf_minus_abc_ka'])
    s=sec[x['section']]
    pv=sum(float(s['PV_'+ph+'_p_mw']) for ph in 'ABCD')
    tri=r['fault']=='3PH'
    fd=x['domain']=='feeder'
    loc=r['location']
    bus=loc in ('NEW35','LOAD35','LOAD10_I','LOAD10_II')
    point='10kV' if fd or loc.startswith('LOAD10') else '35kV'
    d=dict(priority='P0' if i in p0 else ('P1' if tri else 'P2'),pf_source_line=i,k4_source_line=x['k4_source_line'],domain=x['domain'],mode=r['mode'],method=r['method'],event=r['event'],section=r['section'],hour=s['hour'],pv_dispatch_mw=pv,bess_count=r['bess_count'],pcs_limit_pu=r['pcs_limit'],location=loc,k4_location=x['location'],class_kv=point,fault=r['fault'],warnings=int(r['warnings']),pf_fault_ka=f,abc_fault_ka=a,pf_minus_abc_ka=f-a,pct_of_abc=100*(f-a)/a,abc_minus_k4_ka=a-float(x['k4_fault_max_ka']),pf_pcs_max_pu=x['pf_peak_pcs_phase_pu'],abc_pcs_max_pu=x['pcs_cap_measured_pu'],pf_3ph_target_bus_u_pu=r[loc+'_u1_pu'] if bus and tri else '',pf_3ph_feeder_head_ka='',k4_3ph_feeder_head_ka='',pf_3ph_head_u_pu='',k4_3ph_head_u_pu='',pf_3ph_abs_u_i_ohm='',k4_3ph_abs_u_i_ohm='',pf_t2_low_u_sens='',k4_same_formula_sens='',screen_disagrees='')
    if tri and fd:
        u=float(r['feeder_pu_u1'])
        v=float(k['local_u_min_ll_pu'])
        j=float(r[loc+'_max_ka'])
        h=float(k['feeder_i_max_ka'])
        match(u,r['LOAD10_I_u1_pu'])
        match(.4/u,t2[i]['low_u_sens'])
        match(j*1000,t2[i]['measured_i_max_a'])
        d.update(pf_3ph_feeder_head_ka=j,k4_3ph_feeder_head_ka=h,pf_3ph_head_u_pu=u,k4_3ph_head_u_pu=v,pf_3ph_abs_u_i_ohm=u*10/sqrt(3)/j,k4_3ph_abs_u_i_ohm=v*10/sqrt(3)/h,pf_t2_low_u_sens=.4/u,k4_same_formula_sens=.4/v,screen_disagrees=int((.4/u>=1.3)!=(.4/v>=1.3)))
    out.append(d)
out.sort(key=lambda d:(d['priority'],p0.index(d['pf_source_line']) if d['priority']=='P0' else -abs(d['pf_minus_abc_ka'])))
save('pairs_648.csv',out)
save('first_14.csv',out[:len(p0)])
clean=[d for d in out if not d['warnings']]
assert len(clean)==156 and all(d['fault']=='3PH' for d in clean)
summary=[]
for name in sorted(set(x['section'] for x in out)):
    for level in ('10kV','35kV'):
        g=[x for x in clean if x['section']==name and x['class_kv']==level]
        big=max(g,key=lambda x:abs(x['pf_minus_abc_ka']))
        summary.append(dict(section=name,class_kv=level,n=len(g),pv_mw=big['pv_dispatch_mw'],minimum_signed_ka=min(t['pf_minus_abc_ka'] for t in g),maximum_signed_ka=max(t['pf_minus_abc_ka'] for t in g),largest_abs_pf_line=big['pf_source_line']))
save('clean_by_section.csv',summary)
src=[*files.values(),K/'t1_pf_faults.csv',K/'t2_feeder_points.csv',K/'scan.py',K/'settings.py',S/'phase_domain.py',S/'abc_pf_model_comparison.csv',S/'abc_crosscheck.csv',HAND/'sections.csv',HAND/'build/line.csv']
save('input_sha256.csv',[dict(file=p.relative_to(ROOT).as_posix(),sha256=sha256(p.read_bytes()).hexdigest()) for p in src])
for sect in ['S042','other']:
    g=[d for d in clean if d['domain']=='feeder' and (d['section']=='S042')==(sect=='S042')]
    print(sect,len(g),sum(d['screen_disagrees'] for d in g),min(d['pf_3ph_abs_u_i_ohm'] for d in g),max(d['pf_3ph_abs_u_i_ohm'] for d in g))
print('reference Z',z,'max abc/k4',max(abs(d['abc_minus_k4_ka']) for d in out))
print(out[0]);print(out[2])
print(Counter((d['fault'],bool(d['warnings'])) for d in out))
for lvl in ('10kV','35kV'):
    g=[d for d in clean if d['class_kv']==lvl]
    print(lvl,len(g),min(d['pf_minus_abc_ka'] for d in g),max(d['pf_minus_abc_ka'] for d in g))
