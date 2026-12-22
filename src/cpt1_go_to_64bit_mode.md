# 进入64位模式

启动旅程的倒数第二站。因为我们用Rust写的是64位的内核，我们还得想个办法跳转到64位模式。这里将会涉及到大量体系结构相关的知识，所以会很折磨：（

但是黎明就在眼前了：）

进入64位模式该做的事情，下面的链接已经说得很清楚了：总的而言我们要做几件事：

[Entering Long Mode | Writing an OS in Rust (First Edition)os.phil-opp.com](https://os.phil-opp.com/entering-longmode/)

- ~~确认CPU支持长模式~~ （这里假定内核将会在支持长模式的CPU上运行，为了偷懒这里就没做：）
- 设置一个初步的分页
- 设置一个初步的全局描述符表
- 启动64位代码支持，并进入64位代码

## 代码总览

我们照例给出代码总览，每一个子函数都是我们进入64位该做的事情：

- 我们接下来要调用一大堆子函数，因此我们设置一个64kiB大小的内核栈给内核用。
- 然后设置栈指针为内核栈顶（这个符号将在链接器脚本里提供）；
- 随后还是照例 `print banner`；但这里多了一个 `32` 后缀，表示它是32位模式下的输出函数。
- 最后：上面的三步走：设置分页、GDT以及启动并进入64位。

{% code expandable="true" lineNumbers="true" %}

```asm
.section .boot.text, "ax"
.intel_syntax noprefix
.code32
.global _start
_start:
    cli
    cld
    mov esp, offset stack_phys_top

    call clear_screen
    call print_banner_32  
    call setup_paging         /* TODO */
    call enable_64bit_mode    /* TODO */

    /* A 32-bit far jump cannot encode a 64-bit offset, so land in the low
     * trampoline, which jumps into the high-half entry. */
    .byte 0xEA
    .long long_mode_trampoline
    .word 0x08

/* Clear the 80x25 text buffer so only the banner remains. */
clear_screen:
    mov edi, 0xB8000
    mov eax, 0x0F200F20            /* two blank cells, white on black */
    mov ecx, (80 * 25 * 2) >> 2
    rep stosd
    ret

/* Banner line 1, straight to VGA text memory at 0xB8000. */
print_banner_32:
    mov dword ptr [0xb8000], 0x0f5c    /* '\' */
    mov dword ptr [0xb8002], 0x0f28    /* '(' */
    mov dword ptr [0xb8004], 0x0f5e    /* '^' */
    mov dword ptr [0xb8006], 0x0f6f    /* 'o' */
    mov dword ptr [0xb8008], 0x0f5e    /* '^' */
    mov dword ptr [0xb800a], 0x0f29    /* ')' */
    mov dword ptr [0xb800c], 0x0f2f    /* '/' */
    ret
    
.section .kstack, "aw", @nobits
.align 16
    .skip 65536

.section .note.GNU-stack, "", @progbits
```

{% endcode %}

## 设置初步分页

本来不想现在就讲分页的事情的，但可惜的是开启分页是进入64位的强制要求（笑）

简单来说，内存分页和内存分段一样也是用于保护内存的手段。它主要提供了以下功能：

- 将虚拟地址（也就是程序看到的地址）与真正的物理地址分隔开，这样内核在加载各种用户程序时，不用担心各个程序所用的地址打架的问题（这个有了分页以后也许更好理解）。
- 与内存分段一样，支持为每个虚拟地址范围赋访问权限：读/写/执行/用户可见等。

内存分页控制的是一个物理页帧（大小为4kiB、2MiB甚至更多）。它可以有效地减缓内存分段带来的碎片问题，这里等到我们准备实现内存管理的时候再来更多地详述它。

这段代码做了几件事：

- 将物理地址 `0-1GiB` 原样映射（恒等映射）到虚拟地址 `0-1GiB` 处，接下来它有用的；
- 将物理地址 `0-4GiB` 映射到虚拟地址 `0-4GiB + 0xFFFF_8000_0000_0000` 处；
- 留出一个 `4kiB` 的未映射虚拟地址空间，接下来映射`64kiB`的栈。

那个未映射的地址空间叫作保护页（Guard Page），当出现栈溢出的情况时，栈顶指针会指向一个未映射的虚拟地址，从而会引发异常。我们将会利用它捕获内核栈溢出。

{% code expandable="true" lineNumbers="true" %}

```asm
setup_paging:
    /* Zero all four pages (BSS is not zeroed by the bootloader). */
    mov edi, offset pml4
    xor eax, eax
    mov ecx, (4 * 4096) >> 2
    rep stosd

    /* PML4[0] = direct-map PDPT, giving the 32-bit trampoline an identity
     * map. long_mode_entry drops this entry before running Rust. */
    mov eax, offset pdpt_direct
    or eax, 0x3                    /* present | writable */
    mov dword ptr [pml4], eax
    mov dword ptr [pml4 + 4], 0

    /* PML4[256] = direct-map PDPT: HIGH_BASE + physical 0..4GiB. */
    mov eax, offset pdpt_direct
    or eax, 0x3
    mov dword ptr [pml4 + 256 * 8], eax
    mov dword ptr [pml4 + 256 * 8 + 4], 0

    xor ecx, ecx
.Lmap_direct:
    mov eax, ecx
    shl eax, 30
    or eax, 0x83
    mov dword ptr [pdpt_direct + ecx * 8], eax
    mov dword ptr [pdpt_direct + ecx * 8 + 4], 0
    inc ecx
    cmp ecx, 4
    jb .Lmap_direct

    /* PDPT_direct[4] covers the 1GiB right after the direct map.  Its
     * first 2MiB is described by a PD whose first entry points at the
     * stack PT. */
    mov eax, offset pd_stack
    or eax, 0x3
    mov dword ptr [pdpt_direct + 4 * 8], eax
    mov dword ptr [pdpt_direct + 4 * 8 + 4], 0

    mov eax, offset pt_stack
    or eax, 0x3
    mov dword ptr [pd_stack], eax
    mov dword ptr [pd_stack + 4], 0

    /* PTE 0 stays zero: the guard page.  The stack body starts at PTE 1. */
    lea edx, [stack_phys_bottom]
    lea ebp, [stack_phys_top]      /* keep EBX (boot info address) intact */
    mov ecx, 1
.Lmap_stack:
    mov eax, edx
    or eax, 0x3
    mov dword ptr [pt_stack + ecx * 8], eax
    mov dword ptr [pt_stack + ecx * 8 + 4], 0
    add edx, 4096
    inc ecx
    cmp edx, ebp
    jb .Lmap_stack
    ret
```

{% endcode %}

## 设置GDT

接下来我们为内核设置一个GDT表。现在我们的内核中：
- 进入32位模式要搞GDT；
- 进入64位也要搞GDT；
- 等以后处理中断还要再搞一个GDT；
怎么越来越晕了呢（笑）。

照例：我们仿照32位时的做法，定义一个GDT，里面的段描述符是：
- 一个空的描述符（依旧x86_64要求）；
- 一个内核代码段描述符；
- 一个内核数据段描述符。

照例：可访问特权级 Ring0、段基址 `0`、界限 `0xfffff`、粒度 `G=1`，可寻址空间 `[0, 0x1_0000_0000)`。

{% code expandable="true" lineNumbers="true" %}

```asm
.section .boot.data, "aw"
.align 8
gdt:
    .quad 0
    .quad 0x00AF9A000000FFFF       /* 64-bit code, DPL0 */
    .quad 0x00CF92000000FFFF       /* flat data, DPL0 */
gdt_end:
boot_gdtr:
    .word gdt_end - gdt - 1
    .long gdt
    
/* Four page-table pages, contiguous and page aligned. */
.section .boot.bss, "aw", @nobits
.align 4096
pml4:
    .skip 4096
pdpt_direct:
    .skip 4096
pd_stack:
    .skip 4096
pt_stack:
    .skip 4096
```

{% endcode %}

加载GDT就一句话的事情：

```asm
	lgdt [boot_gdtr]
```

## 向着64位冲刺

最后就剩下一些CPU方面的事情了：这些东西是处理器规定的，它就是这样（笑）

- 打开一个叫做 `PAE` 的位，这个位在 `cr4` 寄存器里面；
- 置位 `EFER.LME` 位，这个位启动64位长模式的开关；
- 将 `cr3` 寄存器设置为根页表的物理地址；
- 设置 `cr0` 寄存器的各种标志位，其中包括启动分页机制等等。

{% code expandable="true" lineNumbers="true" %}

```asm
/* Load the GDT, enable PAE and LME, point CR3 at the PML4 and set CR0.PG.
 * Returns in 32-bit compatibility mode; the far jump in _start then
 * activates 64-bit mode. */
enable_64bit_mode:
    /* GDTR base is the physical address: .boot.data lives at 1MiB. */
    lgdt [boot_gdtr]

    mov eax, cr4
    or eax, 0x20                   /* PAE: required for long mode */
    mov cr4, eax

    mov ecx, 0xC0000080            /* EFER */
    rdmsr
    or eax, 0x100                  /* LME: long mode enable */
    wrmsr

    mov eax, offset pml4
    mov cr3, eax

    /* Setting PG turns LME into LMA; PE is already set by the loader. */
    mov eax, cr0
    or eax, 0x80000001             /* PG | PE */
    mov cr0, eax
    ret
```

{% endcode %}

最后跳转到64位的入口！依旧手搓汇编，因为GNU as没有对应汇编指令助记符。

```asm
_start:
    /* ...... */

    /* A 32-bit far jump cannot encode a 64-bit offset, so land in the low
     * trampoline, which jumps into the high-half entry. */
    .byte 0xEA
    .long long_mode_trampoline
    .word 0x08
```

## 进入64位的世界！

我们终于处理完了一切！终于可以跑64位代码了。但先别急着高兴，我们还有一个问题呢：

我们的内核在64位以后已经进入了虚拟地址的世界，但CPU还按物理地址取指令。因为我们有恒等映射，所以不会出问题，但这会打乱我们的内存布局。

为了让我们真正地看见CPU确实进入了虚拟空间，我们需要跳转到虚拟空间去：），然后接下来把那个恒等映射给撤掉。

现在64位代码做两件事：

- 将栈指针 `rsp` 设为虚拟地址的栈空间；
- 将GDT的地址指向对应虚拟地址空间（不这么干的话，以后处理中断会出问题的）。
- 把起始身份映射撤掉；
- 照例：`\(^o^)/` Banner。

{% code expandable="true" lineNumbers="true" %}

```asm
.code64
long_mode_trampoline:
    /* movabs rax, long_mode_entry: the direct-map address does not fit a
     * sign-extended 32-bit immediate. */
    .byte 0x48, 0xb8
    .quad long_mode_entry
    jmp rax

.section .text, "ax"
long_mode_entry:
    /* Switch to the guarded stack before the transient identity map goes
     * away; the low physical stack below would no longer be mapped. */
    mov rsp, qword ptr [rip + stack_top_virt_ptr]

    /* The 32-bit path loaded GDTR with the GDT's physical base, which is
     * only reachable through the identity map.  Point it at the direct-map
     * alias: interrupt delivery re-reads the GDT through that base. */
    lgdt [rip + gdtr64]

    /* Drop the temporary identity map.  Only the trampoline used it. */
    call drop_temp_identities_map
    call print_banner_64
    
halt:
    hlt
    jmp halt
    
/* The 64-bit entry cannot load stack_top_virt as an immediate because it
 * does not fit in a sign-extended 32-bit move; read it from memory. */
.align 8
stack_top_virt_ptr:
    .quad stack_top_virt
    
/* Long-mode GDTR: same GDT descriptors, base moved to the direct-map alias
 * that survives dropping the identity map.  The literal must match
 * HIGH_BASE in linker.ld. */
.align 8
gdtr64:
    .word gdt_end - gdt - 1
    .quad gdt + 0xFFFF800000000000
```

{% endcode %}

{% code expandable="true" lineNumbers="true" %}

```asm
/* Drop the trampoline identity map.  The store goes through the direct-map
 * alias, which stays mapped; reloading CR3 flushes stale TLB entries for the
 * low addresses. */
drop_temp_identities_map:
    lea rcx, [pml4]
    mov rax, 0xFFFF800000000000
    add rax, rcx
    mov qword ptr [rax], 0
    mov rax, cr3
    mov cr3, rax
    ret

/* Banner line 2 is 160 bytes past 0xB8000.  The identity map is gone, so
 * write through the direct-map alias. */
print_banner_64:
    mov rdx, 0xFFFF8000000B80A0
    mov rax, 0x0F6F0F5E0F280F5C    /* '\', '(', '^', 'o' */
    mov qword ptr [rdx], rax
    mov rax, 0x0F200F2F0F290F5E    /* '^', ')', '/', ' ' */
    mov qword ptr [rdx + 8], rax
    ret
```

{% endcode %}

试试！ `make run`！预期结果：显示两个 `\(^o^)/` Banner：一个32位打印的，一个64位打印的。

![](assets/cpt1_go_to_64bit_mode/file-20261212004632007.png)




## 让代码开口说话

我们的启动代码刚刚设置好内核环境，但我们怎么知道确实设置好了呢？我们不妨让它输出点调试信息看看。

同时为了方便AI Agent分析我们的内核，初始化串口以允许内核直接向终端发送字符串。

以前上嵌入式的时候，我们知道有个UART串行口，用它能够简易地机器和机器之间通信。正好x86\_64的CPU就自带一个在 `0x3f8` 端口。不妨就用它来“说话”吧：）

以下是一些可能会用到的寄存器，可能会有帮助：

| IO/Mem base Offset | 寄存器名 | 寄存器功能   |
| ------------------ | ---- | ------- |
| +0                 | THR  | 发送数据寄存器 |
| +0                 | RBR  | 接收数据寄存器 |
| +5                 | LSR  | 线路状态寄存器 |

### 串口初始化

话不多说，直接上代码。这段代码其实就做了一件事：

将UART COM初始化为115200波特率，8数据位，1位停止位，无奇偶校验。同时禁用了UART的中断（我们打算只输出而不通过它输入）。

x86\_64的UART模型是UART16550的。以下的代码都是往对应的端口写控制字，这里就不一一介绍了。


> 复制代码的时候记得把它复制到 `.code64` 的后面。


{% code expandable="true" lineNumbers="true" %}

```asm
/* UART16550 Base IO port of COM1. */
.equ COM1_BASE, 0x3f8

/* Initialize COM1: 115200 baud, 8 data bits, no parity, 1 stop bit. */
serial_init:
    mov dx, COM1_BASE + 1          /* IER */
    xor al, al
    out dx, al                     /* disable all UART interrupts */

    mov dx, COM1_BASE + 3          /* LCR */
    mov al, 0x80
    out dx, al                     /* DLAB = 1 (access divisor latches) */

    mov dx, COM1_BASE              /* DLL */
    mov al, 1
    out dx, al                     /* divisor = 1 -> 115200 baud */

    mov dx, COM1_BASE + 1          /* DLM */
    xor al, al
    out dx, al

    mov dx, COM1_BASE + 3          /* LCR */
    mov al, 0x03
    out dx, al                     /* 8N1, DLAB = 0 */

    mov dx, COM1_BASE + 2          /* FCR */
    mov al, 0xC7
    out dx, al                     /* enable + clear FIFOs, 14-byte trigger */

    mov dx, COM1_BASE + 4          /* MCR */
    mov al, 0x0B
    out dx, al                     /* DTR | RTS | OUT2 */
    ret
```

{% endcode %}

### 串口写字符

要通过串口输出，直接放入到缓冲区（`THR, BASE+0`）即可。

为了确保所有字节都能够正常发送，我们需要等上一个字节发送完毕在发送下一个，才能保证数据完整。这里是读取了线路状态寄存器 `LSR (BASE+5)` 的输出缓冲区为空的标志位（`LSR.5`）以确保缓冲区为空，这时就可以发送下一个字节了。

```asm
/* Write the character in AL. */
serial_putc:
    mov ah, al
.Lwait_thr:
    mov dx, COM1_BASE + 5          /* LSR */
    in al, dx
    test al, 0x20                  /* THR empty? */
    jz .Lwait_thr

    mov dx, COM1_BASE              /* THR */
    mov al, ah
    out dx, al
    ret
```

### 串口写字符串

为了输出信息方便，我们基于串口写单个字符实现写字符串：

```asm
/* Write the NUL-terminated string at RSI. */
serial_puts:
    push rbx
    mov rbx, rsi
.Lnext:
    mov al, [rbx]
    test al, al
    jz .Ldone
    call serial_putc
    inc rbx
    jmp .Lnext
.Ldone:
    pop rbx
    ret
```

### 输出字符串

有了串口初始化和输出以后，就可以输出字符串了！

```asm
_start:
    /* [...] */
    call serial_init
    lea rsi, [rip + some_msg]
    call serial_puts
    /* halt... */
    
.section .rodata
some_msg:
    .asciz "Hello world from serial!\r\n"

```

搞定！`make run`！但在此之前，记得修改QEMU的参数，让它使用串口：

```makefile
run: $(BUILD)/$(IMAGE)
	$(QEMU) -drive format=raw,file=$(BUILD)/$(IMAGE) -serial mon:stdio
```

它应该在中断里面输出类似于 `Hello world from serial!` 的信息：

![](assets/cpt1_go_to_64bit_mode/file-20261212010038291.png)