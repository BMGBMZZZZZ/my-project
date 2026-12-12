"""从 V0.3 冻结相量重新搜索候选门槛的临界点，不写入原工程。"""
from audit_core import *
sys.dont_write_bytecode = True
sys.path.insert(0, str(K))
import k4_coordination as solver
from k4_coordination import iso

env = data(D/'07_馈线包络.csv')
amps = {n:max(int(x['向上取整10A']) for x in env if x['间隔'].endswith('_'+n.removeprefix('LOAD_I_'))) for n in iso.FEEDERS}
assert amps == {'LOAD_I_IMPORTANT':340, 'LOAD_I_GENERAL':790}
network = {n:data(HAND/'build'/f'{n}.csv') for n in ('load','motor','line','transformer','static_generator','earthing_transformer','shunt')}
samples = [r for r in rows(HAND/'sections.csv') if r['state']=='I' and not any(float(r[g+'_p_mw']) for g in ('GEN_A','GEN_B'))]
def base_points(file,field):
    return [r for r in rows(iso.EXPORTS/file) if r['mode_id']=='T4-M21' and r['event_id']=='NONE' and r[field]!='NA']
ctrl = base_points('pkg2_controls.csv','value')
vm = base_points('pkg2_bus.csv','vm_pu')
metal = {key(r,'section bess_count feeder pcs_limit_pu fault'):dict(r,source='k4_island_feeders.csv',source_line=i)
         for i,r in enumerate(rows(K/'k4_island_feeders.csv'),2) if r['neg_strategy']=='admittance_0.5'}
cand = solver.records(network,samples,ctrl,vm,amps,metal)
assert len(cand)==72 and all(x['valid'] for x in cand)
tab('t4_protect_K4_72.csv',cand)
by_group=[]
for name,collection in [('原330_770',data(K/'k4_coordination_boundary.csv')), ('试算340_790',cand)]:
    for count,lim in it.product([4,1],[1.5,1.1]):
        group=[r for r in collection if int(r['bess_count'])==count and float(r['pcs_limit'])==lim]
        assert len(group)==(32 if count==4 else 4)
        assert all(abs(float(r['downstream_boundary_a'])-float(r['downstream_pickup_a']))<.001 for r in group)
        low=max(1.1*float(r['upstream_boundary_max_a']) for r in group)
        high=min(float(r['upstream_metallic_min_faulted_phase_a'])/1.3 for r in group)
        sample=min(group,key=lambda r:float(r['near_backup_upper_1p3_a']))
        by_group.append(dict(门槛=name,台数=count,限流=lim,工况=len(group),上级配合下限_A=low,上级灵敏上限_A=high,
            窗口存在=int(low<=high),是否包含2200_A=int(low<=2200<=high),上限控制点=sample['section']+'/'+sample['feeder']+'/'+sample['fault'],
            最大门槛残差_A=max(abs(float(r['pickup_residual_a'])) for r in group)))
tab('t4_protect_K4_窗口.csv',by_group)
win=[]
for i,x in enumerate(rows(K/'t2_feeder_windows.csv'),2):
    if x['role'] not in ('base','conditional_single_s_circle','conservative_1p1'):continue
    tag=x['feeder']
    name=tag.removeprefix('LOAD_I_')
    peak=max(float(v['下限_A']) for v in env if v['间隔'].endswith('_'+name))
    peak1=max(float(v['下限_A']) for v in env if v['间隔']==tag)
    limit=float(x['measured_i_min_faulted_a'])/1.5
    assert abs(limit-float(x['upper_a']))<1e-6
    win.append(dict(原表行=i,方式=x['mode'],样本=x['role'],限流=x['pcs_limit'],间隔=tag,
        原门槛_A=x['pickup_study_a'],原灵敏系数=x['selected_current_sensitivity'],两段共用负荷下限_A=peak,
        本段负荷下限_A=peak1,最小两相故障电流_A=x['measured_i_min_faulted_a'],本段灵敏上限_A=limit,试算_A=amps[tag],
        试算灵敏系数=1.5*limit/amps[tag],两段共用筛查满足=int(peak<=amps[tag]<=limit),
        证据=x['source'].split('\\')[-1],行号=x['source_line']))
tab('t4_protect_灵敏度.csv',win)
dump('t4_protect_K4.json',{'M21':by_group,'不满足样本':[s for s in win if not s['两段共用筛查满足']]})
source_ledger([K/'t2_feeder_windows.csv',K/'k4_coordination.py',K/'k4_island.py',K/'k4_coordination_boundary.csv',
               K/'k4_island_feeders.csv',OLD/'k4/run_k4.py',HAND/'sections.csv',iso.EXPORTS/'pkg2_bus.csv',
               iso.EXPORTS/'pkg2_controls.csv',D/'07_馈线包络.csv',*[HAND/'build'/f'{n}.csv' for n in network]],
              't4_protect_K4_原始文件.csv')
print(by_group)
