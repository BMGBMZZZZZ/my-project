"""Bounded native RMS current-injection diagnostic for the single physical ES2.

The high-impedance voltage reference carries negligible current and exists
because PF requires a voltage reference for a current-source RMS model.
The reference branch is measured and accounted for, without energizing a
second plant source or changing protection switch logic.
"""
import math
from run_native_bench import signal


def install(app, dev, step_lag=.001, regularization=1000.):
    conv,port,control,_=dev
    grid=port.GetParent()
    eq=app.GetProjectFolder("equip")
    refbus=grid.CreateObject("ElmTerm","ES2_numerical_reference_port")
    refbus.uknom=port.uknom
    ref=grid.CreateObject("ElmXnet","ES2_numerical_reference")
    ref.bus1=refbus.CreateObject("StaCubic","RMS_reference")
    ref.bustp="SL"
    ref.outserv=1
    branch=grid.CreateObject("ElmLne","ES2_reference_regularization")
    branch.bus1=port.CreateObject("StaCubic","RMS_reference_path")
    branch.bus2=refbus.CreateObject("StaCubic","RMS_reference_path")
    line=eq.CreateObject("TypLne","ES2_reference_high_resistance")
    line.uline=port.uknom
    line.sline=1.
    line.rline=regularization*port.uknom**2/conv.sgn
    line.xline=0.01
    line.rline0=line.rline
    line.xline0=line.xline
    line.cline=line.cline0=0.
    branch.dline=1.
    branch.typ_id=line
    branch.outserv=1
    comp,=grid.GetContents("GFM_frame_ESS2.ElmComp",0)
    frame=comp.typ_id
    voltage,=frame.GetContents("Voltage measurement.BlkSlot",0)
    regulator,=frame.GetContents("Grid-forming control.BlkSlot",0)
    converter,=frame.GetContents("Converter.BlkSlot",0)
    assignments=list(comp.pelm)
    block=control.typ_id
    eqs0=list(block.sAddEquat)
    cut=eqs0.index("er_cmd = ur-xl*io_i")
    eqs=eqs0[:cut]
    block.sInput=[block.sInput[0]+",u2r,u2i"]
    block.sStates=[block.sStates[0]+",j1r,j1i,j2r,j2i"]
    block.sOutput=["id_ref,iq_ref,speed,f_hz,trip,i2d_ref,i2q_ref,cosref,sinref"]
    eqs += [
        "inc(j1r) = (e0*sin(th0)-ui)/xl",
        "inc(j1i) = (ur-e0*cos(th0))/xl",
        "inc(j2r) = 0",
        "inc(j2i) = 0",
        f"j1r. = (io_r-j1r)/{step_lag:g}",
        f"j1i. = (io_i-j1i)/{step_lag:g}",
        f"j2r. = (-u2i/(2*xl)-j2r)/{step_lag:g}",
        f"j2i. = (u2r/(2*xl)-j2i)/{step_lag:g}",
        "isum_r = -0.5*(j1r+j2r)",
        "isum_i = -0.5*(j1i+j2i)",
        "idiff_r = sqrt(3)/2*(j1i-j2i)",
        "idiff_i = sqrt(3)/2*(j2r-j1r)",
        "ia2 = sqr(j1r+j2r)+sqr(j1i+j2i)",
        "ib2 = sqr(isum_r+idiff_r)+sqr(isum_i+idiff_i)",
        "ic2 = sqr(isum_r-idiff_r)+sqr(isum_i-idiff_i)",
        "lim3 = ImaxF+(ImaxSS-ImaxF)*ws-0.002",
        "phase_scale = min(1,lim3/sqrt(max(1e-12,max(ia2,max(ib2,ic2)))))*(1-trip)",
        "id_ref = phase_scale*j1r",
        "iq_ref = phase_scale*j1i",
        "i2d_ref = phase_scale*j2r",
        "i2q_ref = -phase_scale*j2i",
        "cosref = 1",
        "sinref = 0",
    ]
    block.sAddEquat=eqs
    voltage.sOutput=[voltage.sOutput[0]+",u2r,u2i"]
    regulator.sInput=[regulator.sInput[0]+",u2r,u2i"]
    regulator.sOutput=block.sOutput
    converter.sInput=["id_ref,iq_ref,i2d_ref,i2q_ref,cosref,sinref"]
    for link in frame.GetContents("*.BlkSig",0):
        if link.pnodto==converter:
            assert link.Delete() in (0,None)
    signal(frame,"V2_real",voltage,regulator,4,3)
    signal(frame,"V2_imag",voltage,regulator,5,4)
    for index,output,key in [(0,0,"id_ref"),(1,1,"iq_ref"),(2,5,"i2d_ref"),(3,6,"i2q_ref"),(4,7,"cosref"),(5,8,"sinref")]:
        signal(frame,key,regulator,converter,output,index)
    comp.SlotUpdate()
    comp.pelm=assignments
    return ref,branch,float(regularization)


def initialize(app,pf,dev,anchor,log,execute):
    conv,port,control,_=dev
    ref,branch,regularization=anchor
    ref.outserv=branch.outserv=1
    conv.iSimModel=2
    conv.ip_ctrl=1
    conv.av_mode="constv"
    execute(app,pf,"original ComLdf",app.GetFromStudyCase("ComLdf").Execute,log)
    before = {key:port.GetAttribute(key) for key in ("m:u","m:phiu")}
    p,q=conv.GetAttribute("m:P:bus1"),conv.GetAttribute("m:Q:bus1")
    conv.ip_ctrl=0
    conv.av_mode="constq"
    conv.pgini,conv.qgini=p,q
    conv.iSimModel=1
    ref.usetp=before["m:u"]
    ref.phiini=before["m:phiu"]
    ref.outserv=branch.outserv=0
    execute(app,pf,"regularized ComLdf",app.GetFromStudyCase("ComLdf").Execute,log)
    return dict(physical_P_MW=p,physical_Q_Mvar=q,reference_R_pu=regularization,
                reference_P_MW=ref.GetAttribute("m:P:bus1"),reference_Q_Mvar=ref.GetAttribute("m:Q:bus1"),
                original_port=before, fitted_port={key:port.GetAttribute(key) for key in before},
                conv_mode=conv.iSimModel,slack=conv.ip_ctrl,get_model=conv.GetAttributeDescription("iSimModel"))
