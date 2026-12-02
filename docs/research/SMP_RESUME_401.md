# 4.01 原内核恢复四核，进入存储驱动

在机背操作台点击「从原厂休眠快照启动」。本机使用 voxivoid 的四核 Cortex-A5 板型。4.01 原内核从以前卡住的地址转换清理函数返回，依次唤醒另外三个核心。进入存储驱动后遇到可重复的硬件访问异常。Android 桌面、APK 安装和重启后的图标同步仍待验证。[机背操作台](http://127.0.0.1:8765/) · [完整模拟器的构建条件](../EMULATOR_BUILD.md)

## 两次从机背启动的读数

| 客体观测值 | 第一次 | 第二次 |
|---|---:|---:|
| 清理的 4 KiB 页数 | 560,897 | 560,897 |
| 原函数入口到返回，按客体 1 MHz 看门狗计数换算 | 396.127 ms | 376.541 ms |
| 进入后续设备恢复函数时的计数 | 449,332 | 428,681 |
| 在线掩码，原快照 → 本次运行 | 0x1 → 0xF | 0x1 → 0xF |
| 这次新写入上线消息的核心 | 1、2、3 | 1、2、3 |
| 存储异常指令地址 | 0x3f019cb0 | 0x3f019cb0 |

清理从 0x3f002000 到 0xc7f03000。先核对入口参数、最终游标、保存的调用方、栈和实际返回，再计算页数。核心在线要求同时读到掩码变化和三条原内核新写入的上线消息。计时受主机负载和调试观测影响，较慢的实验曾只恢复到 CPU1 就触发原厂 500.5 ms 看门狗。

## 为什么社区模型能往前走

- QEMU 的软件地址转换表在插入映射时记录哪些表有内容。补丁 0003 在原有锁内读取这份记录，然后只对有内容的表执行原有清理。每次跨核广播、每个目标核心和跳转缓存的清理均保留。自写 ARM 测试轮流将一个数据地址映射到两个物理页。每种配置有 16 次换页、四核合计 68 次实际读数。基线与新构建在单线程和多线程模式下分别通过。[固定 QEMU 源码](https://github.com/qemu/qemu/blob/f8b2f64e2336a28bf0d50b6ef8a7d8c013e9bcf3/accel/tcg/cputlb.c)
- 四个客体核心共用一个宿主执行线程。上游轮转周期为 100 ms。这个专用构建将宿主轮转改为 1 ms，使正在等待另一个核心的客体有更多机会交接。该值是宿主调度参数。真机 Cortex-A5 时序仍需实测。原客体计时器、比较值及异常处理照常执行。[上游调度实现](https://github.com/qemu/qemu/blob/f8b2f64e2336a28bf0d50b6ef8a7d8c013e9bcf3/accel/tcg/tcg-accel-ops-rr.c)
- A6000 板型会写入该机的 NAND 几何和 BOSS 已就绪标志，还带有邮箱代答。新的暖启动配置关闭这些行为。4.01 快照在物理地址 0x8041f008 保存了原内核给 NAND 控制器配置字 0x202a0 写的值 0x0014013b。只为这四字节提供存储并在启动前核对读数，同时检查 BOSS 邮箱初始状态为零。对照实验移除整个寄存器区后，内核在 cxd90014_nandc_setconfig 首次访问该字时立即产生外部异常。[A6000 板型](https://github.com/voxivoid/a6000-qemu/blob/62cf3bc5dcb77cfe5ce34605a1ed883fe9ae3887/qemu-overlay/hw/arm/sony_a6000.c) · [Sony A7R II 开源发布页](https://oss.sony.net/Products/Linux/DI/ILCE-7RM2.html)

## 现在缺的硬件行为

四核上线后，客体进入 dpm_resume_noirq。gpio、hwtimer、fusb_otg、dmac、ldec、lld 分别写出恢复开始和结束，接着 mumindrv 写出开始。正常控制台在第一次数据异常入口停下。单独让原异常处理函数运行，它报告的指令为 boss_hw_nandc_execute_reset+0x58，虚拟故障地址为 0xc2840410。与 4.01 原 lld.ko 核对，这条指令向 NAND 控制器偏移 0x410 写 0x2000。两次控制台读到的异常返回寄存器均指向同一条指令。A6000 原驱动可作同代对照，具体基址与调用点取自 4.01。

下一段应接入已验证的状态清除、控制器复位及读回行为，再确认原驱动究竟等哪次中断或邮箱回复。这个停点发生在控制器复位过程中，尚未证明本次已启动 BOSS、完成媒体读写或挂载原生 /data。它也无法解释真机历史黑屏的原因。

## 复用 GitHub 的哪些项目

| 项目 | 在 A7R II 工程中的用途及本次核对 |
|---|---|
| [voxivoid/a6000-qemu](https://github.com/voxivoid/a6000-qemu/tree/62cf3bc5dcb77cfe5ce34605a1ed883fe9ae3887) | 暖启动实际执行的四核机器模型。HLE 关闭、存储寄存器读回、核心上线及首个异常均由本机 4.01 核对。 |
| [ma1co/qemu](https://github.com/ma1co/qemu/tree/1909382c0d3533051cead7fde70ca8e84807ee14) 与 [OpenMemories-CI](https://github.com/ma1co/OpenMemories-CI) | 现有冷启动板型和更新系统参考链。A7R II 专用 fork 的公开列表本轮返回 404，历史固定提交仍能通过上游 Git 对象读取。[4.01 专用提交](https://github.com/ma1co/OpenMemories-CI/tree/423179bd095abeb3280a43d6848645fce58cfa57) |
| [nicolvus/a6000-fw-decomp](https://github.com/nicolvus/a6000-fw-decomp/tree/a66897042545e0c3e018d1a0ad814b46587b36a7) | 同代真机恢复次序对照。本轮还检查了 WBI 结论和 av-cam 依赖分支，两者相对当前主线的独有提交数均为零。 |
| [chocotan/a7c-qemu](https://github.com/chocotan/a7c-qemu/tree/5e7284e08de486f5279ff4f602fbc69c5ae90edb) | A7C 2.03 的原 MENU 进入、返回和再次进入都有像素对照。A7R II 将在原窗口输出后使用相同的往返验收，核对客体按键和新提交的帧。 |
| [chocotan/a7c2-qemu](https://github.com/chocotan/a7c2-qemu/tree/b3ad9f3bbb001571d0e4669d88a3c931b43af352) | 可参考机背输入、独立虚拟卡和重启后读回。其录像链包含宿主 H.264 编码，无法由此推断 A7R II 原生录像编码器能接收反挤压帧。 |
| [cokeenet/zve10-qemu](https://github.com/cokeenet/zve10-qemu/tree/1ce17f3802aaa736d19ab0fe0d4b6917546baf9d) | 本轮发现相对旧记录新增 1,787 个提交，定向审阅当前 README、A7C II 菜单配方和计数模型说明。可借鉴已提交帧的独立校验；其 CXD90045 窗口实验尚不能证明 4.01 的 Sugilite 完成中断。[显示专题](https://github.com/cokeenet/zve10-qemu/blob/1ce17f3802aaa736d19ab0fe0d4b6917546baf9d/docs/A7C2_QEMU_NATIVE_RECIPE.md) |

每次开始涉及社区模型的开发，可运行 `python3 tools/check_emulator_upstreams.py`。它只读公开提交元数据，每个响应的读取上限为 128 KiB，显示变化的提交和比较链接。有更新时列出差异链接；至少一个来源的当前提交不可核对时，命令返回非零。历史提交可访问与分支当前可访问分开报告。涉及实现的升级要逐项审阅有变化的文件、固定提交，并用目标固件重跑对应阶段。[受跟踪来源和用途](../../config/emulator-upstreams.json)

## 本机复查

```sh
python3 tools/check_cxd_broadcast.py --build timer_build
python3 tools/check_cxd_broadcast.py
python3 tools/community_warm_resume.py
python3 tools/virtual_camera.py --port 8765
```

换页测试需要带 ARM 汇编支持的 clang，不需要 Sony 文件。暖启动使用哈希固定的本地内核、WBI 和 fwtool；还原 1,531 个区段、197,783,552 字节，逐区段读回。旧恢复点使用其原构建和时钟模式独立重放，此轮已复核。源码许可、构建次序和固定指纹见[补丁说明](../../emulator/community-qemu/README.md)与[构建锁](../../config/community-warm.lock.json)。
