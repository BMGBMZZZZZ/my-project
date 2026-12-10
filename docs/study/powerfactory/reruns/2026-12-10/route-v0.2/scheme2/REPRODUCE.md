# 2、7 号算例复现

以下路径以 `route-v0.2` 为起点。两个算例输入各固定到一个 Git 提交。首次运行需 Git、Python 3.10 及两仓库的读取权限。恢复程序在临时目录读取 Git 对象，只向 `scheme2` 导出所需的两个输入子树，校验 9 个登记文件的 Git blob 并保存提交标识。重复运行会核验现有输入。[输入对象清单](input_git_blobs.csv) · [cases 固定版本](https://github.com/BMGBMZZZZZ/cases/tree/db74192b72d0fa40a12c8371b75938935f40ec91/projects/tr4-typical) · [workflow 固定版本](https://github.com/BMGBMZZZZZ/workflow/tree/231e9ff8233d857c4ac8e23a7eea54b49a4c62de/cases/tr4-typical)

```powershell
python -B scheme2/restore_sources.py
```

已有两个 Git 副本时可离线恢复。`--existing` 指向包含 `source_cases`、`source_workflow` 两个副本的共同目录。`--destination` 可选，供在单独目录验证输入时使用。归档复核已用此方式从两个固定提交导出，再次运行通过完整性检查。两个提交均由 GitHub 接口单独核实。本次网络环境中，直接 HTTPS 拉取曾遇连接重置；使用本地已有提交的恢复和复算已通过。

本次复算使用 Python 3.10.11、NumPy 2.2.6、SciPy 1.15.3、NetworkX 3.4.2、pandas 2.3.3。重建年度潮流还需 pandapower 3.5.4。绘图使用 Matplotlib 3.10.9 与可显示中文的字体。可在独立 Python 环境安装这些版本。

```powershell
python -m pip install numpy==2.2.6 scipy==1.15.3 networkx==3.4.2 pandas==2.3.3 pandapower==3.5.4 matplotlib==3.10.9
```

| 专题 | 脚本顺序和输入 |
| --- | --- |
| 2 号三序、接地和保护 | 在 `scheme2` 依次运行 `rerun.py`、`grounding_review.py`、`mode_sensitivity.py`、`high_resistance.py`。各脚本读取两个固定子树及前序产物。[2 号报告](README.md) |
| 7 号三序和保护 | 已附 4 组年度潮流负荷包络。需要重建包络时按照报告依次运行 `drawing_load.py` 的四个参数组合，再运行 `study_s7.py`。[7 号报告](../scheme7/README.md) |
| 7 号高阻接地 | `python -B scheme7_ground/scan.py`，读取同包两套方案的序网、接地及故障定义。[高阻接地结果](../scheme7_ground/README.md) |
| 模式和保护功能核对 | `mode_checks` 内的 `evaluate_settings.py`、`all_functions.py`、`check_ends.py` 读取两方案的结果或固定模型。生成 `s7_all_functions.csv` 后可运行 `zone_cover.py`。`register_drawings.py` 读取两方案、原生校核及失配结果，生成上一级工况登记表。`plot_windows.py` 生成馈线图。[方式用例](../mode_checks/README.md) |
| PF 原生三相校核 | 需 Windows、许可可用的 DIgSILENT PowerFactory 2024 和与其 API 对应的 64 位 Python 3.10。将 `POWERFACTORY_HOME` 设为本机 PF 2024 安装目录，再运行 `python -B schemes_pf/run_native.py`。程序在临时位置启动独立数据库，结果写入新时间戳目录。[原生报告及 116 点明细](../schemes_pf/README.md) |

## 已验证结果

- 在新的临时目录从上述两个提交恢复输入后，2 号重跑 `rerun.py`。故障包络、窗口、逐点样本与光伏闭锁对照四份 CSV 均与归档逐字节相同。
- 7 号采用归档年度负荷包络重跑 `study_s7.py`。故障、窗口、光伏闭锁对照以及继电器测量四份 CSV 均与归档逐字节相同。重跑 `scheme7_ground/scan.py` 时 240 点全部收敛，40 个金属性 CT 回归点的最大偏差为 0 A，160 个非零过渡电阻点通过故障相电压／电阻核对。窗口 CSV 与归档逐字节相同。
- 原生 PF 的正式批次是 `run_20261210_193331_959568`。归档保留 116 组故障记录和逐次命令、告警、错误、电源出力；工作站临时目录和安装目录的文字改为工作库类型与产品版本。该批运行的工作流网络来自 Windows 工作副本。恢复程序按 Git 原始字节导出，同一 JSON 可能因 LF／CRLF 换行使 SHA-256 不同；两套网络规范化换行后已比对一致。下表可分别复核历史工作副本与新导出。

| workflow 输入 | PF 历史工作副本 SHA-256 | 固定提交中的原始字节 SHA-256 |
| --- | --- | --- |
| `S2-base/network.json` | `fc822cf84a09f7fc67f077cdd3e07e6990265d246cd38683df0c3c31dfd02a0c` | `5a732b2fd4ac596599d767325c0624c7d648837bbbac2f7ed8ebed68d2d242be` |
| `S7-island-base/network.json` | `32a3ebaaefb99566e22acd12b31734a359bba058509c57c09d9ef08e80dce65c` | `60b4dcda95c0e510aa5d53ea3fdb39cbc52b3ced8477482b1a8e1a19721c662a` |
