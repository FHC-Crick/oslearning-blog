# 完善Bootloader

上篇文章实现了Bootloader一阶段：加载二阶段BL。接下来实现二阶段BL：跳转到32位模式。

我们已经实现通过MBR将BL加载到内存里面并运行了。接下来让我们进入32位模式。

为什么x86的32位模式也叫做保护模式呢，《操作系统真象还原》告诉我们：因为它在16位实模式的基础上，实现了：

* 基于内存分段的内存保护：通过全局描述符表（GDT）等数据结构实现各个内存段的隔离；
* 特权级机制：提供了Ring0-Ring3四个特权级，能够通过特权级决定对应的程序是否能够访问特定内存、执行特定指令等。
* …………

## 16位模式下的内存分段

在16位模式下，内存分段实际上就是通过 **基址+偏移量** 的方式访问内存。比如说：

* 寄存器 `cs` 用于指定代码段基址；
* `ds` 指定数据段基址；此外还有 `es`，`fs`，`gs` 寄存器可供使用；
* `ss` 指定栈段基址。

比如说，我们现在的 `bl.asm` 中，打印 `BL` 两个字符的流程是这样的：

* 我们定义了一个 `VIDEO_SEGMENT` 地址，并把它放到寄存器 `es` 中；
* 使用一个 `xor` 指令将 `di` 清零；
* 将 `cx` 设为 `80*25` ，对应的VGA显存的大小；
* `stosw` 用于将 `ax` 寄存器存入 `es:di` 对应的地址。实际上访问的物理地址是 `es<<4+di` 。
* `rep stosw` 用于重复执行 `stosw` ，重复次数由 `cx` 决定。

因此，这段代码实际上做了两件事：

* 将内存的首地址设为 `0xb800:0000` ，然后使用一个循环 `stosw` 清屏；
* 最后将两个白底黑字字符 `BL` 用 `stosw` 写到开头。

{% code expandable="true" lineNumbers="true" %}

```asm
.intel_syntax noprefix
.code16

.equ VIDEO_SEGMENT, 0xb800   /* VGA text mode frame buffer */
.equ ATTRIBUTE, 0x70         /* background 7 (white), foreground 0 (black) */

.section .text
.globl bl_entry

bl_entry:
    cld
    call print_banner
    jmp halt

print_banner:
    mov ax, VIDEO_SEGMENT
    mov es, ax

    /* Clear the text screen with blank cells. */
    xor di, di
    mov cx, 80 * 25
    mov ax, 0x0720           /* space, light grey on black */
    rep stosw

    /* Draw "BL" in the top-left corner. */
    xor di, di
    mov ax, (ATTRIBUTE << 8) | 0x42    /* 'B' */
    stosw
    mov ax, (ATTRIBUTE << 8) | 0x4c    /* 'L' */
    stosw

halt:
    cli
    hlt
    jmp halt

```

{% endcode %}

## 内存分段下的保护

当代码在16位运行时，可谓是指哪打哪——我们想访问内存就访问什么内存。这就相当于走钢丝，稍有闪失就会破坏掉内存的数据，甚至影响整个计算机运行了。

为了解决这个问题，在保护模式下引入了内存分段保护机制。它是通过一个叫做全局描述符表（GDT）的数据结构实现的。

### 全局描述符表 GDT

全局描述符表（GDT）是一个存储着段描述符的数组，~~所以它为什么不叫全局段描述符表呢（~~

每一个段描述符包含：段的首地址、段的大小，以及这个段的访问权限等字段。具体而言，它大概长这样：

段描述符中定义了段基址 `base` 和段界限 `size` ，也就是段的首地址和段的大小。这个大小可以根据G位的不同设置单位是页帧还是字节。每个段的范围大致是一个左闭右开区间：

`[base, base + (size + 1) * if G==1 { 4kiB } else { 1 } )`

每个标志位的作用：如下表

<table data-search="false"><thead><tr><th width="109">标志</th><th>功能</th></tr></thead><tbody><tr><td>G</td><td>表示段的界限粒度（也就是单位大小）。如果G=1，表示段界限粒度为4kiB（也就是一个页帧的大小）；G=0表示段界限粒度1字节。</td></tr><tr><td>S</td><td>表示段是否为系统段。如果S=1，表示该段为非系统段（数据段）；S=0表示系统段。</td></tr><tr><td>Type</td><td>描述段的类型（如下表）。</td></tr><tr><td>DPL</td><td>表示该段所属的特权级（Ring0-3）。</td></tr><tr><td>P</td><td>表示该段是否存在于内存中。P=1表示位于内存。</td></tr><tr><td>AVL</td><td>表示该段是否对用户可见。</td></tr><tr><td>L</td><td>表示该段是否64位代码段。若L=1则属于64位。</td></tr><tr><td>D/B</td><td>它用来指示有效地址（段内偏移量）地址以及操作数的大小。这是用于兼容16位模式的。</td></tr></tbody></table>

<figure><img src="assets/cpt1_bootloader/segment-descriptor-format.png" alt=""><figcaption><p>32位段描述符格式。来自：《操作系统真象还原》</p></figcaption></figure>

<figure><img src="assets/cpt1_bootloader/segment-descriptor-type.png" alt=""><figcaption><p>32位段描述符 <code>type</code> 字段表示的类型。来自：《操作系统真象还原》</p></figcaption></figure>


> 注意！64位模式下的段描述符和32位模式下的是不同的：<https://os.phil-opp.com/entering-longmode/#the-global-descriptor-table>


### GDT Selector

在开启了32位模式以后，CPU的寻址方式不再是通过 `段基址<<4+偏移量` 的方式了，因为引入了GDT以后，CPU是通过一个叫做选择子（Selector）的结构来判断访问是否是合法的。

在32位模式下，段寄存器存放的不再是段的基址，而是一个Selector，它的结构如下：

<table><thead><tr><th width="82.5">bit</th><th width="101.5">名称</th><th>用途</th></tr></thead><tbody><tr><td>0-1</td><td>RPL</td><td>表示Selector请求者所在的特权级（Ring0-3）。</td></tr><tr><td>2</td><td>TI</td><td>描述段描述符位于GDT（TI=0）还是LDT（TI=1）。这里我们先不管它，设为0即可。</td></tr><tr><td>3-15</td><td>GDT index</td><td>请求段描述符在GDT中的索引。</td></tr></tbody></table>

简单来说，CPU在32位模式下，段基址寄存器 `cs` 、 `ds` 里存放的不再是段基址而是Selector了。在进行内存访问的同时，CPU会根据GDT里面的记载判断是否合法，不合法就会抛出异常。比如说：

* 尝试将指向一个代码段描述符的Selector加入 `ds` 寄存器；
* 尝试将指向数据段的Selector放入 `cs` 寄存器；
* 尝试访问不在数据段 `ds` 内的内存地址（数据段的范围是记载在 `ds` 对应的GDT条目里面的）；
* …………

有了Selector后，CPU会自动去取对应的段基址，在根据给定的偏移量访问内存了。

## 进入32位模式

基础知识准备完毕。接下来终于可以开始准备进入32位模式了。具体而言，我们要做三件事：

* 打开A20地址线，解除1MiB地址访问限制（历史原因）；
* 设置一个可用的GDT并加载之；
* 启用32位模式并跳转到32位代码。

现在我们的16位模式BL的启动代码是这样，每一个子程序都完成一件事：

```asm
.section .text
.globl bl_entry
.equ CODE_SEG, 0x08          /* GDT selector: flat 32-bit code */

bl_entry:
    cld
    call print_banner
    call enable_a20
    call setup_gdt
    call enable_32bit_mode

    /* Far jump into the 32-bit code segment; nothing returns here.
       Hand-encoded because GAS intel syntax has no immediate far-jump form. */
    .byte 0x66, 0xea            /* ljmp dword ptr CODE_SEG:code32_entry */
    .long code32_entry
    .word CODE_SEG
```

### 打开A20地址线

这一步的目的是解除16位模式下1MiB内存访问限制。

{% hint style="info" %}
**为什么会有这限制呢**

我们知道16位模式下，地址的访问是 `cs:ip` 格式（其实访问内存空间也是这样，这里就以指令举例了）。实际访问的地址是 `cs << 4 + ip`（`<<` 表示左移位运算）。

在16位模式下，寄存器的大小是16位，因此最多可以访问 `0xffff << 4 + 0xffff`，也就是 `0x10ffef`。但是在早期的机器下（如8086单片机），，地址线只有20位，因此最高位的 `1` 会被截断（相当于地址对 1MiB 取模）。这种机制叫作Wrap-around。

随着CPU的发展，地址线的长度也越来越长。但为了兼容旧时代的处理器考虑，后面的CPU在键盘控制器中增加了一个A20-Gate，它用于标示第20位地址线（A20）的有效性。

* 在以前的单片机（8086）中，如果A20-Gate关，将采用Wrap-around机制；
* 后面的80286、80386中，如果A20-Gate关，则访问地址时A20默认硬件连接到0。

由此可见这个历史包袱会导致我们无法正常访问高位内存——我们需要把A20Gate打开以解除这个限制。
{% endhint %}


这一步很简单：将位于 `0x92` 的系统控制端口中的第1位置位即可。但是在老的不能再老的机子上没有这个端口，此时就要使用键盘控制器去开A20了。[你甚至现在还能找到吐槽这个设计的博文（笑）](https://www.cnblogs.com/ThousandPine/p/18451835)

```asm
/* shortcut: fast A20 via port 0x92; boards that lack it need the KBC method */
enable_a20:
    in al, 0x92                 /* system control port A */
    or al, 2                    /* A20 gate on */
    and al, 0xfe                /* bit 0 is a CPU reset, keep it clear */
    out 0x92, al
    ret
```

### 设置并加载GDT

这一步的目的就是设置32位模式下可用的GDT。我们根据预定义的格式提供好GDT。每个条目可以根据上面的叙述推算出来。其中：

* GDT的第一个条目必须为0（x86\_64规定的）；
* 接着我们定义了一个内核的代码段（Ring0）和一个内核的数据段；
* 最后再提供一个GDT表的长度和指向GDT的指针。然后用 `lgdt` 指令加载它。

为了以后写代码、以及内存管理的方便，我们在GDT中设置了代码段和数据段的基址为 `0` 、界限是 `0xfffff`、粒度是 4kiB。这样，我们的代码段和数据段的范围是

`[0, 0 + (0xfffff+1) * 4kiB) = [0, 0x1_0000_0000)`

也就是整个32位可寻址的空间都归内核所有。

```asm
setup_gdt:
    lgdt [gdt_ptr]
    ret

.balign 8
gdt:
    .quad 0                     /* null descriptor */
gdt_code:                       /* base 0, limit 4 GiB, 32-bit code, ring 0 */
    .word 0xffff, 0
    .byte 0, 0x9a, 0xcf, 0
gdt_data:                       /* base 0, limit 4 GiB, 32-bit data, ring 0 */
    .word 0xffff, 0
    .byte 0, 0x92, 0xcf, 0
gdt_end:
gdt_ptr:
    .word gdt_end - gdt - 1
    .long gdt
```

### 打开保护模式开关并跳转到32位代码

倒数第二步：打开 `pe(cr0.0)` ，启动保护模式开关：

```asm
enable_32bit_mode:
    cli
    mov eax, cr0
    or al, 1                    /* CR0.PE: enter protected mode */
    mov cr0, eax
    ret
```

最后一步！跳转到32位代码入口。这里实际上用二进制手搓了一个长跳转指令，因为GNU as没有 `ljmp dword CODE_SELECTOR:OFFSET` 这种类型的指令（Nasm有的）。

{% hint style="info" %}
有人可能会问，为什么不能直接继续执行下去，而是需要跳转指令呢。这是因为现代的CPU架构一般都采用了流水线形式——上一条指令还在执行的时候，下一条指令可能就已经存放到CPU缓存里面了。

我们在跳转到32位代码之前的那一刻，CPU还在按16位的方式翻译指令，那样肯定会出问题的。长跳转会导致CPU预取指缓存失效——这样就能达到刷新取指缓存，正确执行接下来32位指令的目的。
{% endhint %}

在远跳转时，我们指定代码段的Selector为 `0x08` （GDT Index=1，TI=0，RPL=0），正好指向我们的内核代码段描述符。

```asm
.section .text
.globl bl_entry
.equ CODE_SEG, 0x08          /* GDT selector: flat 32-bit code */

bl_entry:
    /* ... */

    /* Far jump into the 32-bit code segment; nothing returns here.
       Hand-encoded because GAS intel syntax has no immediate far-jump form. */
    .byte 0x66, 0xea            /* ljmp dword ptr CODE_SEG:code32_entry */
    .long code32_entry
    .word CODE_SEG
```

## 32位模式入口

终于来到32位的世界了！照例，我们在屏幕上输出点东西看看：

* 我们为 `es` 指定了一个内核数据段的Selector `0x10` （GDT Index=2，TI=0，RPL=0），正好指向我们的内核数据段描述符。
* 照例：`stosw` 写入VGA Buffer。

预期结果：屏幕上原来 `BL` 的位置显示 `32` 。

```asm
.equ DATA_SEG, 0x10          /* GDT selector: flat 32-bit data */
.code32
code32_entry:
    mov ax, DATA_SEG
    mov es, ax
    call print_banner_32
    cli
    hlt
    jmp code32_entry

/* Overwrite the "BL" print_banner already drew at the top-left corner. */
print_banner_32:
    mov edi, VIDEO_SEGMENT << 4
    mov ax, (ATTRIBUTE << 8) | 0x33    /* '3' */
    stosw
    mov ax, (ATTRIBUTE << 8) | 0x32    /* '2' */
    stosw
    ret
```

![](assets/cpt1_bootloader/image-3.png)