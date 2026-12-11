# Summary


[介绍](./intro.md)

- [环境配置与 x86_64 初探]()
    - [独立式可执行程序](./cpt1_freestanding_exec.md)
    - [计算机的启动过程](./cpt1_mbr.md)
    - [完善Bootloader](./cpt1_bootloader.md)
    - [加载内核](./cpt1_kernel.md)
    - [跳转到64位模式](./cpt1_go_to_64bit_mode.md)
    - [接入Rust代码](./cpt1_load_rust_kernel.md)
- [显示与打印]()
    - [VGA 文本显示](./cpt2_vga_display.md)
    - [x86_64 中断系统](./cpt2_interrupt_system.md)
    - [妥善处理双重异常](./cpt2_double_fault.md)
    - [中断与键盘输入](./cpt2_keyboard_input.md)
- [内存管理]()
    - [获取系统内存容量](./cpt3_memory_info.md)