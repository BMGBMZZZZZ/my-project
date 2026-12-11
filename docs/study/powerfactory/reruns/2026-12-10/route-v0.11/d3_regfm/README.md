# D3a、D3b · A1 与 B1 构网控制

共享 DSL 通过 PF 2024 的 BlkDef 方程校验。A1 用 P-f 下垂，B1 在同一组 Q-V、限流及低压计时方程上启用摇摆方程和暂态阻尼。两种模式均保留端电压、PCS 限流和跳闸信号。 [共享 DSL](regfm_common.dsl) · [方程校验](dsl_native_check.json) · [原生复合模型试接记录](native_bench.json)

## 原生单机 RMS 结果

A1 和 B1 都通过 10 s 无扰动运行，母线电压极差低于 5×10⁻¹¹ p.u.。1.5 s 零电压故障的 1.5 In 电流平台均为 2.49415 kA，两者均无 PCS 跳闸。A1 切除后约 0.326 s 恢复到频率与有功判据内，B1 在 H=2 s 的基准下，到仿真 10 s 结束仍有持续功率与频率振荡。 [原生指标](native_metrics.json) · [原生曲线](native_curves.png) · [原生采样](native_bench_traces.csv)
1.1 In 的两组原生电流平台均为 1.82905 kA。原生 B1 的 1.5 In 敏感性中，H=0.5 s 在切除后约 3.12 s 恢复，H=5 s 在 10 s 仿真结束时仍未恢复。 [限流与惯量原生试算](native_bench_sensitivity.json) · [敏感性采样](native_bench_traces_sensitivity.csv)
原生感性负荷投切试验的检查段为 2.499 s。在此期间 A1、B1 最低端电压分别为 0.48915、0.48879 p.u.，电流持续在约 2.494 kA，跳闸信号为零。 [负荷投切试验](native_bench_load_limit.json) · [负荷投切采样](native_bench_traces_load_limit.csv)
B1 原生孤岛负荷阶跃在摆方程诊断输入处使用未滤波有功，以核对 H 的实现。实测有功阶跃 0.019995 p.u.，初始频率变化率 −0.24616 Hz/s，对照理论 −0.24993 Hz/s，偏差 1.51%。稳态 49.96001 Hz，与 4% 下垂计算相符。 [阶跃返回码](native_bench_load_step.json) · [阶跃原生采样](native_bench_traces_load_step.csv)
## 降阶参照结果

16 个参照用例中 13 个满足本轮数值判据。A1 在 1.5 s 零电压故障后，频率于切除后约 0.23 s 进入并保持在 ±0.5 Hz 内，频率与有功共同恢复约用 0.345 s。B1 的 H=2 s 基准在 10 s 仿真内仍有振荡，两档限流均未通过恢复判据。H=0.5 s 的 1.5 In 用例在切除后约 0.975 s 稳定回到 ±0.5 Hz，频率与有功共同恢复约用 4.895 s。H=5 s 仍未通过。 [验收表](reference_checks.json) · [曲线](reference_curves.png) · [采样数据](reference_traces.csv)

- 35 kV、100.8 MVA 聚合换算的 1.5 In 与 1.1 In 平台为 2.49415 和 1.82905 kA，与 K4 对照量一致。该对照检验限幅及基准换算。
- B1 在 H=2 s、摆方程有功输入增加 0.02 p.u. 的阶跃参照，初始频率变化率 −0.25 Hz/s，符合 ΔP ÷ 2H 换算。H=0.5 s 与 5 s 的对照分别为 −1.00 和 −0.10 Hz/s。
- 两种模式在端电压保持 0.55 p.u. 的限流工况内连续限流约 2.6 s，PCS 未跳闸。深度低压持续算例检验了 2 s 计时。 [参照脚本](run_reference.py)

## 工程模型边界

参照模型为正序、降阶、给定电网端电压及离网恒功率负荷的单机模型。统一了电压源、无功下垂和电流限幅，采用 TR4 的 50 Hz、4% 下垂及低压计时扩展。公开规格中的测量、稳态限流和电压控制细节适合在完整 PowerFactory 复合模型中逐项核对。原生单机复合模型已跑通。B1 基准惯量的故障切除后同步仍未通过。单独检查框架连接时报告未绑定端口，带实例量测与初值的 ComInc 和 ComSim 运行返回 0，档案保留对应原生记录。 [原生试接脚本](run_native_bench.py) · [A1 PNNL-35110](https://www.osti.gov/servlets/purl/2229442) · [B1 UNIFI-2024-6-1](https://www.osti.gov/biblio/2376832)
