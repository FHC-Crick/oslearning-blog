# 加载内核

上一篇文章中，我们成功地进入了32位保护模式并解除了1MiB的地址访问限制。接下来是BL的最后一步：加载我们真正的OS内核，并进入64位环境。

我们计划把内核加载到物理地址 `0x100000` 开头的地方，正好是1MiB的偏移量。那么问题来了，怎么加载呢？有童鞋可能会想：照例是使用 `int 0x13` 来加载内核。但是它有几个痛点：

- `int 0x13` 是BIOS中断，它是用16位代码写的；我们早已进入32位模式，16位代码跑不起来了。
- 即使是在16位下加载，我们的内核动辄就有几MiB，16位模式放不下。

因此，我们不采用BIOS中断，而是仿照《操作系统真象还原》的做法，直接读写ATA硬盘端口来进行内核的加载。这部分可以在32位模式下完成。

我们计划：将内核存储在镜像中第5个扇区；并默认内核大小是256个扇区。以后我们有了Rust写的内核，我们会把它传入构建脚本并动态更新 `KERNEL_SECTOR` 常量。

```asm
/* Flat physical address where the Rust image must end up. */
.equ KERNEL_ORIGIN, 0x100000

/* LBA after the MBR (0) and the loader (LOADER_SECTOR_SIZE sectors). */
.equ KERNEL_LBA, 5

/* Sectors occupied by the kernel image. The runner computes it from the
 * actual kernel size and passes it with --defsym, so the two cannot drift
 * and there is no fixed budget to raise. */
.ifndef KERNEL_SECTORS
.equ KERNEL_SECTORS, 256
.endif
```

## 代码总览

我们将现在32位做的事情总结成几个子程序，让每个步骤更加清晰：

- 首先是重载各种段基址。上文提到32位模式下段基址寄存器存的不是 `物理地址>>4` 而是 Selector了。因此我们需要重载各个段寄存器以使其在分段模式下仍正常工作。
- 最后我们通过读ATA通道，实现读一个扇区的函数 `ata_read_sector`，然后利用它循环加载内核的各个扇区；
- 最后跳转到内核！\\(^o^)/

{% code expandable="true" lineNumbers="true" %}

```asm
.code32
code32_entry:
    mov ax, DATA_SEG
    mov ds, ax
    mov es, ax
    mov ss, ax
    mov esp, 0x7c00

    /* Read the kernel straight into its linked physical address.  There is
     * no real-mode staging area, so the image size is bounded by RAM (and
     * the 4GiB direct map), not by the 1MiB real-mode address space. */
    cld
    mov esi, KERNEL_LBA
    mov edi, KERNEL_ORIGIN
    mov ebx, KERNEL_SECTORS
.Lload_sector:
    call ata_read_sector            /* EDI advances by 512 via rep insw */
    inc esi
    dec ebx
    jnz .Lload_sector

    jmp KERNEL_ORIGIN

```

{% endcode %}

## ATA硬盘端口

ATA磁盘（高级技术附件）是一种广泛应用于计算机硬盘的接口标准，最初设计用于连接计算机主板与硬盘驱动器。

我们定义一些常量，以后写驱动用它：

```asm
/* Primary ATA channel (I/O ports 0x1f0-0x1f7), master drive, 28-bit LBA.
 * shortcut: only the primary master is probed; another controller or the
 * slave drive needs a different base port / drive-select bit. */
.equ ATA_DATA, 0x1f0
.equ ATA_DRIVE, 0x1f6
.equ ATA_STATUS, 0x1f7
.equ ATA_CMD_READ, 0x20
.equ ATA_BSY, 0x80
.equ ATA_DRQ, 0x08
.equ ATA_ERR, 0x01
```

## ATA驱动

### 确认总线空闲

首先我们需要确认ATA通道空闲，这可以通过一直轮询 `ATA_STATUS (0x1f7)` 端口实现：

- 第7位为1表示ATA总线忙；
- 第4位为1表示ATA总线已经准备好数据传输。

如果轮询一定次数一直等不到准备好，我们就断定硬盘出现了问题——这时无法加载内核，只能挂起不干了。

{% code expandable="true" lineNumbers="true" %}

```asm
/* Wait until the drive clears BSY.  Times out instead of hanging when no
 * drive answers on the bus. */
ata_wait_busy:
    mov dx, ATA_STATUS
    mov ecx, 0x100000
.Lwait:
    in al, dx
    test al, ATA_BSY
    jz .Ldone
    dec ecx
    jnz .Lwait
    jmp ata_error
.Ldone:
    ret

ata_error:
    mov word ptr [0xB8000], 0x0745  /* 'E': the drive never became ready */
.Lhalt:
    cli
    hlt
    jmp .Lhalt
```

{% endcode %}


### 读取ATA总线

为了通过ATA通道读写硬盘，我们需要做几件事：

- 将待读取的扇区起始地址（LBA）写入 `0x1f3..=0x1f6` 端口中：
	- 首先将 `0x1f6` 端口的高4位设为 `1110`，表示采用LBA模式；
	- 接着往 `0x1f5`、`0x1f4`、`0x1f3` 端口写入LBA端口；
- 向 `0x1f7` 端口发读命令 `0x20`；
- 从 `0x1f0` 端口读取数据。

{% code expandable="true" lineNumbers="true" %}

```asm
/* Read one 512-byte sector from LBA ESI into ES:EDI.  EDI is advanced by
 * 512; ESI and EBX are preserved. */
ata_read_sector:
    call ata_wait_busy

    mov eax, esi
    shr eax, 24
    or al, 0xe0                 /* 1110_xxxx: master, LBA mode, LBA27-24 */
    mov dx, ATA_DRIVE
    out dx, al

    /* Give the drive 400ns to update its status after the drive select. */
    mov dx, ATA_STATUS
    in al, dx
    in al, dx
    in al, dx
    in al, dx

    call ata_wait_busy
    mov dx, 0x1f2
    mov al, 1                   /* one sector per command */
    out dx, al
    mov eax, esi
    mov dx, 0x1f3
    out dx, al                  /* LBA 7-0 */
    mov dx, 0x1f4
    shr eax, 8
    out dx, al                  /* LBA 15-8 */
    mov dx, 0x1f5
    shr eax, 8
    out dx, al                  /* LBA 23-16 */
    mov dx, ATA_STATUS
    mov al, ATA_CMD_READ
    out dx, al

    /* Poll for DRQ; BSY also covers the 400ns after the command. */
    mov ecx, 0x100000
.Lpoll:
    in al, dx
    test al, ATA_BSY
    jnz .Lnext
    test al, ATA_ERR
    jnz ata_error
    test al, ATA_DRQ
    jnz .Lready
.Lnext:
    dec ecx
    jnz .Lpoll
    jmp ata_error
.Lready:
    mov dx, ATA_DATA
    mov ecx, 256                /* 256 words = 512 bytes */
    rep insw
    ret
```

{% endcode %}

## 内核代码

终于处理完内核加载的事情了。最后一件事：就是写一个最简单的内核。我们将内核放在 `src/asm/startup.asm` 下。

它以后就是我们Rust内核的启动代码。但首先它还是在32位模式，它就做一件事：打印 `\(^o^)/` 颜文字到屏幕左上角。

```asm
.section .text, "ax"
.intel_syntax noprefix
.code32
.global _start
_start:
    mov dword ptr [0xb8000], 0x0f5c
    mov dword ptr [0xb8002], 0x0f28
    mov dword ptr [0xb8004], 0x0f5e
    mov dword ptr [0xb8006], 0x0f6f
    mov dword ptr [0xb8008], 0x0f5e
    mov dword ptr [0xb800a], 0x0f29
    mov dword ptr [0xb800c], 0x0f2f
hang:
    jmp hang
```

最后修改我们的Makefile，编译并写入内核到起始扇区：

```makefile
$(BUILD)/$(IMAGE): $(BUILD)/mbr.bin $(BUILD)/bl.bin $(BUILD)/kernel.bin
	@echo "===> Writing MBR, BL & kernel to image file..."
	truncate -s 1M $(BUILD)/$(IMAGE)
	dd if=$(BUILD)/mbr.bin of=$(BUILD)/$(IMAGE) bs=512 count=1 conv=notrunc
	dd if=$(BUILD)/bl.bin of=$(BUILD)/$(IMAGE)  bs=512 count=1 seek=1 conv=notrunc
	dd if=$(BUILD)/kernel.bin of=$(BUILD)/$(IMAGE)  bs=512 count=256 seek=5 conv=notrunc

$(BUILD)/kernel.o: $(ASM_SRC)/startup.asm | $(BUILD)
	@echo "===> Building Startup kernel..."
	$(AS) --64 -mx86-used-note=no -o $@ $<

$(BUILD)/kernel.bin: $(BUILD)/kernel.o
	@echo "===> Linking Startup kernel..."
	$(LD) --oformat binary -e _start -Ttext=0x100000 -o $@ $<
```

最后一步！ `make run`。预期结果：屏幕左上角显示一个 `\(^o^)/`：

![](assets/cpt1_go_to_64bit_mode/file-20261211233710434.png)