"""The zero-sequence element models of perunit against pandapower 3.5.6.

Not a test of the Rust code: this restates the formulas of
``perunit_compile::sequence`` (the ones its unit tests check by hand) in
numpy and compares the zero-sequence impedance they give at every bus with
``rk0_ohm`` and ``xk0_ohm`` of ``pandapower.shortcircuit.calc_sc(fault="1ph")``.
It says where the two readings of the data agree before perunit has a Python
entry for unbalanced faults; the conformance tests of stage S5 replace it.

    python validation/zero_sequence_model.py

Found on 2026-12-18: equal to round-off (1e-14) for Dyn, YNd, Yyn, YNy,
YNyn, ZNd and ZNyn, highest and lowest currents, with and without a neutral
resistor, except

* YNyn with a neutral impedance: pandapower adds 3 ZN to the short-circuit
  impedance and splits the sum by ``si0_hv_partial``; perunit puts it at
  the high-voltage neutral (1 to 13 % at a bus here);
* an earthed zigzag whose two sides have different ratios of rated to
  nominal voltage: pandapower refers the high-voltage shunt with the ratio
  of the low-voltage side (1.3 % here).
"""

import numpy as np, pandapower as pp, pandapower.shortcircuit as sc, warnings, logging
warnings.filterwarnings("ignore"); logging.getLogger("pandapower").setLevel(logging.ERROR)
W=2*np.pi*50
def net(vg, rn=5.0, mag0=100.0, si0=0.3, rx=0.1):
    n=pp.create_empty_network(sn_mva=100.)
    b=[pp.create_bus(n,v) for v in (110.,20.,20.)]
    pp.create_ext_grid(n,b[0],s_sc_max_mva=5000.,rx_max=0.1,s_sc_min_mva=3000.,rx_min=0.15,x0x_max=2.,r0x0_max=0.2,x0x_min=3.,r0x0_min=0.3)
    pp.create_transformer_from_parameters(n,b[0],b[1],sn_mva=25.,vn_hv_kv=110.,vn_lv_kv=20.,vk_percent=12.,vkr_percent=0.5,pfe_kw=0.,i0_percent=0.,shift_degree=0.,
        vector_group=vg,vk0_percent=10.,vkr0_percent=0.4,mag0_percent=mag0,mag0_rx=rx,si0_hv_partial=si0,rn_ohm=rn,xn_ohm=0.)
    pp.create_line_from_parameters(n,b[1],b[2],10.,r_ohm_per_km=0.1,x_ohm_per_km=0.4,c_nf_per_km=300.,max_i_ka=1.,r0_ohm_per_km=0.4,x0_ohm_per_km=1.6,c0_nf_per_km=150.,endtemp_degree=80.)
    return n
def mine(vg, case, rn=5.0, mag0=100.0, si0=0.3, rx=0.1):
    """Z0 at each bus in ohm by perunit's model (formulas of the Rust tests)."""
    mx = case=="max"
    c110 = 1.1 if mx else 1.0
    ssc, rxg, x0x, r0x0 = (5000.,0.1,2.,0.2) if mx else (3000.,0.15,3.,0.3)
    x1 = c110*100/ssc/np.hypot(1,rxg); yf = 1/(r0x0*x0x*x1 + 1j*x0x*x1)
    kt = 0.95*1.1/(1+0.6*np.sqrt(.12**2-.005**2)) if mx else 1.0
    zk = (0.004+1j*np.sqrt(.01-.004**2))*4*kt
    xm = 0.1*4*mag0/100/np.hypot(1,rx); zm = rx*xm+1j*xm
    znh, znl = 3*rn/121., 3*rn/4.
    r0 = 0.4*(1.24 if not mx else 1.0)
    ys = 1/((r0*10+16j)/4); half = 1j*W*150e-9*10*4/2
    Y=np.zeros((3,3),complex); Y[0,0]+=yf
    Y[1,1]+=ys+half; Y[2,2]+=ys+half; Y[1,2]-=ys; Y[2,1]-=ys
    g=vg.lower()
    if g=="dyn": Y[1,1]+=1/(zk+znl)
    elif g=="ynd": Y[0,0]+=1/(zk+znh)
    elif g=="yyn": Y[1,1]+=1/(zk+zm+znl)
    elif g=="yny": Y[0,0]+=1/(zk+zm+znh)
    elif g=="ynyn":
        z1=zk*si0+znh; z2=zk*(1-si0); d=z1*z2+z1*zm+z2*zm
        Y[0,0]+=(z2+zm)/d; Y[1,1]+=(z1+zm)/d; Y[0,1]-=zm/d; Y[1,0]-=zm/d
    elif g in("znd","znyn"):
        Y[0,0]+=1/(zk*si0+znh)
        if g=="znyn": Y[1,1]+=1/(zk*(1-si0)+zm)
    Z=np.linalg.inv(Y); base=np.array([121.,4.,4.])
    return np.diag(Z)*base
for vg in ("Dyn","YNd","Yyn","YNy","YNyn","ZNd","ZNyn"):
    for case in ("max","min"):
        for rn in (0.0, 5.0):
            n=net(vg, rn)
            try:
                sc.calc_sc(n,fault="1ph",case=case)
                pz=n.res_bus_sc.rk0_ohm.values+1j*n.res_bus_sc.xk0_ohm.values
            except Exception as e:
                print(vg,case,rn,"pandapower:",type(e).__name__,str(e)[:60]); continue
            m=mine(vg,case,rn)
            rel=np.abs(pz-m)/np.abs(m)
            print(f"{vg:5s} {case} rn={rn:3.0f}  rel.diff per bus: "+" ".join(f"{r:8.1e}" for r in rel))


def mine2(vg, n, mag0=100., si0=0.3, rx=0.1):
    ah=(115.5/110)**2; al=(20.5/20)**2
    x1 = 1.1*100/5000/np.hypot(1,.1); yf = 1/(.2*2*x1 + 2j*x1)
    kt = 0.95*1.1/(1+0.6*np.sqrt(.12**2-.005**2))
    zk = (0.004+1j*np.sqrt(.01-.004**2))*4*kt
    xm = 0.1*4*mag0/100/np.hypot(1,rx); zm = rx*xm+1j*xm
    ys = 1/((4+16j)/4); half = 1j*W*150e-9*10*4/2
    Y=np.zeros((3,3),complex); Y[0,0]+=yf
    Y[1,1]+=ys+half; Y[2,2]+=ys+half; Y[1,2]-=ys; Y[2,1]-=ys
    g=vg.lower()
    if g=="dyn": Y[1,1]+=1/(zk*al)
    elif g=="ynd": Y[0,0]+=1/(zk*ah)
    elif g=="yyn": Y[1,1]+=1/((zk+zm)*al)
    elif g=="yny": Y[0,0]+=1/((zk+zm)*ah)
    elif g=="ynyn":
        r2=ah/al; z1=zk*si0*al; z2=zk*(1-si0)*al; m=zm*al; d=z1*z2+z1*m+z2*m; r=np.sqrt(r2)
        Y[0,0]+=(z2+m)/d/r2; Y[1,1]+=(z1+m)/d; Y[0,1]-=m/d/r; Y[1,0]-=m/d/r
    elif g in("znd","znyn"):
        Y[0,0]+=1/(zk*si0*ah)
        if g=="znyn": Y[1,1]+=1/((zk*(1-si0)+zm)*al)
    return np.diag(np.linalg.inv(Y))*np.array([121.,4.,4.])
print("rated 115.5/20.5 kV on 110/20 kV buses, no neutral impedance")
for vg in ("Dyn","YNd","Yyn","YNy","YNyn","ZNd","ZNyn"):
    n=net(vg,0.0); n.trafo.vn_hv_kv=115.5; n.trafo.vn_lv_kv=20.5
    sc.calc_sc(n,fault="1ph",case="max")
    pz=n.res_bus_sc.rk0_ohm.values+1j*n.res_bus_sc.xk0_ohm.values
    m=mine2(vg,n); print(f"{vg:5s} "+" ".join(f"{r:8.1e}" for r in np.abs(pz-m)/np.abs(m)))
