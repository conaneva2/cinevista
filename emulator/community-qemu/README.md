# A6000 社区 QEMU 的 A7R II 4.01 实验补丁

基础为 QEMU v10.1.0 和 voxivoid/a6000-qemu 的提交 62cf3bc5dcb77cfe5ce34605a1ed883fe9ae3887。先按[社区构建说明](../../docs/research/COMMUNITY_WARM_401.md)准备源码。本文目录的补丁按 GPL-2.0 发布，与社区设备模型配套。[上游源码与许可](https://github.com/voxivoid/a6000-qemu/tree/62cf3bc5dcb77cfe5ce34605a1ed883fe9ae3887) · [GPL v2 正文](COPYING)

在已合入上游 overlay 的 QEMU 源码树中，按顺序用 git apply --check 检查、再用 git apply 应用所需补丁。

| 本机配置 | 构建内容 | 已实测的用途 |
|---|---|---|
| checkpoint_build | 0001 | 同一时钟模式下保存和还原 CXD4115 计数、原到期事件、IRQ 状态及 CXD90014 系统控制寄存器。机背的「保存并重放设备恢复点」使用这个构建。 |
| timer_build | 0001 和 0002 | 按 Sony 的原定义修正通用定时器的中断使能与三位分频选择。用于定时器基线与无新构建时的兼容实验。 |
| broadcast_build | 0001–0003 | 单页广播遍历有映射的转换表，保留四核同步。 |
| smp_build | 0001–0005 | 前一版暖启动基线。宿主四核轮转为 1 ms，关闭 A6000 存储代答，只还原 4.01 快照核实的控制器配置字。 |
| storage_reset_build | 0001–0006 | 本机默认暖启动。只读 bank 0、复位完成位、按位清除、两级中断使能。 |

这些构建使用与社区机型相同的 arm-softmmu 配置。编译目标 qemu-system-arm，运行前按 config/community-warm.lock.json 核对构建指纹。换平台或工具链后需要重新做寄存器、DDR 及看门狗验收。本机对照脚本为 tools/check_cxd_timer.py 和 tools/warm_checkpoint.py。[实测条件与复查命令](../../docs/research/RESUME_CHECKPOINT_401.md)

四核测试与 GitHub 更新检查见[验收记录](../../docs/research/SMP_RESUME_401.md)。

使用 `python3 tools/check_nand_reset.py` 独立验证复位与中断。[4.01 原驱动、时序差异和介质对照](../../docs/research/NAND_RESET_RESUME_401.md)
