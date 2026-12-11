# TR4-PF 路线 v0.11 · D3 B1 故障后同步复核

归档日期 2026-12-11。使用 PowerFactory 2024（24.0.2.0）原生正序 RMS，在 35 kV、100.8 MVA 并网测试台上复用 D3 的 B1 控制结构和电网。原有两组惯量的重跑与 2026-12-10 归档中共有的六个采样字段逐点一致。 [上一轮 D3 归档](../../2026-12-10/route-v0.11/d3_regfm/README.md) · [原生记录](native_audit.json)

## 1.5 s 零电压故障

在 \(t=0.5\ \mathrm{s}\) 对 PCS 端施加三相短路，\(t=2.0\ \mathrm{s}\) 切除并继续运行至 \(t=10.0\ \mathrm{s}\)。四组的故障段电压均低于 \(3\times 10^{-9}\) p.u.，故障限流平台均为 2.49415 kA（1.5 p.u.），全程未触发 PCS 跳闸。原生潮流、RMS 初始化和 RMS 仿真命令返回码均为 0。 [故障波形](fault_comparison.png) · [复核指标](b1_metrics.json)

| B1 参数 | RMS 步长 | 切除后恢复同步 | 仿真末段 \(t=8\)–\(10\ \mathrm{s}\) 有功范围 |
| --- | ---: | ---: | ---: |
| \(H=2.0\ \mathrm{s}\)，有功滤波 20 ms | 1.0 ms | 至仿真结束仍持续振荡 | −100.515～100.968 MW |
| \(H=0.5\ \mathrm{s}\)，有功滤波 20 ms | 1.0 ms | 3.121 s | 10.065～10.092 MW |
| \(H=2.0\ \mathrm{s}\)，有功滤波 10 ms | 1.0 ms | **3.884 s** | 9.968～10.169 MW |
| \(H=2.0\ \mathrm{s}\)，有功滤波 10 ms | 0.5 ms | 3.884 s | 9.969～10.169 MW |

沿用 D3 的频率与有功判据，并增加功角确认。频率偏差 ≤0.5 Hz，有功距故障前的 10.08 MW ≤2.016 MW，B1 内部电压相对同步参考的连续相角距故障前 ≤2°。恢复时刻取三项首次同时达标、保持至仿真结束且剩余时段至少 0.5 s 的时刻。修正工况在 \(t=5.884\ \mathrm{s}\) 达标，两档步长的恢复时差为 0.583 ms。1 ms 工况至 10 s 时的频率为 49.999975 Hz，有功为 10.07483 MW，末段功角距故障前的最大偏差为 0.0087°。 [修正采样](fault_h2_10ms.csv) · [半步长采样](fault_h2_10ms_dt05.csv)

## 持续振荡的原因

故障期间端口有功近零，正有功指令造成 B1 相角前移。原参数在切除前最后一个样本中，\(H=2.0\ \mathrm{s}\) 的相角前移 89.26°，\(H=0.5\ \mathrm{s}\) 前移 97.86°。两组在切除后均先触及 1.0 p.u. 正常电压限流。\(H=0.5\ \mathrm{s}\) 的摆动随后衰减，\(H=2.0\ \mathrm{s}\) 在 8–10 s 仍有 43.6% 的采样点贴近电流上限（\(I\geq0.999\) p.u.），频率仍在 49.505～50.507 Hz 来回摆动。 [两组故障波形](fault_comparison.png) · [原参数 \(H=2.0\ \mathrm{s}\) 采样](fault_h2_20ms.csv) · [原参数 \(H=0.5\ \mathrm{s}\) 采样](fault_h05_20ms.csv)

把外网保持并联，在 \(t=0.5\ \mathrm{s}\) 合上 1.008 MW 有功负荷，三个原生 RMS 小扰动工况的最大电流均低于 0.105 p.u.。频率正峰值拟合显示，20 ms 有功反馈滤波在 \(H=2.0\ \mathrm{s}\) 下使功角–有功闭环出现增长模态。相同滤波在 \(H=0.5\ \mathrm{s}\) 下有足够阻尼。故障切除给增长模态施加了大扰动，随后的限流削平了有功峰值，形成原生波形中的反复触限。 [小扰动波形](small_disturbance.png) · [拟合指标](b1_metrics.json)

| \(H\) | 有功滤波 | 原生频率模态 | 原生包络指数率 | 采用原生功角斜率的线性化指数率 |
| ---: | ---: | ---: | ---: | ---: |
| 2.0 s | 20 ms | 2.994 Hz | +0.2491 s⁻¹ | +0.2491 s⁻¹ |
| 0.5 s | 20 ms | 4.115 Hz | −1.6803 s⁻¹ | −1.6808 s⁻¹ |
| 2.0 s | 10 ms | 3.106 Hz | −1.3784 s⁻¹ | −1.3786 s⁻¹ |

近似忽略无功支路时，令 \(D_0=1/m_p\)、\(K=\partial P/\partial\theta\) 和 \(T\) 为有功量测滤波时间常数，闭环特征式为

\[
s(1+Ts)\left(2Hs+D_0+D_2\frac{s}{s+\omega_D}\right)+\omega_0K=0.
\]

原参数 \(T=20\ \mathrm{ms}=1/\omega_D\) 时，按 Routh 判据求得临界 \(K=(2H\omega_D+D_0+D_2)D_0/(2H\omega_0)\)。\(H=2.0\ \mathrm{s}\) 与 \(H=0.5\ \mathrm{s}\) 的临界值分别约为 6.47 和 13.93 p.u./rad。原生小扰动拟合的 \(K=7.352\) p.u./rad 介于两者之间。保留无功支路的五状态线性化同时给出理想外网等值（\(K=8.001\) p.u./rad）与实测 \(K\) 两组极点。前者预测相同的增长和衰减方向，表中列出后者与原生波形的数值对照。 [分析脚本](analyze_b1.py) · [原生阶跃 \(H=2.0\ \mathrm{s}\)、20 ms](step_h2_20ms.csv) · [原生阶跃 \(H=0.5\ \mathrm{s}\)、20 ms](step_h05_20ms.csv) · [原生阶跃 \(H=2.0\ \mathrm{s}\)、10 ms](step_h2_10ms.csv)

## 修正与可重复验证

修正算例保留 \(H=2.0\ \mathrm{s}\)，将 B1 实例内部量测反馈 \(\dot p_f=(p_\mathrm{meas}-p_f)/T\) 的时间常数由 20 ms 调为 10 ms。共享 DSL 中此参数名为 `Tp`，对应公开 REGFM_B1 文档表 1 的有功量测滤波 \(T_{pf}\)。该文档图 2 另用 \(T_p\) 表示下垂指令通道的滤波。10 ms 的验证范围为本归档的 D3 并网测试台及故障。 [旧版共享 DSL](../../2026-12-10/route-v0.11/d3_regfm/regfm_common.dsl) · [UNIFI REGFM_B1 规范图 2 和表 1](https://www.wecc.org/sites/default/files/documents/products/2024/Virtual%20Synchronous%20Machine%20Grid-Forming%20Inverter%20Model%20Specification-REGFM_B1.pdf)

已将修正算例导出为可导入的 PowerFactory 工程。独立空库重导入后重新执行原生 RMS，10,003 行时标与八个量测、控制通道逐点一致。PFD 中保留故障事件、RMS 命令及记录通道。 [修正工程 PFD](TR4_B1_H2_Tp10ms.pfd) · [重导入并复跑记录](pfd_readback.json)

在归档目录下运行以下 PowerShell 命令可将复跑输出写至工作目录。使用本机 PowerFactory 2024 的 Python 3.10 接口，分析需要 NumPy、SciPy 和 Matplotlib。

~~~powershell
$pfRoot = 'D:\Program Files\DIgSILENT\PowerFactory 2024'
$runtime = 'D:\工作\2025年\技术项目\PF\outputs\tr4_week1\runtime\b1_sync'
$rerun = Join-Path $runtime 'deliverables'
python -B .\run_b1_rms.py $pfRoot $runtime --output $rerun
python -B .\analyze_b1.py --output $rerun
python -B .\verify_pfd.py $pfRoot $runtime --archive $rerun
python -B .\verify_archive.py
~~~

[原生复跑脚本](run_b1_rms.py) · [PFD 重导入脚本](verify_pfd.py) · [归档校验脚本](verify_archive.py) · [SHA-256 清单](manifest.json)
