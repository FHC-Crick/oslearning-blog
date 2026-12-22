# Summary

* [克里克的操作系统学习笔记](intro.md)

## 环境配置与 x86_64 初探

* [独立式可执行程序](cpt1_freestanding_exec.md)
* [计算机的启动过程](cpt1_mbr.md)
* [完善Bootloader](cpt1_bootloader.md)
* [加载内核](cpt1_kernel.md)
* [跳转到64位模式](cpt1_go_to_64bit_mode.md)
* [接入Rust代码](cpt1_load_rust_kernel.md)

## 显示与打印

* [VGA 文本显示](cpt2_vga_display.md)
* [x86_64 中断系统](cpt2_interrupt_system.md)
* [妥善处理双重异常](cpt2_double_fault.md)
* [中断与键盘输入](cpt2_keyboard_input.md)

## 内存管理

* [获取系统内存容量](cpt3_memory_info.md)
* [物理页帧分配](cpt3_phys_frame_alloc.md)
* [内核堆与 kmalloc](cpt3_heap_and_kmalloc.md)
* [虚拟内存初探](cpt3_virt_mem.md)
* [虚拟内存池与 vmalloc](cpt3_virt_pool_and_vmalloc.md)

## 多任务

* [创建一个任务以及任务切换](cpt4_task_create_and_switch.md)
* [分时多任务](cpt4_round_robin.md)
* [空闲任务与阻塞延时](cpt4_idle_and_delay.md)
* [让任务能够退出](cpt4_park_and_exit.md)

## 同步与互斥

* [信号量](cpt5_semaphore.md)
* [互斥量 Mutex](cpt5_mutex.md)
* [实现带锁的终端](cpt5_console_with_mutex.md)

## 用户态的进程

* [构造用户空间项目](cpt6_userspace_projects.md)
* [应用加载器](cpt6_app_loader.md)
* [进入用户态](cpt6_enter_user_mode.md)
