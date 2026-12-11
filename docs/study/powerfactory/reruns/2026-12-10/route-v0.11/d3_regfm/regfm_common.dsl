! TR4 positive-sequence GFM controller for an ElmGenstat voltage-source interface
! Input names: ur,ui,p_meas,q_meas
! Output names: u1r_in,u1i_in,speed,f_hz,trip
! States: th,wp,wf,pp,qq,pll_ang,pll_int,low_timer,trip_mem
! Parameters: vsm,p0,q0,e0,th0,xl,mp,mq,H,D1,D2,wd,fn,Tp,Tq,ImaxSS,ImaxF,Utrip,Ttrip
!
! P/Q and voltage are in converter/terminal p.u. Initial references and internal
! voltage are derived from the converged load flow at the source terminal.

inc(th) = th0
inc(wp) = 0
inc(wf) = 0
inc(pp) = p0
inc(qq) = q0
inc(pll_ang) = atan2(ui,ur)
inc(pll_int) = 0
inc(low_timer) = 0
inc(trip_mem) = 0
inc(speed) = 1
inc(f_hz) = fn
inc(trip) = 0

u = sqrt(sqr(ur) + sqr(ui))
pp. = (p_meas-pp)/Tp
qq. = (q_meas-qq)/Tq

! A1 frequency droop; B1 uses the swing equation with transient damping.
wA1 = mp*(p0-pp)
pll_err = (-ur*sin(pll_ang)+ui*cos(pll_ang))/max(u,0.05)
pll_int. = select(u>=0.05,2.65*pll_err,0)
wPLL = lim(0.265*pll_err+pll_int,-0.2,0.2)
pll_ang. = select(u>=0.05,2*pi()*fn*wPLL,0)
wfb = lim(wp,-0.05,0.05)
wf. = wd*(wfb-wf)
wraw = (p0-pp-wfb/mp-D1*(wfb-wPLL)-D2*(wfb-wf))/(2*H)
wp. = select(wp>=0.05,min(0,wraw),select(wp<=-0.05,max(0,wraw),wraw))
dw = select(vsm>0.5,wfb,wA1)
th. = 2*pi()*fn*dw
speed = 1+dw
f_hz = fn*speed

! Shared Q-V droop and current saturation. Id priority enforces the current
! circle in normal voltage conditions. The fault limit scales both components.
e = e0 + mq*(q0-qq)
ir = (e*sin(th)-ui)/xl
ii = (ur-e*cos(th))/xl
c = select(u>1e-6,ur/max(u,1e-6),1)
s = select(u>1e-6,ui/max(u,1e-6),0)
id_req = c*ir+s*ii
iq_req = -s*ir+c*ii
id_ss = lim(id_req,-ImaxSS,ImaxSS)
iq_cap = sqrt(max(0,sqr(ImaxSS)-sqr(id_ss)))
iq_ss = lim(iq_req,-iq_cap,iq_cap)
scale = min(1,ImaxF/max(1e-6,sqrt(sqr(ir)+sqr(ii))))
io_r = select(u<0.85,scale*ir,c*id_ss-s*iq_ss)
io_i = select(u<0.85,scale*ii,s*id_ss+c*iq_ss)

! The project low-voltage timer is independent of the limiter state.
low_timer. = select(u<Utrip,1,-200*low_timer)
trip_mem. = select(low_timer>=Ttrip,200*(1-trip_mem),0)
trip = select(trip_mem>0.5,1,0)
u1r_in = ur-xl*io_i*(1-trip)
u1i_in = ui+xl*io_r*(1-trip)
