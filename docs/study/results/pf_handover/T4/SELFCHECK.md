# 交接包自检报告（第四部分）

交接包清单 manifest.json SHA-256：`7d6add4a2d9bc8ec4272535333e34f821a7c2dc1dbd451ebba3d1e66b158f7c6`

| # | 核对项 | 结果 | 发现 | 统计 |
| --- | --- | --- | --- | --- |
| 1 | 重解核对：参考格子重解后与正式成果、参考结果一致 | 通过 | 0 | `{"adopted_cells": 1848, "reference_cells": 11, "max_abs_dev": {"vm_pu": 4.9525268330796735e-09, "flow": 4.9626917686396155e-08, "margin": 4.949100018691865e-10}}` |
| 2 | 回读核对：只用交接包建网、固定注入求解，与参考结果比较 | 通过 | 0 | `{"cells": 11, "max_abs_dev": {"vm_pu": 3.1522669363681644e-07, "va_degree": 1.5500804053658612e-06, "flow": 9.619997176302242e-05}, "solver": "pandapower 3.5.6"}` |
| 3 | 物理核对：岛内功率平衡、档位在范围内、电源不超额定、平衡源与正式成果一致 | 通过 | 0 | `{"max_abs_island_residual_mw": 7.767622049405768e-06}` |
| 4 | 规则核对：开关与方式表一致、无闭锁、接地规则、事后动作符合框架、格子在现行判据下通过 | 通过 | 0 | `{"reference_cells": 11, "post_action_rows": 257, "formal_events": 11, "supplementary_events": 16}` |
| 5 | 一致性核对：引用的元件都在建网表、编号唯一、无空白、逐时步数单位符号与清单一致 | 通过 | 0 | `{"files": 30, "ids": 99, "hourly_steps": 8760}` |

说明：本自检只在引擎和 pandapower 中运行，PowerFactory 侧未在 PowerFactory 中运行过。
