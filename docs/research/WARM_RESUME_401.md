> 本页记录早期 QEMU 5.1 对照。社区四核构建现已执行到设备恢复，见[后续 4.01 实测](COMMUNITY_WARM_401.md)。

# 4.01 原厂休眠镜像从恢复入口执行

## 在机背上复现

「从原厂休眠快照启动」会另起一个 CXD90014 QEMU，按物理地址加载 1531 个已保存区段，共 197783552 字节。普通「启动」键保留现有原生窗口路径。两个启动路径都接受本机停止操作。快照模式没有挂盘。生成的 ELF 在独立临时目录中，用完自动删除，大小约 189 MiB。公开仓库只包含源码和复查说明。

4.01 的 WBI 头指定入口 0x80052d1c。原内核符号 cxd90014_cpu_resume_ssboot 与快照指令相符。休眠代码 0x403ed034 将 0xc0020000 装入 SP，与 Sony 官方 pm_stack_phys、ESRAM_BASE 和 SUSPEND_WORKAREA 一致。恢复入口在读取保存的 CPU 状态之前需要一段可写的栈。本机实验的小型加载器提供上述休眠工作区作为入口栈，真实引导程序交接时的 SP 数值尚未取得。加载器只设置 SP 和 PC。

## 实际执行到的位置

使用复位默认 SP=0 的对照会丢失早期缓存函数的返回路径。提供上述入口栈后，原代码完成缓存函数调用，读取快照保存的协处理器寄存器，并自行恢复 SP=0x4d5dfe60。在 0x80052de0 通过原指令写入 SCTLR=0x10c5387d，预期分支目标为 0x40052e00。QEMU 在 0x80052de4 发生 Prefetch Abort，IFSR=0x2d。故障涉及恢复后用于当前物理指令地址的恒等映射。快照保存的一级描述符为 0x80011452，域 2、client、XN。内核虚拟地址的页表项不同。在未连接调试器的独立启动和机背 API 启动中均取得同一首个异常。这两次由实验加载器建立入口 SP 与 PC，调试器写入次数为零，原厂页表和断言保持原样。没有到达恢复后的设备回调或 Android 桌面。

[A6000 项目保存的同代休眠实验](https://github.com/voxivoid/a6000-qemu/blob/62cf3bc5dcb77cfe5ce34605a1ed883fe9ae3887/docs/reference/RE_WARM_RESUME.md)记录了相同页表描述符和故障状态。该参考文档描述 A5000 休眠实验，发布在 A6000 仓库。对应的 [QEMU 10.1.0 补丁](https://github.com/voxivoid/a6000-qemu/blob/62cf3bc5dcb77cfe5ce34605a1ed883fe9ae3887/patches/qemu-v10.1.0-sony-a6000.patch)确实包含 Cortex-A5 取指时序选项。本项目目前使用的 QEMU 5.1 固定构建保持原有 CPU 行为。下一项验收是在独立候选构建中保持原页表和异常机制，观察原分支是否自然到达 resume_after_mmu 与保存栈中的 cxd90014_pm_enter 返回点，并回归普通冷启动。跨机型的成功记录和指令预取解释尚未在 A7R II 硅片独立验证。[Sony 内核公开入口](https://oss.sony.net/Products/Linux/DI/ILCE-7RM2.html)和 [Arm Cortex-A5 技术手册第 7.3 节](https://documentation-service.arm.com/static/5e8e29f088295d1e18d37ff1#page=138)

## GPU 计数可以独立核对

从 4.01 内核的 irq_to_desc、kstat_irqs_cpu 原代码重建地址计算，快照中的两段函数与原内核逐字节一致。沿 irq_desc、irqaction、原线程处理函数到 grm_gles 私有对象，逐项核对 dmpgles2 名称、原模块指令、MMIO 窗口。四个 CPU 槽的 IRQ76 累计值为 36、0、0、0；驱动累积的待处理状态字在快照点为 0。记录只给出中断线记账，不能分派到首包、P3D/PSC/PPF 的单个事件。冷启动实验仍需证明实际命令执行、对应用途的中断和窗口帧之间的联系。

同机型原厂快照、原子系统文件和原始诊断跟踪只在本机保存。复查工具为 tools/check_snapshot_irq.py、tools/probe_warm_resume.py 和 tools/warm_resume.py。

## 离线复查命令

在已经准备好上述本机输入的工作区，QEMU 路径取自 config/native-window.lock.json。A7R2_WBI、FWTOOL_ROOT、A7R2_KERNEL、A7R2_GLES 分别指向 nflasha5、fwtool.py 源码目录、vmlinux.bin 和 grm_gles.ko。图形计数读取程序只读输入。启动程序核对快照和 QEMU 文件哈希，状态 guest_fault 表示取到了异常，进程退出码为 2。

```sh
python3 tools/check_snapshot_irq.py --wbi "$A7R2_WBI" --fwtool-root "$FWTOOL_ROOT" \
  --kernel "$A7R2_KERNEL" --driver "$A7R2_GLES"

python3 tools/probe_warm_resume.py --wbi "$A7R2_WBI" --fwtool-root "$FWTOOL_ROOT" \
  --qemu "$A7R2_QEMU"
```
