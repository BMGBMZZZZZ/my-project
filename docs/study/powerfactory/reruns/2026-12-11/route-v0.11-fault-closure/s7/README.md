# 7 号单源 · 电机失速、暂时卸载与再加速

## 原生诊断

I01_ES2 的 FX1 三相区末故障在 0.500 s 投入、0.760 s 隔离。FX1 打开隔离 X1 及其静态负荷，挂在 F1、F2 的两台电机留在带电侧。B1、1 s 恒转矩基准切除前电机速度降到约 0.723 p.u.，估算转差约 0.29，相比模型最大转矩点的转差 0.135 已进入大转差区。切除后单台 10 MVA PCS 持续输出约 0.825 kA（1.5 In），两台电机于约 2 s 堵转，至 8 s 母线约 0.337 p.u.，健全 LF2 约 421 A，低压与过流重叠约 7.21 s。PCS 未触发低电压跳闸。联切剩余静态负荷仍不能使两台恒转矩电机恢复。LF2 三相由 BC10 切除后，Ⅰ段电机的基准末速为零，单看低压过流门槛会漏掉该次堵转。 [旧基准](../../route-v0.11-followup/s7_reacceleration/README.md) · [本轮堵转复现](fx1_pilot/native.json)

同一 FX1 三相 3 s 惯量档切除时速度约 0.897 p.u.。原控制在 PCS 端压 0.85 p.u. 处硬切 1.5／1.0 In，后续出现持续网方程迭代告警和约 1.8 In 的实际电流伪读数。以 0.80–0.95 p.u. 的三次平滑权重混合低压限流矢量与正常电流矢量后，3 s 档末速约 0.990 p.u.、PCS 实际尾流约 0.698 In，原生求解完成且无不收敛。相同修正下 1 s 恒转矩基准依然堵转。 [限流连续化对照](fx1_refine/native.json)

## 原保护时长下的整改复验

保留原拓扑、10 MVA 单台 PCS、两台各 2,500 kW 等值电机、1 s 惯量和恒转矩初始工况。将可卸载的机械拖动转矩降至原值 15%，分三阶段回到 55%、75% 和 100%。原生初始化读取每台 c:xmt，恒转矩基准约 0.970196 p.u.。以该值标定 mdmlp 事件。早期试案使用参数面板 1.0 当复载值，实测末段机械转矩因此高约 3.07%。正式复算将健全电机复载值恢复到原初始化机械转矩，并回读原生 c:xmt。 [修正前转矩回读](torque_readback/native.json) · [修正后 6 条主记录](calibrated_recheck/native.json) · [DIgSILENT 电机机械负载模型](https://faq.digsilent.de/en/faq-reader-powerfactory/how-is-the-mdm-motor-driven-machine-torque-calculated-when-no-machine-is-explicitly-modelled-for-an-asynchronous-machine.html)

| I01_ES2、原切除时长 | A1、B1 最长复压过流 | 健全电机末速 |
| --- | ---: | ---: |
| FX1 三相，0.26 s | 约 6.83 ms | ≥0.98958 p.u. |
| FX1 两相，0.26 s | 1.00 ms | ≥0.98958 p.u. |
| LF2 三相，0.66 s | 0 ms | 约 1.00001 p.u. |

主记录用故障起始后 45／105 ms 的两回电机卸载事件。六个用例均满足 0.42 Un、LF 370 A、BC10 410 A、保持小于 0.4 s、健全电机末速 ≥0.90 p.u. 及 PCS 不跳闸。FX1 后两台电机均带电再加速。LF2 后只有Ⅰ段仍带电，Ⅱ段电机和 BC10 电流为零。两条 2.5 ms 对照保持通过。 [半步长对照](calibrated_step2p5/native.json)

仅依赖故障隔离触发的方案中，FX1 三相的两台电机若按间隔 60 ms 依次卸载，复压过流重叠约 0.430／0.440 s，超过原 0.4 s 门槛。改在隔离后 20 ms 同步卸载至原扭矩 15%，A1／B1 分别约 0.350／0.295 s，达到原判据。两模式以 5% 卸载目标作为灵敏度试案，最长重叠约 0.210 s。切除后分时卸载方案在 FX1 两相及 LF2 三相已通过。同步卸载的 2.5 ms 对照中，A1／B1 重叠分别为 0.293／0.298 s，仍通过。 [隔离后顺序卸载](after_isolation/native.json) · [隔离后同步卸载](synchronized_unload/native.json) · [同步卸载半步长复验](sync_half_step/native.json)

Iopen_ES2 的Ⅱ段及 LF2 故障点失电。Ⅰ段 FX1 加入最终调制电压 1.15 p.u. 上限后，两模式的两相、三相故障均完成原生积分并满足恢复判据。2.5 ms 的两相工况在故障投入首步报迭代告警。以 1.25 ms 步长和迭代上限至少 40 复核，A1／B1 均保持原判据通过，消除了投入首步的迭代告警，Ⅰ段健全电机末速均约 0.98973 p.u.。两相网络使用原生三相相量，PCS 控制采用正序等值。 [分位对照](calibrated_split/native.json) · [分位调制上限复跑](calibrated_split_cap/native.json) · [分位两相加密复验](split_asym_confirm/native.json)

机械卸载是故障配合措施，要求现场拖动设备能在验证时序内降载并允许逐级复载。BC10 联合门槛用电流幅值筛查。负序电流控制、装置方向极化和实际电机负载数据仍需设备侧确认。部分 ComLdf／ComInc 日志带有 stock 参考机 0.08 MW 有功模板告警，额定电流、有效电机转矩和 ComSim 迭代结果以原生波形和对应的返回码独立核对。 [逐例判据](s7_native_screen.csv) · [原生对照波形](s7_native_waveforms.png) · [复算入口](run_s7.py)
