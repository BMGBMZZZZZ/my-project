# TR4-PF 路线 v0.11 结项归档

2026-12-11 研究结项。T4-M19／H7674 最大进口解列保持原断面与 0.5 s PCC 开断事件。B1 的 2.5% 功频下垂将原生 RMS 最大频偏降至 0.237658 Hz，比同一步长 A1 的 0.366695 Hz 低 **35.19%**。T4 四机、7 号单源及 B1 单机共 **14 条故障回归**满足原研究判据。 [最终验收](route-v0.11-b1-frequency/README.md) · [逐例回归](route-v0.11-b1-frequency/regression_summary.csv)

| 阶段 | 归档入口 |
| --- | --- |
| 前置计算 | [v0.2 固定基线](../2026-12-10/route-v0.2/README.md) |
| 首周 | [D0–D7](../2026-12-10/route-v0.11/README.md) · [首周补验](route-v0.11-week1-check/README.md) |
| B1 单机 | [H=2 s 振荡修正及 1.5 s 零电压恢复](route-v0.11-b1-sync/README.md) |
| 次周至结项 | [系统 RMS、E4、保护与接地](route-v0.11-followup/README.md) · [交付 06](route-v0.11-followup/交付06_并离网记录.md) |
| 故障复验 | [7 号单源电机再加速与 T4 多机过电压](route-v0.11-fault-closure/README.md) |
| B1 整定复验 | [最大进口解列与故障回归](route-v0.11-b1-frequency/README.md) |

各阶段包含原生记录、波形、研究结论、复算入口和 SHA-256 清单。可在各阶段目录用标准 Python 执行 'verify_archive.py'，首周可传入邻近的 v0.2 基线复核原值。重新运行原生仿真依赖已配置的 PowerFactory 2024、Python 3.10 接口、交接输入及导入工作库。2.5% 功频下垂、1.15 p.u. 调制指令上限和 7 号机械卸载时序均为经过本轮验收的研究设置。 [工程假设登记](../../ASSUMPTIONS_PF.md)

首周冻结假设快照沿用原目录的相对引用。按现仓库目录可从以下入口回查。 [T4 建网表](../../../results/pf_handover/T4/build/) · [既有研究假设](../../../ASSUMPTIONS.md) · [工况断面](../../../results/pf_handover/T4/sections.csv) · [v0.2 专家意见](../2026-12-10/route-v0.2/review_closure/README.md) · [v0.11 首周](../2026-12-10/route-v0.11/README.md)
## 后续验证

[V0.3 研究归档（2026-12-12）](../2026-12-12/README.md)补充两张间隔卡的配合、2 号母差原生动作和 7 号 F2 分相限流，并更新 18 项状态与结项评审证据。
