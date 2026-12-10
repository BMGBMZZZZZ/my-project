# 包 3 · 全年准动态

PowerFactory 2024（24.0.2）已实际完成 Y0001 的 8,760 个逐小时断面。时间从 2026 年 1 月 1 日 00:00 至 12 月 31 日 23:00，采用上海时区，全年为 T4-M19。包 3 需要 Scripting and Automation 与 Quasi-Dynamic Simulation 许可。[正式验收](../verification/pkg3/acceptance.json)

## 运行

从包 1 已验收的工作库复制一份独立副本。在本机接口配置中设置 `connect.mode=engine`、`paths.workspace`、`paths.handover`、`paths.exports` 及工程和算例名称。使用与 PF 安装接口匹配、已加载其 DLL 和 Python 模块路径的 64 位 Python 3.10，在仓库根目录执行。

```powershell
python -B docs/study/powerfactory/scripts/pkg3_qds.py --interface <本机接口配置路径>
```

脚本激活包 1 场景，复用包 2 的 `ControlledState`、PCC 功率因数控制和主变控制。`ComStatsim` 使用独立 `ElmRes`，按序逐时求解，结束时间为开区间。读取 `hourly/element_p_y0001.csv` 后导出一份 PF 专用输入文件。一般负荷按额定 Q/P 比、电动机按固定功率因数生成相应 Q 曲线；发电侧有功保留交接正负号。22 列曲线以 `ChaTime` 文件源和元件参数上的 `ChaRef` 接入。采用完整的 `YYYY-MM-DD hh:mm:ss` 日期格式。单一年份模式、时轴、8760 点数据和实际注入均需通过校验。逐时输入涉及多个运行方式时脚本停止。[原生接口配置](../scripts/pkg34_native_interface.json)

## 导出与核对

| 输出 | 实测覆盖 |
| --- | ---: |
| `pkg3_hourly_bus.csv` | 24 条母线 × 8,760 小时，210,240 行 |
| `pkg3_hourly_branch.csv` | 20 条支路 × 8,760 小时，175,200 行 |
| `pkg3_hourly_controls.csv` | 10 台变压器及 4 组电容器 × 8,760 小时，122,640 行 |
| `pkg3_summary.csv` | 40 个电压、负载率、调档或投切统计项 |

本包检查 ElmRes 类型、列对象、单位、全时间轴和有限数值，并将第 0、210、227、8,759 小时与独立潮流对照。各时点的自动控制状态吻合。各组投切或调档次数按相邻整点的状态变化计数，小时内动作次数未观测。`BUS_GRID_35_NEW` 在本方式失电，逐时电压记 `NA`。带符号的 PCC 有功、无功和功率因数另行存档。[逐时 PCC 记录](../verification/pkg3/pcc_hourly.csv)

六条场站主母线和二十条支路的相应越限时数均为 0。主变各改变档位 462 次，电容器各改变状态 130 次。按原 PCC 单向补偿判据，吸收无功超限 66 小时，这些小时四组电容器均退出。另有 56 小时无功反送，这些小时四组电容器均投入。模型采用 PF 原生补偿策略，现场装置的数据和动作记录可进一步核实其投切行为。仓库未提供全年逐时电压和支路潮流的并行引擎参考结果。[独立统计与极值](../verification/pkg3/hourly_summary_audit.json)
