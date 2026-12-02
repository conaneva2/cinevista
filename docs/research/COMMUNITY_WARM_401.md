# 用 A6000 社区模拟器恢复 A7R II 4.01 原内核

在机背控制台按「从原厂休眠快照启动」，可以看到原内核恢复到哪一步、是否写出新的启动日志，以及随后为何停止。此次在这台电脑上，内核恢复了休眠时的调用栈，进入系统核心设备的恢复过程，随后虚拟看门狗触发复位。原生桌面和 APK 安装仍待验证。

## 接入哪个版本

| 部件 | 本次采用的依据 |
|---|---|
| 社区板型、Cortex-A5 取指、定时器 | voxivoid/a6000-qemu 的提交 62cf3bc5dcb77cfe5ce34605a1ed883fe9ae3887。取用 QEMU 补丁和 qemu-overlay 共 39 个文件，逐项核对 Git blob。保持上游实现原样。 |
| QEMU | 上游 v10.1.0，提交 f8b2f64e2336a28bf0d50b6ef8a7d8c013e9bcf3。编译目标为 arm-softmmu，本机构建的可执行文件 SHA-256 记录在 config/community-warm.lock.json。 |
| 机型依据 | 输入来自同一版本的 A7R II 4.01 原内核与 WBI 快照。恢复栈、调用方以及 syscore_resume 的位置来自这份内核和它保存的栈。 |
| 使用范围 | 暖启动选用社区四核模型，原生窗口冷启动沿用已验证的 CXD90014 板型。社区的高层 NAND、BOSS 和图形实现仍需在 A7R II 上分别验证。 |

社区工程采用 GPL v2。CineVista 用独立进程调用本地构建的 QEMU；公开副本提供自有观察程序、锁文件与来源链接。相关部件的适配成本是单独构建 QEMU 10.1、恢复离线内存和验证两条内核路径。本机使用的源码压缩包约 38.25 MiB，39 个社区文件合计约 0.56 MiB。依赖复用主机上的 GLib、pixman、编译器及源码中的 Meson，Ninja 和四个固定版本的子项目位于私有构建目录。[社区源码](https://github.com/voxivoid/a6000-qemu/tree/62cf3bc5dcb77cfe5ce34605a1ed883fe9ae3887) · [同代暖启动记录](https://github.com/voxivoid/a6000-qemu/blob/62cf3bc5dcb77cfe5ce34605a1ed883fe9ae3887/docs/reference/RE_WARM_RESUME.md) · [QEMU v10.1.0](https://github.com/qemu/qemu/tree/f8b2f64e2336a28bf0d50b6ef8a7d8c013e9bcf3) · [Sony ILCE-7RM2 开源资料](https://oss.sony.net/Products/Linux/DI/ILCE-7RM2.html)

## 四个执行位置如何验收

在板型复位后、CPU 首条指令前，把 WBI 保存的 1531 个 DDR 区段写回临时文件的对应物理偏移，逐段读回比对，共 197783552 字节。文件表示 1 GiB 物理地址空间，实验结束后删除。入口沿用 Sony 休眠工作区提供临时栈，实际引导程序交接时的 SP 未知。调试读取使用 Unix 套接字和执行断点，观察过程中不写客体寄存器。保持原厂页表和断言。

| 顺序 | 在 4.01 原代码实际观察到的值 | 验收意义 |
|---|---|---|
| 1 | PC 0x80052d1c | WBI 头与原内核恢复入口一致 |
| 2 | PC 0x40052e00，SP 0x4d5dfe60 | 开启 MMU 后到达内核虚拟地址，SP 与快照保存值相符 |
| 3 | PC 0x40052b6c，SP 0x4d5dfe88 | 返回休眠调用方，返回地址由原栈独立取出 |
| 4 | PC 0x401c72bc | 进入原内核 syscore_resume。执行前及末次采样的恒等映射一级描述符均为 0x80011452 |

读取内核日志环的写入偏移，比较快照载入后与客体运行后的差量，偏移由 50416 增至 50443，新写入一条含 WARMBOOT 的日志。只有上述执行顺序和原保存栈均匹配，控制台才显示内核已恢复。旧模型和同一社区板型的指令计数对照仍在 MMU 切换后触发原有取指异常。该差异说明社区模型能运行这段 4.01 代码；Cortex-A5 真机的逐拍时序仍缺独立测量。[上游 CPU 实现](https://github.com/voxivoid/a6000-qemu/blob/62cf3bc5dcb77cfe5ce34605a1ed883fe9ae3887/patches/qemu-v10.1.0-sony-a6000.patch)

## 这次为什么重启

在继续运行的四核配置中，读到了两份独立信号。定时器模型记录 watchdog expired，QMP 随后记录 SHUTDOWN，原因为 guest-reset。4.01 原内核对 0xf2402008 写入 0x7a314，随后对 0xf2402000 写入 0x80001012。另一次加入只读采样后，复位前连续六次都在原内核 v7wbi_flush_kern_tlb_range 的 0x40049ee4；当前地址从 0x42e01000 递增至 0x58a8e000，目标寄存器为 0xc7f03000。说明当时正在逐页推进。在函数入口另采一次，原栈依次给出 syscore_resume、cxd90014_resume、cxd90014_board_init、cxd90014_nandc_setconfig、__iounmap、__purge_vmap_area_lazy、flush_tlb_kernel_range。进入最后一个函数时的参数为 [0x3f002000, 0xc7f03000)，合计 560897 个 4 KiB 页。切换到四个 vCPU 共用单个 TCG 线程的对照同样触发看门狗。这个区间由延迟清理汇总产生；每个映射的来源以及真机执行时间仍待核对。冷启动 GPU 完成中断、原生闪存和 Android 桌面没有在这条路径得到验证。真机安装后的黑屏仍缺事故现场日志。[社区定时器源码](https://github.com/voxivoid/a6000-qemu/blob/62cf3bc5dcb77cfe5ce34605a1ed883fe9ae3887/qemu-overlay/hw/timer/cxd4115_timer.c)

## 本机复查与构建

已准备本地输入时，运行以下命令。机背根据本地社区构建是否存在选择恢复模型，并在执行前验证输入哈希。保留旧工具 tools/probe_warm_resume.py 进行对照。

```sh
python3 tools/community_warm_resume.py
python3 tools/virtual_camera.py --port 8765
```

从源码重建需使用上表两个固定提交。将社区 qemu-overlay 合入干净的 QEMU 树，应用社区 patches/qemu-v10.1.0-sony-a6000.patch，在 configs/devices/arm-softmmu/cinevista.mak 中启用 CONFIG_SONY_A6000=y 和 CONFIG_GENERIC_LOADER=y。在独立 build 目录配置 arm-softmmu，使用 --without-default-devices、--with-devices-arm=cinevista、--enable-fdt=internal。本实验用 TCG，使用系统工具链、Ninja、pkg-config、GLib、pixman 和 QEMU 对应的 dtc、keycodemapdb、softfloat、testfloat。构建目标为 ninja qemu-system-arm。机型选项为 sony-a6000,wifi=off，四个 vCPU，关闭默认设备与网络。

锁文件里的二进制指纹对应本次验证过的 macOS 构建；其他平台重新编译会产生不同指纹，须独立核对来源和以上四个执行位置。公开源码不含 Sony 内核、休眠快照和已编译的 QEMU。直抵原生窗口、可回滚安装和历史 APK 复现的其余验收条件见[完整模拟器的目标和构建条件](../EMULATOR_BUILD.md)。
