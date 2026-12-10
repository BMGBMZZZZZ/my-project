# PowerFactory 导出与引擎结果并排对照（第六部分）

> 本轮 PF 侧来自 PowerFactory 24.0.2 的实际计算。原比较器在此处固定输出初版模板的历史运行提示，实测状态见[逐包验收](../../../powerfactory/verification/study_status.json)。表内原始数值、算术差与主键统计均保留仓库虚拟环境的原样输出。

- 交接包：`docs\study\results\pf_handover\T4`
- 引擎结果：`docs\study\results`
- 对照输入的逐字节副本见[本次 PowerFactory 原生导出](../../pf_exports/T4/)。

| 表 | 行数 | 仅引擎 | 仅 PF | 两侧都有 | PF 导出重复键 | 状态 |
| --- | --- | --- | --- | --- | --- | --- |
| `pkg0_bus.csv` | 264 | 0 | 0 | 264 | 0 | side_by_side |
| `pkg0_branch.csv` | 220 | 0 | 0 | 220 | 0 | side_by_side |
| `pkg0_source.csv` | 132 | 0 | 0 | 132 | 0 | side_by_side |
| `pkg0_summary.csv` | 11 | 0 | 0 | 11 | 0 | side_by_side |
| `pkg2_cells.csv` | 6216 | 0 | 4368 | 1848 | 0 | side_by_side |
| `pkg4_sc_max.csv` | 572 | 11 | 0 | 561 | 0 | side_by_side |
| `pkg4_sc_min.csv` | 572 | 11 | 0 | 561 | 0 | side_by_side |
| `pkg7_motor.csv` | 28 | 0 | 0 | 28 | 0 | side_by_side |

状态：`no_export` = 没有这份 PowerFactory 导出；`export_without_matching_rows` = 有导出但没有一行与引擎的键对上；`side_by_side` = 已并排。`diff_*` = PF 值 − 引擎值，仅为算术差，不是判定。

pkg1、pkg3、pkg5、pkg6 没有引擎侧对应结果，不做并排。pkg4 只并排三相短路、IEC 60909-2016 的包络；其余故障类型与完全法只在 PF 导出中。
