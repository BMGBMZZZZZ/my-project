# TR4 PowerFactory · 路线 v0.11 第 1 周归档

**12 月 11 日三份材料已备齐。** 7 号复压闭锁计算已从附录 C 的窗口初算推进到并网限流正式重算。并网仅 ES2 时，BC10 控制电流 731.1 A，窗口上限 487.4 A。2 号单源、分段工况可保留部分馈线窗口，主变低压后备跨工况窗口仍无解。 [开工探查](probe_report.md) · [研究输入登记](inputs/ASSUMPTIONS_PF_v011.md)

| 项目 | 本轮结果 | 查阅 |
| --- | --- | --- |
| D0 12 月 11 日提交材料 | 王 1、王 5、张 5 三份初稿，27 处数字有逐项出处 | [D0](d0_submissions/README.md) |
| D1 7 号复压闭锁 | 464 行与附录 C 同样本核对通过。统一门槛条件下，LF 在已收敛负序导纳样本中的门槛范围为 310.36–437.79 A | [D1 结果](d1_vcoc_s7/README.md) · [mgflow 本地补丁](d1_vcoc_s7/cases_db74192_vcoc.patch) |
| D2 2 号单源和分段 | 回归 960 点，保留原有 12 个失败点。新增 4,928 点全部收敛，T1/T2 低压后备无全工况交集 | [D2](d2_scheme2_single/README.md) |
| D3a、D3b 构网控制 | A1、B1 均完成 10 s 无扰动及 1.5 s 零电压原生 RMS。A1 约 0.33 s 恢复，B1 基准 H=2 s 故障切除后仍有振荡 | [D3](d3_regfm/README.md) |
| D4 电容规则和零序 | 严格试投口径全年的无功吸收越限与反送为 0 / 0 小时。S006 初始单相电流 13.177 A，较 K4 高 0.36%。包 4 单相逐键重跑 2,144 条 | [D4](d4_cap_rule/README.md) |
| D5 王 3 | 5,394 小时进口低于 0.1 MW，全年整点有功反送为 0。给出拾取测量误差和延时边界 | [D5](d5_wang3/README.md) |
| D6 时间链 | 最紧名义裕度 0.69 s，取决于母联及本地电源联跳。已有静态相量证据的最小裕度 1.34 s | [D6](d6_time_chain/README.md) |
| D7 等值电机前置 | 独立 PFD 含 12 组已通过潮流和 1 s 无扰动 RMS 的工况 | [D7](d7_motor_prep/README.md) · [PFD](d7_motor_prep/S7_motor_cases.pfd) |

## 核验与复算

本目录用 Python 标准库核对文件大小、SHA-256 和主要工程数据。提供 PR #20 固定归档路径时，程序还会逐值重新定位 D0 的源记录。

```powershell
python -I -B verify_archive.py
python -I -B verify_archive.py --baseline <PR20-route-v0.2>
```

D1、D2 复算传入固定提交 db74192 下的 projects/tr4-typical，应用 D1 补丁后运行。D3 正序参照需要 NumPy 与 Matplotlib。D4 原生专题使用本机已验证的 tr4_t4_followup 回放脚本及导入库。D7 另用 workflow 固定版本 231e9ff 下的 cases/tr4-typical 网络。对应分项脚本提供参数入口。

本轮归档日期为 2026-12-10，范围为路线附录 D 的第 1 周。B1 保留 H=2 s 基准与 H=0.5 s、5 s 对照。 [完整性清单](manifest.json) · [核验程序](verify_archive.py)
