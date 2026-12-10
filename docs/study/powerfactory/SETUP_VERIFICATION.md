# TR4 T4 环境与 PowerMCP 探查

2026-12-10，基线 `main@92b469d94dca`。交接清单的 30 份文件逐项核对 SHA-256。本机 PF 接口版本 24.0.2，主程序产品版本 24.0.2.0，使用 64 位 CPython 3.10.11。对照工具使用仓库虚拟环境 CPython 3.12.10，依照锁文件核对 29 项依赖，并使用 Rust 1.97.0、maturin 1.16.0 构建本仓库 wheel。`pip check`、构建以及 `pf-compare --help` 均成功。[环境与输入摘要](verification/setup/environment.json)

PowerMCP 0.5.1 在固定提交 `96867c11d774aa3b2c8cd0ef939adf6469193f06` 完成 stdio 握手，协商协议 2025-11-25，通过 `tools/list` 得到 32 个唯一工具。路径 A 已在本机独立工作库完成连接与数据库路径回读。研究包通过 PF 的匹配 Python 调用原生命令。下表保留第 0.5 步决策时的记录。[完整工具与参数](verification/setup/powermcp_tools.json)

## 第 0.5 步探查表
“支持”指该版本的实际工具清单与源码提供相应入口。建网、写属性、运行命令等业务行为留在用户确认后的步骤实测。

| 需求 | PowerMCP 在该版本的支持情况 | 对应工具 | TR4 T4 的处理方式 |
|---|---|---|---|
| 新建工程、创建或激活算例 | 可导入已有 PFD，可基于已有算例创建或激活目标算例；未提供从零创建 IntPrj 的工具 | `import_project`、`create_study_case` | 路径 A 在独立工作库创建新工程。工程和算例的创建与回读留到建网阶段 |
| 新建电网及无模板母线 | 支持在已有活动工程和算例内建立 ElmNet 和 ElmTerm | `create_grid_with_buses` | 使用交接包中的编号、额定电压和基准频率 |
| 用 T4 参数创建所有元件 | 部分支持。通用入口覆盖母线、负荷、同步机、线路、双绕组变压器；其中同步机、线路和变压器依赖模板。目录创建入口限定设备种类和目录参数 | `add_component`、`create_evemtbench_component` | A 按 T4 的 11 张建网表逐项创建并回读；EvEMTBench 目录数据不作 T4 输入 |
| 任意类型对象 TypLne、TypTr2、TypAsmo、TypSym | 无通用类型创建入口。目录创建器可在部分固定流程内创建或复用线路、变压器和同步机类型；没有按 T4 任意提供的参数创建四类类型对象的工具 | `create_evemtbench_component`、`add_component` | A 在核对每个类、属性和单位后创建所需类型，并回读实例的类型引用 |
| 母线连接、元件端开关、母联开关 | 部分支持。在支持的元件创建流程中按端口建 StaCubic，内部创建初始合位的 StaSwitch。已有可查询对象的标量开合位可尝试修改；缺少任意端口重接及按表建立 ElmCoup 的通用入口 | `add_component`、`modify_parameter`、`get_parameters` | A 按 switch.csv 的 kind、编号、初始状态和端点显式建模并反查连线；避免多建开关 |
| 静止发电机的限流倍数、短路模型和贡献系数 | 通用写入入口能接收已有对象的可写标量，未提供专门的 ElmGenstat 创建、短路模型选择或限流倍数校验工具。#69 的实际属性名、单位与适用模型仍待实机核对 | `modify_parameter`、`get_parameters` | A 在隔离副本内按主方法与 IEC 方法分别核对，回读参数并用相应求解取证 |
| 工程盘点、读写属性 | 支持查询、属性读写及部分元数据。读取可扩展至工程树；写入作用于所有计算相关匹配对象 | `list_objects`、`list_components`、`get_parameters`、`modify_parameter` | 写前限定工程、电网、类及唯一全路径。对象引用和命令选项按 PF 本机 API 回读 |
| 潮流 ComLdf、短路 ComShc | 有命令入口。当前实现以 Execute 返回码判定；短路工具的参数只有 GUI 显示选项，不含故障点、故障类型或方法 | `run_loadflow`、`run_short_circuit` | A 调用相同 PF 原生命令，增加本次有效性、命令选项和新增告警的验收 |
| 事故分析 ComSimoutage | 支持运行、部分开关事件定义、筛选、结果变量和读数；27 个事故及每条事后动作的表达能力尚未逐项实测 | `create_contingency`、`run_contingency_analysis`、`get_contingency_results` 等 | A 按正式事故、补充事故和 post_actions.csv 调用 PF 原生功能 |
| 运行方式、全年准动态、PV 曲线、静态电动机起动、保护校验 | 清单中没有对应的专用执行入口，也没有指定任意 PF 命令并执行的工具 | 无对应工具 | A 在第 1 步核对命令和结果接口后执行相应研究包；保护定值由用户配置 |
| 读结果、按约定导出 | 支持属性、事故结果、潮流快照及读取既有 CSV；缺少直接输出全套研究包指定文件与列的工具 | `get_parameters`、`get_contingency_results`、`get_contingency_summary`、`run_loadflow`、`read_results_csv` | A 复用研究包的导出定义，以真实结果逐列校核单位和符号 |
| 执行已有 Python 研究包、指定独立工作库 | 此服务无执行任意 Python 脚本的工具。其 PF 后端调用无工作库参数的 GetApplicationExt()；`cfg_path` 指向仿真配置，未提供工作库实路径校验 | 无对应工具 | A 使用本机 PF Python，连接时显式指定工作库，回读一致后再执行获确认的步骤 |
