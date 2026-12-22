# 计算机的启动过程

了解在传统BIOS下计算机的启动过程，并尝试自己写一个Bootloader。整个x86\_64初探这一章是可选的，只是补充一些背景知识而已：但是了解一下概念还是有帮助的：）


## 从BIOS开始

BIOS（Basic Input/Output System）是计算机上电复位的早期时，内置在计算机固件里面的一段启动代码。（没错，它和嵌入式系统一样也有硬件级的启动代码：）

BIOS负责在启动的早期初始化各种设备（时钟、定时器、串口、VGA显示等）。

总的来说，CPU的启动过程主要就是：

1. CPU上电复位后，程序默认从 `0xffff0` 这个地址开始进入BIOS；


> x86 16位模式下的程序计数器格式是 `cs:ip` ，因为x86采用了分段系统。具体：
>
> * `cs` 是代码段寄存器的基地址 **除以16** ；
> * `ip` 是代码段的偏移量；
> * 因此，CPU将从 `cs << 4 + ip` 处取指令。
>
> 在CPU上电复位后，`cs:ip` 默认被设置为 `0xf000:0xfff0` ，也就是起始地址是 `0xffff0`


2. 在 `0xffff0` 处的内容是一串硬编码的指令 `jmp 0xf000:e05b` ，此时CPU开始跳转进BIOS。
3. BIOS固件的起始地址被硬件连接到 `0xfe05b` 这个地方，BIOS进行一系列初始化流程。
4. 初始化各种设备完成后，BIOS会轮询各个存储设备（块设备）的前512字节，去尝试加载我们的引导程序。这段区域叫作 **主引导记录**（master boot record，MBR）。
5. 找到MBR后，跳转到MBR去。如果找不到，继续找下一个块设备有没有MBR。如果没有的话，CPU只能输出一段错误信息（比如说 `no bootable devices` ）然后挂起不干了。

试试！假如不提供什么参数，直接运行QEMU的话，就可以看到在BIOS阶段因为找不到启动磁盘而报错了。

```bash
qemu-system-x86_64
```

![](assets/cpt1_mbr/file-20261211135821976.png)

## 主引导记录 MBR 与16位模式

为了能让系统跑起来，我们可以尝试搞一个MBR看看：

在早期的x86中，MBR是很小的——只有512字节。BIOS验证是不是MBR的方法很简单——它会去看倒数两个字节是不是 `0x55aa` （大端，也就是 `0x55` 是倒数第二个字节）。

> 对于现在的CPU来说都是小端，此时MBR的魔数就是 `0xaa55` 。

如果找到了MBR的魔数 `0x55aa` ，那么BIOS就会将它加载到固定地址 `0x7c00` 下，然后跳转到那里去执行。

### 极简MBR

试试！搞一个简单的MBR出来，放在 `src/asm/mbr.asm` 里：它什么都不做，就挂在那里。我们需要指定输出的机器码是16位的，因为MBR是在16位模式下运行的（历史原因）。

```asm
.section .text.mbr.entry
.globl _start
.intel_syntax noprefix
.code16
_start:
    jmp _start

/* MBR signature, required by the BIOS at offset 510. */
.org 510
.word 0xaa55
```

最后我们写个Makefile给它编译出可执行映像来：编译出`mbr.bin`，然后创建一个镜像文件，将MBR写入第0个扇区。

{% code expandable="true" lineNumbers="true" %}

```makefile
BUILD = build
IMAGE = loader.img

ASM_SRC = ./src/asm

AS     = $(PREFIX)as
LD     = $(PREFIX)ld
QEMU   = qemu-system-x86_64

ASFLAGS = --32 -mx86-used-note=no
LDFLAGS = -m elf_i386

MBR_ORIGIN = 0x7c00

.PHONY: all run clean

all: $(BUILD)/$(IMAGE)

$(BUILD):
	mkdir -p $(BUILD)

$(BUILD)/mbr.o: $(ASM_SRC)/mbr.asm | $(BUILD)
	@echo "===> Building MBR..."
	$(AS) $(ASFLAGS) -o $@ $<

$(BUILD)/mbr.bin: $(BUILD)/mbr.o
	@echo "===> Linking MBR..."
	$(LD) $(LDFLAGS) --oformat binary -e _start -Ttext=$(MBR_ORIGIN) -o $@ $<

$(BUILD)/$(IMAGE): $(BUILD)/mbr.bin
	@echo "===> Writing MBR to image file..."
	truncate -s 1M $(BUILD)/$(IMAGE)
	dd if=$(BUILD)/mbr.bin of=$(BUILD)/$(IMAGE) bs=512 count=1

run: $(BUILD)/$(IMAGE)
	$(QEMU) -drive format=raw,file=$(BUILD)/$(IMAGE)

clean:
	rm -rf $(BUILD)
```

{% endcode %}

好的！`make run`后，现在它应该挂在 `Booting from Hard Disk` 里，不再提示找不到启动设备了。

对于其他架构的电脑（比如M系列MacBook），记得加交叉编译前缀：`make run PREFIX=x86_64-elf-`

![](assets/cpt1_mbr/file-20261213220119911.png)

## 实现真·Bootloader

我们现在已经有MBR了，接下来就是从我们的磁盘中加载OS内核。但首先我们还得实现一个加载程序（也就是Bootloader，BL，这个简称来自安卓刷机常用的简称：），主要是因为：

* 由于历史原因，CPU上电时默认是16位模式的，我们需要跳转到32位模式；
* 16位模式下可用的内存空间实际上只有1MiB，这对于动辄几MB的内核来说是显然不够的；跳转到32位模式可以解除这个限制。

但是就512字节的MBR未免也太为难人了吧！对于这个问题，现代的BL一般都是采取“两步走”策略：

1. 第一阶段：这段代码存储在MBR中，作用：加载第二阶段几kiB的引导程序。
2. 第二阶段：进入32位模式，解除1MiB内存限制，然后加载几MiB的内核。这就是BL存在的意义。

### BL第一阶段

接下来就开始实现第一阶段的BL。就做一件事：从磁盘中加载到某个可用的内存区域，然后跳转到BL。

为了后面写博客方便，我们直接将BL在MBR的第一阶段就叫MBR，BL都指的是后面二阶段的BL了。

接下来我们定义几个常量：

* `LOADER_SECTOR_BASE` 是BL的起始扇区号（LBA）。可以简单理解为扇区索引。
* `LOADER_SECTOR_SIZE` 是BL的大小。
* `LOADER_SEGMENT:LOADER_OFFSET` 是BL被加载到的地址，我们将会跳转到那里去。

```asm
.intel_syntax noprefix
.code16

/* LBA sector that holds the first byte of the bootloader (LBA 0 is this MBR). */
.equ LOADER_SECTOR_BASE, 1

/* Number of 512-byte sectors occupied by the bootloader. */
.equ LOADER_SECTOR_SIZE, 4

/* Where the bootloader is loaded: right after the MBR. */
.equ LOADER_SEGMENT, 0x0000
.equ LOADER_OFFSET, 0x7e00
```

首先我们修改启动代码，初始化各种段寄存器：

```asm
_start:
    cli
    xor ax, ax
    mov ds, ax
    mov es, ax
    mov ss, ax
    mov sp, 0x7c00              /* stack grows down below the MBR */
    sti
    
    /* ... */
```

我们将各种段寄存器都初始化为0，在16位分段意义下，我们可以直接访问 `[0, 0x10000)` 以内的地址。

此外还启用了中断，因为我们要依赖BIOS中断读取磁盘。

BIOS会将启动磁盘号写入 `dl` 寄存器，在中断中它可能会被修改。因此我们先把它保存到一个安全的地方：

```asm
_start:
    cli
    xor ax, ax
    mov ds, ax
    mov es, ax
    mov ss, ax
    mov sp, 0x7c00              /* stack grows down below the MBR */
    sti
    
    mov byte ptr [boot_drive], dl   /* the BIOS passes the boot drive in DL */
    
    // ...
    
boot_drive:
    .byte 0
```

为了读取磁盘，我们使用 `0x13` 号BIOS中断。它的参数如下：

* `ah` ：存放功能码： `0x42` 表示扩展读扇区；
* `dl` ：存放待读的驱动器号；
* `si` ：存放一个叫做磁盘地址包（DAP）的数据结构，BIOS中断会按它读取磁盘并加载到指定位置。

{% code expandable="true" lineNumbers="true" %}

```asm
_start:
    /* setup segment and save boot drive... */
    
    /* Read the bootloader into LOADER_SEGMENT:LOADER_OFFSET. */
    mov si, offset dap
    mov dl, byte ptr [boot_drive]
    mov ax, 0x4200              /* AH=0x42: extended read, AL=0 */
    int 0x13
    
    /* ... */
    
    .balign 4
/* Disk address packet for INT 13h AH=0x42. */
dap:
    .byte 16                    /* packet size */
    .byte 0                     /* reserved */
    .word LOADER_SECTOR_SIZE    /* number of sectors to read */
    .word LOADER_OFFSET         /* destination offset */
    .word LOADER_SEGMENT        /* destination segment */
    .quad LOADER_SECTOR_BASE    /* starting LBA */
```

{% endcode %}

BIOS中断可能会修改我们的数据段。因此我们还原回来。

中断会根据加载结果设置进位标志 `cf` ，这个标志位在 `eflags` 寄存器里面。用51单片机的话来说——这个寄存器就相当于程序状态字 `psw` ，存放各种表征指令运行结果的标志位，以供程序判别用。

当调用完毕时，若 `cf` 位为0，代表执行成功；1表示执行失败了。此时我们在显示器输出一段信息，防止失败了我们都不知道：

{% code expandable="true" lineNumbers="true" %}

```asm
_start:
    /* setup segment, save boot drive and int 0x13... */
    
    /* The BIOS may clobber the segment registers; restore them. MOV keeps
       the flags, so the carry from INT 13h is still valid below. */
    mov ax, 0
    mov ds, ax
    mov es, ax

    jc disk_error
    
    /* ... */
    
disk_error:
    mov si, offset error_msg
1:
    lodsb
    test al, al
    jz 2f
    mov ah, 0x0e                /* teletype output */
    xor bx, bx                  /* page 0 */
    int 0x10
    jmp 1b
2:
    cli
    hlt
    jmp 2b

error_msg:
    .asciz "Disk read error"
```

{% endcode %}

最后一步：带着我们的启动磁盘跳转到BL：

```asm
_start:
    /* ... */
    /* Pass the boot drive on and transfer control to the bootloader. */
    mov dl, byte ptr [boot_drive]
    jmp LOADER_SEGMENT:LOADER_OFFSET
```

最后！最后！最后！别忘了签名：

```asm
/* MBR signature, required by the BIOS at offset 510. */
.org 510
.word 0xaa55
```
### BL第二阶段

进入BL的世界！我们新开一个 `src/asm/bl.asm` 文件来存BL二阶段的代码。

这段代码的作用：在屏幕左上角显示一个白底黑字的 `BL` ：

{% code expandable="true" lineNumbers="true" %}

```asm
.intel_syntax noprefix
.code16

.equ VIDEO_SEGMENT, 0xb800   /* VGA text mode frame buffer */
.equ ATTRIBUTE, 0x70         /* background 7 (white), foreground 0 (black) */

/* Address at which the MBR loads this image. The Makefile reads this value
   and passes it to the linker as the text address. */
.equ BL_ORIGIN, 0x7e00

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

### Makefile

最后我们把BL的构建也加入到Makefile里去。我们使用 `dd` 命令将BL写入镜像文件的第1个扇区。

```makefile
$(BUILD)/$(IMAGE): $(BUILD)/mbr.bin $(BUILD)/bl.bin
	@echo "===> Writing MBR & BL to image file..."
	truncate -s 1M $(BUILD)/$(IMAGE)
	dd if=$(BUILD)/mbr.bin of=$(BUILD)/$(IMAGE) bs=512 count=1 conv=notrunc
	dd if=$(BUILD)/bl.bin of=$(BUILD)/$(IMAGE)  bs=512 count=1 seek=1 conv=notrunc

$(BUILD)/bl.o: $(ASM_SRC)/bl.asm | $(BUILD)
	@echo "===> Building Bootloader..."
	$(AS) $(ASFLAGS) -o $@ $<

$(BUILD)/bl.bin: $(BUILD)/bl.o
	@echo "===> Linking Bootloader..."
	$(LD) $(LDFLAGS) --oformat binary -e bl_entry -Ttext=$(BL_ORIGIN) -o $@ $<
```

## 试试自己写的BL

大功告成！ `make run` 运行它！预期结果：`BL` 两个字显示在屏幕上。


用M系列MacBook的童鞋们记得加前缀：

```bash
make run PREFIX=x86_64-elf-
```

![](assets/cpt1_mbr/file-20261211135948618.png)
