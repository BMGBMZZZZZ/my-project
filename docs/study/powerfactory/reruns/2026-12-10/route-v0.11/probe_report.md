# 开工探查

本轮以 2026-12-10 的路线 v0.11 附录 D 为任务口径。第 1 周提示词提供文件、现有脚本和验收细节。路线 v0.2 用于重现原始证据。

| 路线所述 | 本机和仓库核验 | 本轮处理 |
| --- | --- | --- |
| my-project PR #20 分支提交为 59fea76，撰写时待合入 | GitHub 已合入 main 49d80b98。比较 59fea76 与 main，归档树无新增文件差异。本地 PR #20 归档核验 210 个 SHA-256、44 个 T4 和 18 个图纸工况键全部通过。 [PR #20](https://github.com/BMGBMZZZZZ/my-project/pull/20) | 以合并后的相同归档为数据基线，在工作区交付本轮可迁移的归档目录 |
| cases 的 mgflow 来自 db74192 | cases main 为 d2032ed5，当前项目树只有 projects/tr4。固定来源 db74192 内有 projects/tr4-typical/mgflow，原始窗口和短路脚本可复跑。 [固定版本](https://github.com/BMGBMZZZZZ/cases/tree/db74192b72d0fa40a12c8371b75938935f40ec91/projects/tr4-typical) | 从 db74192 的已归档工作副本实施增量。交付可在该提交应用的补丁，原有四项复核及新增四项单测通过 |
| PF 2024 24.0.2.0、有 RMS 接口 | 主程序文件版本 24.0.2.0，安装包版本 24.0.2.36。64 位 Python 3.10.11 读入接口。独立测试库 ComLdf、ComInc、ComSim 均返回 0 | 原生计算在新建研究库或交付 PFD 导入库的副本运行，保持源码所列断面和模式 |
| 附件路线、脚本及窗口 CSV | 六个附件逐文件复制，并核对源与副本 SHA-256 | 原件副本随归档放在 inputs，大小与哈希由 manifest.json 登记 |
| 原始 T4 工程输入 | 主交付 PFD 的 SHA-256 为 ea67f4a2588096d494061e5941ead5b247b4709b61f8628c4fe2b70c5321f2c4。并列存档 PFD 的 SHA-256 为 03fd9fe7c6644cfa4d70a945fdab6ff39cb38e0c51ba4536fa84c3c0ec53ad06 | D4 工作库复制前后均核对导入库及主交付 PFD。D7 用归档接线重建，另行导出 PF 文件 |

受 Windows 局部工作区 ACL 影响，Python 对归档及本机 PF 组件的普通沙箱调用曾返回拒绝访问。按工作区之内的具体校验和计算申请并获自动审核批准，复跑成功。

[附件与计算清单](manifest.json) · [7 号代码补丁](d1_vcoc_s7/cases_db74192_vcoc.patch)
