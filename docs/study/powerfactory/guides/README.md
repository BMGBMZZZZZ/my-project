# PowerFactory 2024 研究包运行说明

本项目已在 TR4 T4 独立工作库运行包 0–4、6 和 7。包 5 已盘点保护设备，等待用户提供实际装置和定值组。[研究报告](../REPORT_DRAFT.md) · [逐包验收状态](../verification/study_status.json)

## 复现顺序

1. 使用与 PowerFactory 24.0.2 相匹配的 64 位 CPython 3.10。由已验收的建网入口在空白工作库创建工程，核对清单、回读参数和拓扑。[建网核对和入口](../BUILD_VERIFICATION.md)
2. 复制研究接口清单为本机配置，填写工作库、交接目录和本次导出目录的实际路径，核对许可模块、工程和研究工况。[接口清单](../scripts/pf_interface.json)
3. 依次运行包 0 和包 1。包 0 先用仓库虚拟环境执行 `python -m perunit_study pf-compare`，确认固定注入模型。包 1 验证五种运行方式。其余包从已验收工程的独立副本执行，单一 PowerFactory 席位串行使用。
4. 对本轮原生导出的 CSV 再次执行仓库虚拟环境中的 `pf-compare`，按工况键查看算术差及覆盖范围。[全部对照表](../../results/pf_compare/T4/COMPARE.md)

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
