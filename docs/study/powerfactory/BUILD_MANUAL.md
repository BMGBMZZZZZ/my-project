# TR4 T4 · PowerFactory 2024 手工建网说明（第三部分）

> **未在 PowerFactory 中运行过。** 本说明只依据交接包的建网数据表和 DIgSILENT 官方公开资料写成；元件类名、参数名标“待我核对”的，以你在 PowerFactory 2024 里看到的为准。
> 建网方式已在第一次交付中选定**手工建网**（`PROBE_AND_FUNCTION_MAP.md` 第 4 节）。交接包 `docs/study/results/pf_handover/T4/build/*.csv` 是网络数据的唯一依据。

## 1 约定

| 项目 | 约定 |
| --- | --- |
| 对象名 | PowerFactory 对象名（`loc_name`）**一律等于元件编号**，即各表的第一列（`pf_name` 列与之相同）。脚本按对象名找元件，找不到就停下并列出清单 |
| 单位 | 写在列名后缀：`_kv`、`_mva`、`_mw`、`_mvar`、`_ohm`、`_ohm_per_km`、`_nf_per_km`、`_us_per_km`、`_ka`、`_percent`、`_pu`、`_s`、`_c` |
| 标幺值 | 设备参数的 p.u. 以该设备自身额定容量、额定电压为基准（例：柴发 x″d 0.18 p.u. 以 33.75 MVA、10.5 kV 为基准）；系统基准见 `manifest.json` 的 `bases` |
| 功率方向 | 发电为正、负荷为负（`manifest.json` 的 `sign_convention`）；在 PowerFactory 里负荷按其自身的正方向输入正值 |
| 假设值 | 每张表最后一列 `assumed`：`-` 表示没有假设；否则写明哪个参数是假设、依据在哪里。建网时照填，不要自行修正 |
| `NA` | 源数据没有、建网不需要的项（例：母联开关没有所属元件） |
| 直流侧 | 不建模。储能、光伏按交流侧静止发电机建（框架第 2 节） |

## 2 建网顺序

| 步 | 表 | 元件类（`pf_interface.json` `classes`，待我核对） | 数量 | 要点 |
| --- | --- | --- | --- | --- |
| 1 | `build/bus.csv` | 母线 ElmTerm | 24 | 额定电压 `vn_kv`；`role = station_main` 的是场站主母线（电压判据只判这些） |
| 2 | `build/line.csv` | 线路 ElmLne（建议直接在元件上输入参数，或每条一个线路类型） | 10 | 正序 r、x、c 与零序 r0、x0、c0 均按每 km；`c_nf_per_km` 由电纳按 50 Hz 换算（见 `assumed`）；额定电流 `rated_current_ka` |
| 3 | `build/transformer.csv` | 两绕组变压器 ElmTr2 + 类型 | 10 | `uk_percent`、`ukr_percent`（由 uk 与 X/R 推算）；接线组别 `vector_group`；零序 `uk0_percent` 为高阻占位值（`zero_sequence_placeholder = 1`）；主变 OLTC：`tap_side`、`tap_min..tap_max`、`tap_step_percent`、受控母线、目标、死区、并列调档方式、闭锁条件 |
| 4 | `build/external_grid.csv` | 外部电网 ElmXnet | 2 | S″k max/min、X/R max/min、c max/min；并网点开关 `pcc_switch` |
| 5 | `build/synchronous_machine.csv` | 同步机 ElmSym | 2 | x″d、r″、x′d、x0、x2（p.u.，自身基准）；中性点接地方式；离网角色与下垂 |
| 6 | `build/static_generator.csv` | 静止发电机 ElmGenstat | 8 | 额定容量、P/Q 限值；**短路模型：限流倍数 `k_sc_pu`（储能 1.5、光伏 1.2）、贡献系数**；离网角色（构网/跟网）、无功分担、并网无功控制 |
| 7 | `build/load.csv`、`build/motor.csv` | 负荷 ElmLod、异步机 ElmAsm | 4 + 2 | 负荷额定 P、Q、模型；电动机额定机械功率、效率、功率因数、堵转电流倍数 `lrc_pu`（6）、起动功率因数 `start_cos_phi`（0.2） |
| 8 | `build/shunt.csv` | 并联电容器 ElmShnt | 4 | 额定 Mvar、组数 `steps`、并网/离网控制目标 |
| 9 | `build/earthing_transformer.csv` | 接地变 ElmZig（或带中性点电阻的接地变压器，待我核对） | 2 | x0、中性点电阻、零序总阻抗；投退联锁（并网退、离网投） |
| 10 | `build/switch.csv` | 母线间断路器 ElmCoup（`kind = bus_bus`）；元件端开关 StaSwitch（`kind = element`） | 31 | 母联 3、并网点 2 为母线间开关；馈线 18、发电机 2、接地变 2、主变两侧 4 为元件端开关；`default_closed` 只是初始位，运行方式由包 1 设定 |

## 3 建完后的核对

1. **`build_checklist.csv`**：逐行核对元件数量、各电压等级母线数（35 kV 14 条、10 kV 2 条、0.8 kV 4 条、0.69 kV 4 条）、负荷与电源总量、每台变压器的变比与接线组别。
2. 用包 1 建运行方式，看 `pkg1_scenarios.csv` 里 `expected_closed` 与 `actual_closed` 是否逐个开关相同。
3. 用包 0 做固定注入潮流，拿 `pf-compare` 的 `pkg0_bus`、`pkg0_branch` 并排表定位录入错误：某条支路的潮流差而两端电压都对，多半是该支路参数；某一区域电压整体偏，多半是变压器变比或档位。

## 4 已知的建模难点（点到为止）

- **Z 型接地变**：PowerFactory 有接地变元件，也可用带中性点电阻的接地变压器或 NEC/NER；三种做法零序阻抗的输入口径不同，按 `seq0_total_r_ohm`、`seq0_total_x_ohm` 核对单相接地电流的量级。
- **主变零序**：源数据零序为占位值，35 kV 侧不接地，主变零序只影响 10 kV 侧，建网时照填即可。
- **静止发电机短路模型**：IEC 60909:2016 的变流器电流源与完全法的“动态电压支撑”是两套参数，包 4 两种方法都用；参数名 `attributes.static_generator_sc.*` 待我核对。
- **10 kV 电缆零序电容**：源数据没有（TODO N6），单相接地电容电流会偏小。
- **两台主变并列调档**：主从（master/slave）设置决定并列时是否同步调档，对 10 kV 母联合位方式（M20、M22、M23）的环流有影响。
