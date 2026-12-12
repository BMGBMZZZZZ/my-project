# E0　版本、输入和既有证据核对

2026 年 12 月 11 日，Windows、Python 3.10.11、PowerFactory 2024。**本地冻结包与本轮输入可以用于复算。** 按 [V0.3 计划](<../../docs/TR4-PF后续完整任务计划-v0.3.md>)限定工作范围。工程判断以同一工况的电源和量测通路为准，旧图用来核对输入，建议方案与已算方案分开记录。

| 核对项 | 实际结果 | 采用方式 |
| --- | --- | --- |
| 版本与分支 | [my-project 的 main](<https://github.com/BMGBMZZZZZ/my-project/commit/1f85e5cba76493b0620c85dbaafa560cc7a75be1>) 是 [PR #21](<https://github.com/BMGBMZZZZZ/my-project/pull/21>) 合并提交，未发现更晚 PR。[cases 固定提交](<https://github.com/BMGBMZZZZZ/cases/commit/db74192b72d0fa40a12c8371b75938935f40ec91>) 可读，未查到 tr4-typical-vcoc 分支 | 当前 PF 目录为本地文件夹，按冻结包离线计算。仅核远端版本，不建分支，不发布 |
| 原归档 | 6 份原核验均返回 0。总包程序核过 1,300 个文件、7 份阶段清单、源 PFD 及离线判据 | 原总包只读。未修改原脚本、归档或 PFD |
| 2 号 | [图 5.2-2][fig2]的 35 kV 两段各接一台主变，ES2、ES4 分属Ⅰ、Ⅱ段，图示 35 kV 为小电阻，10 kV 为线圈 | D2 按高压 CT、低压 PT，10 kV 母联分位。1.5 与 1.1 In 分开。35 kV 自动跟踪线圈是候选，未改 D2 原三序输入 |
| 7 号 | [图 5.2-7][fig7]四回光储均接Ⅰ段，实装公网在Ⅱ段。GS1、GS2 分属两段 | 仅 ES2、PCC 和柴油均退出时，若分母联则Ⅱ段失电。两段存在必保负荷的基准下不能判连续 |
| D1、D2、D6、D7 | 任务单 E0 列举的 26 个文件或目录都在，D2 含 forward 字段。D1 的 FX/LF/BC10 为 270/370/410 A。D2 低压侧原窗口无解。D6 最不利名义预算 1.31 s | D2 量测沿用，E2 区分方向和分流。E3 区分后备启动、开断路径与全故障切除。D7 旧表 216 例中 155 例算完，37 中断，24 失电，42 例达旧判据，不能直接用于本轮 |
| RMS 环境 | PowerFactory.exe 24.0.2.0，Python 接口 24.0.2。独立临时库导入 D7 源 PFD，读回 12 个工程。试跑 ComLdf、ComInc、ComSim 返回码均为 0 | [E4 模型记录](<e4_s7_reaccel/base/model.json>)与逐例命令、波形单独保留。区分接口可运行与各算例是否有效 |
| 附件 | [路线](<inputs/TR4-PF后续开展路线-v0.12.md>) §3.2、3.5、3.7、5.6、5.8、7.4 和附录 E 可查。旧任务单提及的独立《TR4-PF路线v0.11-结果复核-v0.1.md》未在所给附件找到 | V0.3 只引用四项输入和判据。直接核 PR #21 原始量测与核验记录，不把缺失附件当作已读。E1、E5–E9 未启动 |
| 专家意见 | 知识库原件复查、原待办、本地 V2.2 和[既有归档][record]对应 18 项 | 楼 1、楼 3 部分采纳。未见整项签认。原待办保留原日期，按 V0.3 将楼 1、楼 4、孙 3 列为结项后，实际交接待记 |
| 统计口径 | 同为 T4-M19，D5 采用 qcircle 的年度数据，0 < 进口 < 0.1 MW 有 5,394 h，最大进口在 H810。D4 严格试投为 5,667 h、H7674。两版均无整点有功反送 | 王 3 并列标注数据版。张 4 用 D4 对应 H7674。未由整点数据推断秒级动作 |
| 三册与电量 | 沿用 11 月 20 日 V2.2 研究稿及第 3 轮核算。原三册的 1 号数值未换为其他方案 | 本轮研究值仅供复核。7 号电量层按 3.6 MW/段，动态算例按 245.7 A、10.5 kV、功率因数 0.92 换算，每回约 4.111 MW。相同 60% 比例不能代替同工况的 120 min 证据 |

## 原核验记录

在以下各目录执行 `python -I -B verify_archive.py`。在总包根目录执行 `python -I -B verify_bundle.py`。原程序保留不动。

| reruns 下的目录 | 通过的清单文件数 | 同步复核 |
| --- | ---: | --- |
| 2026-12-10/route-v0.11 | 104 | 首周工程判据 |
| 2026-12-11/route-v0.11-week1-check | 11 | 6 组附加 RMS 及审核记录 |
| 2026-12-11/route-v0.11-b1-sync | 18 | 6 组 D3 输入及原生结果 |
| 2026-12-11/route-v0.11-b1-frequency | 48 | 7 个频偏工况、14 条故障回归 |
| 2026-12-11/route-v0.11-fault-closure | 113 | 16 个 S7 试验、7 个 T4 恢复试验 |
| 2026-12-11/route-v0.11-followup | 366 | 后续各项必需证据 |

[输入目录](<inputs/>)内四份附件均按字节保留，另有回填前 V0.3 的只读备份包。原计划 SHA-256 为 `a6ea2cbeb51015ac85c9b11905de92e7896b7967469d2fd00f7fc125269bc43f`。图 5.2-2、5.2-7 的 SHA-256 与[原件索引][note]逐字节一致。附件和本轮产物的大小、SHA-256 见本轮清单。


[record]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/review_closure/README.md>
[note]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/review_closure/source_note.md>
[fig2]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/review_closure/fig_5_2_2.png>
[fig7]: <https://github.com/BMGBMZZZZZ/my-project/blob/1f85e5cba76493b0620c85dbaafa560cc7a75be1/docs/study/powerfactory/reruns/2026-12-10/route-v0.2/review_closure/fig_5_2_7.png>
