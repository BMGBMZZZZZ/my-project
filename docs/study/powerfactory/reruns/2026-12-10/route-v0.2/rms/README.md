# 本机 RMS 执行与 T4 动态模型

本机 PowerFactory 2024 产品版本 24.0.2.0 可以执行 RMS。交接工程的两个无扰动基态均已完成 ComInc 初始化和 ComSim 积分，两条原生结果曲线各有 12 个采样点，最后一个时标均为 0.100 s。

| 模式 / 断面 | 基态电源 | 初始化 / 积分返回码 | 0.100 s 的负荷站 10 kV Ⅰ段电压 |
| --- | --- | --- | ---: |
| M19 / S003 | 矿区 PCC 并网 | 0 / 0 | 1.004907 p.u. |
| M21 / S006 | 储能参考、无柴发及光伏有功 | 0 / 0 | 1.009327 p.u. |

源 PFD 中有 8 台静止发电机元件、2 台异步电机元件；项目内的 ElmComp、ElmDsl 和 ElmRelay 对象计数均为零。无扰动检查说明求解器可用。并离网切换时的频率最低点、限流后的恢复和穿越能力需要对应该设备的构网控制模型、限流/保护参数及动作逻辑。可用本次 S007 单台储能退出的高充电断面检验后续模型。DIgSILENT 的公开示例也区分正序 RMS 的构网模型及其控制器。[厂家构网变流器示例](https://www.digsilent.de/en/faq-reader-powerfactory/how-can-i-simulate-the-primary-response-of-generating-units-with-converters-during-frequency-excursions.html)

[本机原生命令、对象与时标](rms_probe.json) · [输入摘要](run_evidence.json) · [备自投静态与 RMS 研究](../interlock/README.md)
