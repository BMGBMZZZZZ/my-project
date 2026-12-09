# PowerFactory 研究包运行说明（包 0–包 7）

> **未在 PowerFactory 中运行过。** 本目录的说明与 `../scripts/` 的脚本只写未测。

## 顺序

1. 手工建网（`../BUILD_MANUAL.md`），按交接包 `build_checklist.csv` 核对。
2. 填 `../scripts/pf_interface.json`：`licence`（许可模块）、`paths`、`project`；逐项核对标“待我核对”的名称，核对后改为“已核对”。
3. 包 0 → 包 1 → 包 2；之后包 3–包 7 可按需单独运行。
4. 把导出目录交给 `python -m perunit_study pf-compare`，得到并排对照表（第六部分）。

| 包 | 说明 | 所需许可 |
| --- | --- | --- |
| pkg0 | [模型校核：固定注入潮流](pkg0.md) | scripting_and_automation |
| pkg1 | [运行方式](pkg1.md) | scripting_and_automation |
| pkg2 | [带控制潮流 + 预想事故分析](pkg2.md) | scripting_and_automation、contingency_analysis |
| pkg3 | [全年准动态仿真](pkg3.md) | scripting_and_automation、quasi_dynamic_simulation |
| pkg4 | [三相与不对称短路](pkg4.md) | scripting_and_automation |
| pkg5 | [保护动作校验](pkg5.md) | scripting_and_automation、protection_functions |
| pkg6 | [静态电压稳定 PV 曲线](pkg6.md) | scripting_and_automation、transmission_network_tools |
| pkg7 | [电动机起动](pkg7.md) | scripting_and_automation、motor_starting |

## 公共接口项（`pf_common.py`）

| 键 | 值 | 状态 | 说明 |
| --- | --- | --- | --- |
| `attributes.result.load` | `"Load"` | 待我核对 |  |
| `attributes.result.rows` | `"GetNumberOfRows"` | 待我核对 |  |
| `attributes.result.find_column` | `"FindColumn"` | 待我核对 |  |
| `attributes.result.get_value` | `"GetValue"` | 待我核对 |  |
| `commands.load_flow` | `"ComLdf"` | 待我核对 |  |
| `classes.scenario` | `"IntScenario"` | 待我核对 |  |
| `packages` | （分组） | — | |
| `licence` | （分组） | — | |
| `connect.module` | `"powerfactory"` | 待我核对 |  |
| `connect.mode` | `"inside"` | 待我核对 | inside = 在 PowerFactory 内运行（powerfactory.GetApplication()）；engine = 外部 Python 以 Engine 模式（powerfactory.GetApplicationExt()） |
| `project.name` | （分组） | — | |
| `project.study_case` | （分组） | — | |
| `folders.study_cases` | `"study"` | 待我核对 |  |
| `folders.study_case_class` | `"IntCase"` | 待我核对 |  |
| `project.scenario_prefix` | （分组） | — | |
| `folders.scenarios` | `"scen"` | 待我核对 |  |
