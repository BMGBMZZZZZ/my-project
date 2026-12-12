"""T4 原生证据逐行核查，复跑仅写入本脚本所在目录。"""
from audit_core import *
Q = L/'t4_protection'
used=set()
def source(p):
    used.add(p)
    return p
def table(p):return data(source(p))
def obj(p):return js(source(p))
def close(a,b):return abs(float(a)-float(b))<1e-5
def valid_key(x,fields):
    return tuple(str(x[c]) if x[c]!=None else '' for c in fields.split())
def save_table(tag,records):tab('t4_protect_'+tag+'.csv',records)
def modes():
    topo={x['mode_id'][3:]:x for x in table(U/'source/topology/T4/modes.csv')}
    cover={x['mode_id'][3:] for x in table(HAND/'modes.csv')}
    reg={x['mode']:x for x in table(Z/'t4_mode_register.csv')}
    labels={m:('交接' if m in cover else '候选' if x['legal']=='1' else '未准入') for m,x in topo.items()}
    assert set(topo)==set(reg)=={f'M{i:02d}'for i in range(1,25)} and len(cover)==5
    a=table(Z/'t4_mode_scan.csv')
    fields='mode method pcs_limit plan_signal'
    input_fields=fields+' location fault'
    warning={valid_key(r,input_fields):r for r in obj(Z/'t4_mode_warnings.json')}
    pre={valid_key(r,fields):r for r in obj(Z/'t4_mode_prefault.json')}
    positions=['0.05','0.50','0.95','II_0.05','II_0.50','II_0.95']
    feeders=['LOAD_'+i+'_'+n for i,n in it.product(('I','II'),('IMPORTANT','GENERAL'))]
    locations=positions+feeders+['NEW35','LOAD35','LOAD10_I','LOAD10_II','NEW35_II','LOAD35_II']
    relays=feeders+['_'.join(t) for t in it.product(('87','67'),('I','II'),('NEW','LOAD'))]
    active=set()
    expected_flags={}
    for m,x in topo.items():
        assert x['legal']==reg[m]['old_legal'] and x['violations']==reg[m]['old_violations']
        island=x['pcc']=='ISLAND'
        for (method,cap),signal in it.product([('complete','1.1'),('complete','1.5')] if island else [('iec_max',''),('iec_min','')],['verified_mode','loss_default']):
            k=(m,method,cap,signal)
            z=pre[k]
            assert z['prefault_valid'] and z['prefault']['valid'] and z['prefault']['mode']=='T4-'+m
            assert z['prefault']['section']==('S006' if island else 'S003')
            expected_flags[m]=z['prefault']['topology_allowed']
            for loc,f,tag in it.product(locations,['3PH','LL','LG','LLG'],relays):
                active.add(k+(loc,f,tag))
    assert len(active)==len(a)==73728 and len(pre)==96
    counts=C.defaultdict(C.Counter)
    pairs=C.defaultdict(dict)
    revised=[]
    flagged=[]
    for i,r in enumerate(a,2):
        k=key(r,input_fields)
        m,method,cap,signal,loc,f=k
        tag=r['relay']
        active.remove(k+(tag,))
        cat=labels[m]
        flags=counts[m]
        flags['装置行']+=1
        flags['重分类行']+=int(cat=='未准入' and r['mode_class']=='candidate')
        assert r['mode_class']==reg[m]['mode_class'] and int(r['rc'])==0 and r['pre_valid']=='1'
        w=warning.get(k,{})
        assert not w.get('error') and int(r['warning_count'])==len(w.get('warning',[]))
        flags['有警告行_可重叠']+=bool(w)
        zone=2 if signal=='loss_default' or cap else 1
        assert int(r['zone'])==pre[k[:4]]['zone']==zone and r['case']==pre[k[:4]]['prefault']['section']
        name=tag.split('_')[0]
        nominal={'87':.03,'67':(.9,.6)[zone-1],'LOAD':(.3,.2)[zone-1]}[name]
        assert close(r['nominal_command_s'],nominal)
        out=bool(r['command_s'])
        if out:assert close(r['prospective_open_s'],num(r,'command_s')+.06)
        else:assert not r['prospective_open_s']
        inzone=loc in positions and tag.startswith('87_'+('II' if loc.startswith('II_') else 'I')+'_')
        expect=('scope_gap' if inzone and f=='LG' else 'trip' if inzone or (loc==tag and f!='LG')
            else 'no_trip' if name=='87' or loc==tag else 'back_up')
        assert expect==r['expected']
        note=''
        if cat=='未准入':result='未准入诊断'
        elif cap and f!='3PH':result='孤岛不对称待相域'
        elif w:result='数值告警'
        else:
            if out:assert close(r['command_s'],nominal+{'67':.02,'87':.025,'LOAD':.01}[name])
            if expect=='trip':result='预期出口' if out else '漏动'
            elif expect=='no_trip':result='预期闭锁' if not out else '误动'
            elif expect=='scope_gap':result='站线接地缺口'
            else:result='备查'
            pairs[(m,method,cap,loc,f,tag)][signal]=(out,num(r,'command_s'),nominal,zone)
            if name=='LOAD':
                old,new=(330,340) if 'IMPORTANT' in tag else (770,790)
                if loc==tag and f!='LG':
                    assert num(r,'phase_CT_primary_A')>=old and out
                    flags['本馈相间电流筛查行']+=1
                    flags['电流不足试算门槛1.5倍行']+=int(num(r,'phase_CT_primary_A')<new*1.5)
                elif num(r,'phase_CT_primary_A')>=old and not out:
                    note='区外大电流无出口，禁止据此字段重判'
                    flags['区外大电流无出口']+=1
                    flagged.append(dict(原行=i,分类=cat,**r))
        flags[result]+=1
        revised.append(dict(原行=i,方式=m,原分类=r['mode_class'],复核分类=cat,原约束=topo[m]['violations'],
            断面=r['case'],算法=method,限流=cap,信号=signal,定值区=zone,位置=loc,故障=f,元件=tag,
            原状态=r['assessment'],复核状态=result,告警条数=r['warning_count'],出口_s=r['command_s'],说明=note))
    assert not active
    for k,item in pairs.items():
        u,v=(item[t] for t in ('verified_mode','loss_default'))
        assert u[0]==v[0] and (not u[0] or close(u[1]-v[1],u[2]-v[2]))
        counts[k[0]]['配对有出口' if u[0] else '配对无出口']+=1
        counts[k[0]]['实际改变延时对数']+=int(u[0] and u[2]!=v[2])
        counts[k[0]]['两次均为区2有出口']+=int(u[0] and u[3]==v[3]==2)
    table_summary=[]
    totals=C.defaultdict(C.Counter)
    for m,cat in labels.items():
        c=counts[m]
        assert c['装置行']==3072 and not c['漏动'] and not c['误动']
        totals[cat].update(c)
        table_summary.append(dict(方式=m,复核分类=cat,原约束=topo[m]['violations'],原标签=reg[m]['mode_class'],
            原预故障允许=expected_flags[m],**c))
    for r in table_summary:
        for name in sorted(set().union(*totals.values())):r.setdefault(name,0)
    save_table('方式汇总',table_summary)
    save_table('逐行复核',revised)
    save_table('区外量测待查',flagged)
    weak=table(Q/'weak_feed_native_readbacks.csv')
    assert len(weak)==156
    for x in weak:
        for end,pr in it.product(['NEW','LOAD'],['87','67']):
            h=a[int(x[end+'_'+pr+'_line'])-2]
            assert key(h,'mode method pcs_limit location fault')==key(x,'mode method limit_in loc fault')
            assert h['plan_signal']=='verified_mode' and h['relay']==pr+'_'+('II_' if x['loc'].startswith('II_') else 'I_')+end
            assert h['command_s']==x[end+'_'+pr+'_time_s'] and not int(h['warning_count'])
            if pr=='67':assert close(h['phase_CT_primary_A'],x[end+'_67_amps'])
    return dict(预故障=len(pre),工况=len(a)//12,告警工况=len(warning),分类=totals,弱馈单端67=sum(x['directional_ends']=='1' for x in weak),
        弱馈小于1点3倍=sum(min(num(x,'LOAD_67_amps'),num(x,'NEW_67_amps'))<1.3*860 for x in weak))
def trace_check(log):
    assert log['code']==0 and not log['remaining_step']
    contact={}
    warnings=len(log['begin']['warnings'])
    for s in log['steps']:
        warnings+=len(s['output']['warnings'])
        for t,z in s['relay'].items():
            if not z['tripped']:continue
            for b,v in z['switches'].items():
                if v is not None and s['at_s'] is not None and close(v,s['at_s']):
                    contact[t,b]=s['at_s']
    return contact,warnings

def chains():
    raw={p:table(K/p) for p in ('t1_pf_faults.csv','k4_island_feeders.csv','k4_island_station_line.csv')}
    links=table(K/'time_chain.csv')
    assert len(links)==7920
    assert len(index(links,'point_id scenario'))==7920
    points={}
    counters=C.defaultdict(C.Counter)
    for x in links:
        p,i=x['source_file'],int(x['source_line'])
        rawpoint=raw[p][i-2]
        assert key(rawpoint,'section fault bess_count')==key(x,'section fault bess_count')
        points.setdefault((p,i),set()).add(x['scenario'])
        stats=counters[x['scenario']]
        stats['条数']+=1
        if x['nominal_isolation_s']:
            assert close(num(x,'nominal_isolation_s')+num(x,'margin_2s_budget_s'),2)
            assert close(num(x,'substitute_command_s')+num(x,'breaker_open_s'),num(x,'nominal_isolation_s'))
            stats['有时限预算']+=1
        else:assert x['fault']=='LG' and not x['margin_2s_budget_s']
        stats['静态路径获支持']+=int(x['nominal_path_statically_supported'])
        if x['margin_2s_conditional_s']:
            assert x['nominal_path_statically_supported']=='1' and close(x['margin_2s_conditional_s'],x['margin_2s_budget_s'])
            assert x['fault']=='3PH' and num(x,'pcs_u1_min_pu')<.3
            stats['有条件静态裕度']+=1
    assert len(points)==sum(map(len,raw.values()))==2376
    assert all(s in [{'normal','primary_refusal','breaker_failure'},{'normal','primary_refusal','breaker_failure_load','breaker_failure_new'}] for s in points.values())
    save_table('时序统计',[dict(情景=k,条数=v['条数'],有时限预算=v['有时限预算'],静态路径获支持=v['静态路径获支持'],有条件静态裕度=v['有条件静态裕度'])for k,v in counters.items()])
    d=table(K/'t4_native_scan.csv')
    obs=index(d,'t1_line relay')
    assert len(obs)==6480
    for r in d:
        m=raw['t1_pf_faults.csv'][int(r['t1_line'])-2]
        assert key(r,'mode section method pcs_limit bess_count location fault')==key(m,'mode section method pcs_limit bess_count location fault')
    comp=table(K/'t3_t4_point_comparison.csv')
    assert len(comp)==2220
    for x in comp:
        a=obs[x['source_line'],x['relay']]
        assert x['decision']==a['assessment'] and close(num(x,'pf_reported_command_s'),num(a,'native_relay_s'))
    terms=obj(K/'t4_relay_readback.json')
    old=table(K/'t4_trace_verified.csv')
    tr=obj(K/'t4_trace_commands.json')
    assert len(old)==6*len(tr)==942
    summary=[]
    for i,item in enumerate(tr):
        trace=item['trace']
        contacts,warnings=trace_check(trace)
        f={'0':'3PH','1':'LL','3':'LLG'}[trace['event_settings']['i_shc'][0]]
        assert f==('LLG' if item['fault']=='LG' else item['fault'])
        for r in old[6*i:6*(i+1)]:
            assert key(r,'mode section location fault scenario')==key(item,'mode section location fault scenario')
            b=terms[r['relay']]
            at=contacts.get((b['relay'],b['breaker']))
            assert bool(at)==bool(r['trace_switch_confirmed_s']) and (at is None or close(at,r['trace_switch_confirmed_s']))
            assert not (yes(r,'breaker_blocked') and at)
            assert warnings==int(r['warnings'])
        summary.append(dict(序号=i+1,方式=item['mode'],断面=item['section'],位置=item['location'],工况=item['scenario'],
            限流=item['pcs_limit'],台数=item['bess_count'],原故障=item['fault'],核对故障=f,原事件编号=trace['event_settings']['i_shc'][0],
            开断触点=' | '.join(f'{tag}/{cb}={v:.4f}' for (tag,cb),v in contacts.items()),警告数=warnings,需按补验替代=int(item['fault']=='LG')))
    save_table('历史追踪状态',summary)
    reg=obj(Q/'native_study_source.json')
    exp=obj(K/'t4_pfd_export.json')
    ext=obj(Z/'t4_expanded_reimport.json')
    assert reg['sha256']==exp['source_sha256']==ext['source_sha256']==sha(source(ROOT/reg['source']))
    assert sha(source(K/exp['file']))==exp['sha256'] and sha(source(Z/'T4_Expanded_Relays.pfd'))==ext['package_sha256']
    assert all(x['verified'] and x['ldf_rc']==x['trace_rc']==0 for x in obj(K/'t4_pfd_reimport.json').values())
    for name,x in ext['references'].items():
        c,w=trace_check(x['trace'])
        assert {tag:v for (tag,b),v in c.items()}==x['breakers_confirmed_s']
    assert len(reg['relay_readback'])==15
    for b in list(terms.values())+list(reg['relay_readback'].values()):
        n=b['relay']
        pickup=330 if 'IMPORTANT' in n else 770 if 'GENERAL' in n else 150 if '87' in n else 860 if '67' in n else 1300 if 'TIE' in n else 2200
        assert abs(b['setting_primary_a']-pickup)<1e-3 and close(b['switching_delay_s'],.06) and b['breaker']==b['tripping_reference']
    bound=table(K/'coordination_boundary.csv')
    for x in bound:
        if x['status']=='boundary_solved':
            assert abs(num(x,'downstream_actual_a')-num(x,'downstream_pickup_a'))<.1
            assert close(num(x,'upper_actual_a')*1.1,x['upper_min_for_coord_a'])
    return dict(时序=counters,原生读回=len(d),预算对照=C.Counter(x['decision'] for x in comp),历史追踪=len(tr),
        旧追踪告警例数=sum(x['警告数']>0 for x in summary),原生临界=C.Counter(x['status'] for x in bound),原生定值读回数=len(reg['relay_readback'])+len(terms))

def line_check():
    import cmath
    diff=table(K/'t2_station_diff_points.csv')
    found=0
    for x in diff:
        if x['phasor_missing']=='1':continue
        inside=[];outside=[]
        for ph in 'ABC':
            if not x[ph+'_new_end_a']:continue
            a,b=[cmath.rect(num(x,ph+'_'+p+'_end_a'),math.radians(num(x,ph+'_'+p+'_angle_deg'))) for p in ('new','load')]
            Id=abs(a+b)
            Ir=(abs(a)+abs(b))/2
            low=max(0.,Id-.10*Ir)
            high=(max(1.1*35000*84.7536327e-6,Id) if x['zone']=='external' and x['method'].startswith('iec') else Id)+.10*Ir
            inside.append(low/max(150.,.21*Ir))
            outside.append(max(150.,.19*Ir)/max(high,1e-9))
            assert close(x[ph+'_ideal_diff_a'],Id)
            assert close(x[ph+'_restraint_half_sum_a'],Ir)
        assert math.isclose(max(inside),num(x,'biased_internal_sensitivity'),rel_tol=1e-6,abs_tol=1e-5)
        assert math.isclose(min(outside),num(x,'biased_external_security'),rel_tol=1e-6,abs_tol=1e-5)
        found+=1
    stat=[]
    for name,field,floor in [('weak_feed_K4_external.csv','biased_external_security',1.2),('weak_feed_K4_phasors.csv','biased_internal_sensitivity',1.5)]:
        v=table(Q/name)
        r=[num(diff[int(x['csv_line'])-2],field) for x in v]
        assert min(r)>=floor
        stat.append(dict(来源=name,判据=field,点数=len(v),复核下限=floor,最小值=min(r)))
    save_table('弱馈校核',stat)
    backs=table(K/'t2_station_backup_windows.csv')
    for x in backs:
        assert close(x['max_pickup_near_a'],num(x,'weak_current_a')/1.3)
        assert close(x['self_start_included_min_a'],num(x,'load_max_a')*1.8/.95)
    return dict(相量总点=len(diff),相量完整重算=found,弱馈=stat,方向过流共同窗={x['side']:num(x,'max_pickup_near_a')>=num(x,'self_start_included_min_a') for x in backs if x['mode']=='base_all'})

def followup():
    original=table(Q/'mixed_group_native.csv')
    cand=table(Q/'mitigation_candidate_pf.csv')
    base=obj(Q/'mixed_group_native_detail.json')
    improved=obj(Q/'mitigation_candidate_pf_detail.json')
    isol=obj(Q/'native_trace_and_external_isolation_detail.json')
    cases=table(Q/'native_trace_and_external_isolation.csv')
    for detail in [base,improved,isol]:
        for k,pair in detail.items():
            for stage,x in pair.items():
                if 'code' not in x:continue
                contacts,warning=trace_check(x)
                assert x['prefault_valid'] and x['step_errors']==0 and x['event_settings']['i_shc'][0]=='0'
                real={}
                for (tag,b),v in contacts.items():
                    device=b.replace('CB_STUDY_TR_','SW_TR_MAIN_')
                    real[device]=min(real.get(device,v),v)
                assert real==x['open_readbacks'] and warning==x['step_warnings'],(k,stage,warning,real)
    new={(x['mode'],x['loc'],x['applied_group']):x for x in cand if x['loc'].startswith('LOAD')}
    assert len(new)==48 and len(base)==len(original)==56
    matrix=[]
    for i,x in enumerate(original,2):
        m,loc=key(x,'mode location')
        g=''.join(key(x,'feeder_zone tie_zone incomer_zone'))
        k=m+'/'+loc+'/'+str(tuple(map(int,g)))
        first='SW_TIE_LOAD_10' if m in ('M22','M23') else 'SW_TR_MAIN_I_LV'
        normal,refusal=base[k]['normal'],base[k]['refusal']
        assert set(normal['open_readbacks'])=={'CB_'+loc}
        clean=set(refusal['open_readbacks'])=={first}
        assert clean==yes(x,'refusal_first_backup_selective')
        r=new.get((m,loc,g))
        t=dict(原行=i,方式=m,位置=loc,馈线母联进线区号='G'+g,基线正常仅本馈线=1,基线拒动仅近后备=int(clean),
               基线拒动分位=x['refusal_all_open'],基线警告数=normal['step_warnings']+refusal['step_warnings'],母联对进线裕度_s=x['tie_vs_incomer_margin_s'],
               候选同键复验=int(r is not None),候选正常仅本馈线='',候选拒动仅近后备='',候选警告数='',候选判断='未按原键复验')
        if r:
            y=improved[r['key']]
            ma=y['normal']['open_readbacks']
            rf=y['refusal']['open_readbacks']
            assert set(ma)=={'CB_'+loc} and set(rf)=={first}
            w=y['normal']['step_warnings']+y['refusal']['step_warnings']
            t.update(候选正常仅本馈线=1,候选拒动仅近后备=1,候选警告数=w,候选判断='动作符合，保留告警' if w else '动作符合，无告警')
        matrix.append(t)
    # Under the archived guard, group disagreements hold tie, incomer, and 67 at the longer delay.
    cfg=source(Q/'native_traces.py').read_text(encoding='utf-8-sig')
    assert 'if candidate and len(set(zone)) > 1' in cfg
    def effective(group):
        return (300 if group[0]=='1' else 200, *((400,600,800) if group=='222' else (600,900,1200)))
    equivalence=[]
    for t in matrix:
        if t['候选同键复验']:continue
        m,loc,g=t['方式'],t['位置'],t['馈线母联进线区号'][1:]
        match={'121':'122','211':'212'}[g]
        assert effective(g)==effective(match)
        saved=new[m,loc,match]
        pair=improved[saved['key']]
        assert set(pair['refusal']['open_readbacks'])=={'SW_TIE_LOAD_10'}
        assert close(pair['refusal']['open_readbacks']['SW_TIE_LOAD_10'],.67)
        assert close(pair['normal']['open_readbacks']['CB_'+loc],(effective(g)[0]+70)/1000)
        equivalence.append(dict(原行=t['原行'],方式=m,位置=loc,原区组='G'+g,基线拒动仅近后备=t['基线拒动仅近后备'],有效延时_ms='/'.join(map(str,effective(g))),
            同延时原生键=saved['key'],参考正常分位_ms=effective(g)[0]+70,参考拒动母联分位_ms=670,证据='整定延时等效推演，未按原组重跑'))
    save_table('异步缺组对照',equivalence)
    save_table('切区逐对照',matrix)
    station=[r for r in cand if r['loc'].startswith('II_')]
    for x in station:
        y=improved[x['key']]
        main=y['differential']['open_readbacks']
        back=y['both_87_unavailable']['open_readbacks']
        assert len(main)==2 and all(close(v,.115) for v in main.values())
        assert set(main)<set(back) and close(max(back.values())+num(x,'pcs_budget_if_all_ends_timing_proven_s'),2.)
    iso=[]
    for i,r in enumerate(cases,2):
        k='/'.join(key(r,'mode location case')).replace('line_breaker_blocked','failed_line_end')
        z=isol[k]
        x=next(z[h] for h in ['final_substitute','substitute','with_dtt'] if h in z)
        assert x['commands']['ldf_rc']==0 and all(x['observed_contacts'][n]==0 for n in x['requested_open'])
        assert not x['graph_sources'] and not x['fault_terminal_energized']
        a,b=[x['healthy_10kv'][n] for n in ['LOAD10_I','LOAD10_II']]
        assert b==yes(r,'final_healthy_II')
        iso.append(dict(原行=i,方式=r['mode'],试验=r['case'],位置=r['location'],原生警告=z['native']['step_warnings'],
            外部隔离接点=';'.join(x['requested_open']),故障点电源数=len(x['graph_sources']),第一段带电=int(a),第二段带电=int(b),
            两段均失电=int(not a and not b),终态警告数=len(x['warnings']),条件预算_s=r['budget_s']))
    save_table('失灵隔离终态',iso)
    guard=table(Q/'group_guard_logic.csv')
    assert len(index(guard,'requested installed acknowledgements'))==128
    for x in guard:
        request,installed,ack=key(x,'requested installed acknowledgements')
        ok=installed==request*3 and ack=='111'
        delays=[300 if installed[0]=='1' else 200,400 if ok and request=='2' else 600,600 if ok and request=='2' else 900]
        assert list(map(int,x['resolved_delays_ms'].split(';')))==delays and min(delays[i+1]-delays[i]-60 for i in (0,1))>=140
    tt=table(Q/'transfer_trip_truth_table.csv')
    assert len(index(tt,'fault_class differential_link dtt_link weak_breaker_in_service contact_open_ack'))==64
    for r in tt:
        cmd=r['fault_class']=='internal' and all(yes(r,f) for f in ('differential_link','dtt_link','weak_breaker_in_service'))
        assert cmd==yes(r,'weak_breaker_command') and (cmd and yes(r,'contact_open_ack'))==yes(r,'weak_open_confirmed')
    return dict(基线对数=len(matrix),基线拒动非选择=sum(not x['基线拒动仅近后备'] for x in matrix),
        负裕度对数=sum(float(x['母联对进线裕度_s'] or 0)<0 for x in matrix),
        候选同键=len(new),候选无警告=sum(x['候选警告数']==0 for x in matrix),
        基线失配未复验=sum(not x['基线拒动仅近后备'] and not x['候选同键复验']for x in matrix),
        双端纵差退出扩大切除=len(station),外部路径=len(iso),失去一段=sum(not x['第一段带电'] for x in iso),
        失去二段=sum(not x['第二段带电'] for x in iso),失去两段=sum(x['两段均失电'] for x in iso),
        过渡逻辑=len(guard),远跳逻辑=len(tt))
if __name__=='__main__':
    summary={'站间':line_check(),'时间链':chains(),'补验':followup(),'扫描':modes()}
    dump('t4_protect_review.json',summary)
    source_ledger(used,'t4_protect_原始文件.csv')
    print(summary)
