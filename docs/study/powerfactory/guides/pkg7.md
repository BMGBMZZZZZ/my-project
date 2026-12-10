# 包 7 电动机静态起动

PowerFactory 2024（24.0.2）在包 1 工作库的独立副本中完成 16 项物理计算。8 个起动前状态包含两台 10 kV 电动机。在 M19、M20、M22、M23 各计算两项，在 M21 计算八项。M21 的主动离网方式也可用于外网可用的 S001。按外网可用性展开得到 28 项，引擎与 PF 全部匹配。[验收记录](../verification/pkg7/acceptance.json) · [28 项逐行对照](../../results/pf_compare/T4/pkg7_motor.csv)

## 准备和运行

使用与安装匹配的 64 位 Python。本次采用 CPython 3.10.11。配置中 `licence.scripting_and_automation`、`licence.motor_starting` 两项应均为 `true`。从包 1 通过验收的工作库另建副本，填写本机接口配置中的 `paths.workspace`、`paths.handover`、`paths.exports`，确认工程 `TR4_T4`、算例 `TR4_T4_base` 处于基础状态。Engine 需要配置匹配版本的 PF Python 模块与安装目录 DLL。下列命令从仓库根目录运行。

```powershell
& $pfPython -B .\docs\study\powerfactory\scripts\pkg7_motor_start.py --interface $localInterface
& .\.venv\Scripts\python.exe -B -m perunit_study pf-compare --exports $exports --out $compareOutput
```

输入取自 `motor_start_states.csv`、`modes.csv`、`build/*.csv` 和包 2 受控网络使用的拓扑及无事故动作表。每项计算使目标电机断开，按独立断面给定调用包 2 的受控潮流。将两台主变分接位置、各组电容级数以及机组的 P/Q 或参考电压固定后，重新计算起动前潮流，并核对冻结状态。接入时使用表内电机起动后的有功和额定功率因数。[受控潮流入口](../scripts/controlled_state.py) · [起动计算入口](../scripts/pkg7_motor_start.py)

两台电机分别使用经核验的 `TypAsmo`，额定电压 10 kV、容量约 3.3503 MVA、堵转电流 6 p.u.、起动功率因数 0.2。完全法的起动 R/X 临时设为 0.204124，完成后恢复类型短路 R/X=0.1。每项计算结束均还原临时属性并退出场景。PowerFactory 静态电动机起动会使用活动算例的潮流和短路计算命令。[参数回读](../verification/step2/parameter_readback.csv) · [本次冻结和恢复证据](../verification/pkg7/acceptance.json)

## 取数与判定

`ComMot.iopt_styp=1` 选择静态仿真，`iopt_view=1` 显示接通瞬间的完全法结果。`pMotor` 指向目标 `ElmAsm`，`GetMotorTerminal` 与电机间隔母线一致。每项均检查受控及冻结潮流的返回码和有效性，再检查 `ComMot.Execute()`、`IsShcValid()`、本次原生静态标识与错误记录。结果由原生命令分别提供起动前、接通瞬间和起动后阶段。静态仿真读数反映接通瞬间，起动时间与加速过程需动态证据。[逐项测量](../verification/pkg7/case_measurements.json)

| 导出列 | 测量定义 |
| --- | --- |
| `state_id, mode_id, motor_id, bus_id` | 起动前状态、运行方式、电动机及其 10 kV 母线 |
| `vm_before_pu` | `ElmAsm.c:uprestart`，原生起动前端子电压，并以独立冻结潮流的端子电压核对 |
| `vm_during_pu` | `ElmTerm.m:u1`，有效接通瞬间目标母线的正序电压幅值（p.u.） |
| `i_start_ka` | `ElmAsm.c:Istart`，原生起动电流（kA）。小写 `c:istart` 为额定电流基准的 p.u. |

两段 10 kV 母线均达到 0.85 p.u. 的工况为 9/16，7 项低电压均在 M21。六个全变流器供电工况的原生电机报告 `c:ustart` 为 0，`c:started` 为 0。实际母线正序电压约 0.46392 p.u.，与堵转电流及额定阻抗关系一致。最大起动瞬间差为 −0.476996 p.u.。在同一 PF 控制点采用恒阻抗锁转负荷、理想参考母线重算，起动电压为 0.891836 p.u.。该对比单列于诊断证据。模型差异和六条 BESS_A 无功越上限告警均随实测保留。[原始导出](../../results/pf_exports/T4/pkg7_motor.csv) · [同控制点的独立复核](../verification/pkg7/matched_impedance_diagnostic.json)

最终基库中 GEN_A、GEN_B 的 `TypSym.xdsss` 均由独立进程回读为 0.18000000715 p.u.。使用此库的副本重算全部 16 个工况，三列实测的修正前后最大变化均为 0，16 行导出和 28 行对照分别逐字节一致。按未舍入数据，最低值出现在 M21、S001-MS-MOTOR_II，为 0.463919642384269 p.u.。按六位小数，M21 的 S001、S036、S039 每个断面的两台电动机均显示 0.463920 p.u.。[最终工作库与文件校验](../verification/pkg7/acceptance.json)
