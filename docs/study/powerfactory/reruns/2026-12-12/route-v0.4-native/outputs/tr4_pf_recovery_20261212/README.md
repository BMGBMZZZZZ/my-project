# TR4 PowerFactory 启动诊断与复验

2026 年 12 月 12 日　｜　PF 2024 24.0.2　｜　Windows 64 位 Python 3.10.11

**已复现当前受限 Python 进程的文件读取问题。** 原目录 17 项读取检查中有 9 项被拒绝。使用项目副本后 7 个工程文件恢复可读，安装目录里的 PowerFactory.ini 和 PowerFactory_logging.ini 仍返回 PermissionError 13。权限是首要排查方向。未取得应用层错误码或正常权限下的本次对照，不能把它认定为超时的唯一原因。

## 证据

| 时间或试验 | 结果 |
|---|---|
| 12 月 10 日 | [连接读回](diagnostics/historical_success.json)显示 64 位 Python 3.10.11、24.0.2，独立库约 11.49 秒返回。[同期项目记录](diagnostics/historical_access.txt)说明类似读取限制曾在具体任务获得授权后恢复。 |
| 12 月 12 日首次四次 | [两种 Python](diagnostics/pf_preflight.json)、[独立临时目录](diagnostics/recheck_tr4_pf_probe_jnxpyt6u.json)、[历史环境变量](diagnostics/recheck_tr4_pf_probe_psfct8vy.json)均能加载接口，依次在 75、75、90、100 秒达到时限。GetApplicationExt 尚未返回，未进入模型导入、SOC 输入或潮流迭代。 |
| 文件读取对照 | [原目录](preflight_project.json)与[项目副本](diagnostics/preflight_inputs_copy.json)均能读主程序、接口、数据库模板、PFD。原 PFD 摘要与交付一致。当前 PowerShell 可以读取两个安装配置，受限 Python 进程无法读取。 |
| 独立配置复测 | 采用内容摘要相同的配置副本和独立库，记录停在[应用启动调用](diagnostics/fifth_attempt_interrupted.log)。自动审批拦截了可能携带环境或路径信息的 Visual Studio 遥测外发。该次中止单列，不计作第 5 次超时。不能用这次拦截解释此前四次超时。 |
| 权限对照 | 当前会话禁止提权，申请仅检查三个文件能否读取首字节也被拒绝。未更改安装、许可、目录访问控制或用户工程库。 |

## 原生复验入口

两个入口都应保留在原项目的 `outputs/tr4_pf_recovery_20261212` 目录。使用有权正常运行 PowerFactory 的本机工作账户，保持单席位空闲。无须管理员权限。入口不修改系统设置，不自动关闭已有会话。程序包含启动保护，读不到必要文件就列出路径并退出。原生分支本轮尚未跑通。

- [01_PF_Pilot.cmd](01_PF_Pilot.cmd) 先验输入和占用，创建独立空库。连接后核实库路径和版本，导入归档 PFD 副本，运行 B 方案第 10 年 H0000 至 H0354。前 342 点与归档逐项回归，另报 H0342 和 H0354 两个修正点。
- [02_PF_All.cmd](02_PF_All.cmd) 自带上述试算。试算完成且基线回归通过后，串行运行 B、A 两方案，各两年正常态和十类事故。正常态沿用逐时 ComLdf，事故沿用 ComStatsim，每批 2,190 小时。共 44 条年度序列、385,440 点。355 点试算不重复计入年度结果。
- 每次新建 `runs` 下的独立目录。先看 `preflight.json`，失败看 `failure.json`、子目录中的 `phase.json` 和 `run.log`。出现 `connection.json` 代表新库已核实。试算比较见 `pilot/pilot_comparison.json`，全量汇总见 `native_summary.csv`。启动等待上限 120 秒。超时仅结束本次子进程。

[离线回归记录](regression.json)覆盖原第 10 年正常 8,760 行及两年事故 80 批 175,200 行，另测了错时标、错误计划值、基线偏差的拒收以及批量计数。执行校验用 `python -I -B check_offline.py`，需要本项目归档。模拟测试不产生原生结果。

## 第 5 步新增判断

- [正常态交流计算](ac/README.md)沿用原电容器投切状态。对比原生 17,520 点后，计算 A、B 共 35,040 点。A 有 30 个正常超限小时，B 为零，峰值 22.495630 MW，最小余量只有 4.370 kW。第 10 年 B 的 H0342、H0354 计算值分别为 1.092232、22.489905 MW。
- [事故沿用原网损的筛查](screen/README.md)按两并网点均受 22.5 MW 限制估算。B 仍有 226 个事故样本超限，其中矿区口 195 个，转至新能源站口 31 个。[优先复验表](screen/PCC_B候选事故复验51时刻.csv)列出全部 51 个年度时刻。计量点、考核周期和事故豁免仍待接入方确认。两类计算分开引用。
