# 获取系统内存容量

内存管理与动态内存分配是编程中常见的需求。接下来我们就给内核添加动态内存分配支持。有了它，我们就可以使用Rust里面的各种动态内存数据结构，以及为未来的进程创建、磁盘驱动、文件系统……做好准备。

神说：“做内存管理，首先要有内存”。于是我们得想个办法知道系统有多少内存来。

## BIOS中断获取内存

幸运的是BIOS早已为我们完成了这一切——我们只需要使用 `0x15` 号中断的 `0xE820` 子功能即可。

又要写汇编了，还是请AI大人来吧（笑）

### 内存布局信息格式

BIOS中断返回的内存布局是一个结构体，每一个字段的意义如下：

| Type  | Name             | Description     |
| ----- | ---------------- | --------------- |
| `u32` | `base_addr_low`  | 内存地址的低32位。      |
| `u32` | `base_addr_high` | 内存地址的高32位。      |
| `u32` | `length_low`     | 内存长度的低位（单位：字节）。 |
| `u32` | `length_high`    | 内存长度的高位。        |
| `u32` | `type`           | 内存类型。           |

其中 `type` 的意义如下：

| Type              | Value         | Description                       |
| ----------------- | ------------- | --------------------------------- |
| `Usable`          | `1`           | 表示该内存区域可被OS内核自由使用。                |
| `Reserved`        | `2`           | 该内存为保留区域，OS不该动它。                  |
| `AcpiReclaimable` | `3`           | 这段区域是给ACPI（高级电源管理模块）用的；但OS可以把它拿走。 |
| `AcpiReserved`    | `4`           | ACPI保留区域。                         |
| `BadMap`          | `5`           | 脏内存区域——OS不应该用它。                   |
| `EndOfMap`        | `0xffff_ffff` | 表示内存信息区域到此结束。                     |



### 修改Bootloader，以支持启动信息

我们把视线转回我们的Bootloader `src/asm/bl.asm`。因为BIOS中断要在16位模式下运行的，所以我们要在进入32位之前把内存信息拿走。

首先我们开一块区域来存我们的启动信息区域，这地方不仅是内存信息，以后其他信息也都放在这里。

```asm
.equ BOOT_INFO_SIZE, 2048

/* Boot information area reserved for the kernel.  It sits after the loader
 * text; the loader writes every byte the kernel later reads. */
.section .bss
.balign 16
boot_info:
    .skip BOOT_INFO_SIZE
```

接下来就是通过调用BIOS中断获取系统内存容量了。这里我不会细讲这段汇编代码，实现细节可以参考我的[最小源码仓](https://github.com/FHC-Crick/oslearning-minimal-rust-kernel)：）

这段代码主要做了几件事：

- 将我们预定义的启动信息区域清零；
- 逐个调用 `int 0x15`，查询一段内存信息，然后复制到我们的启动信息区域；
- 直到遇到所有内存区域的结束。

我们的启动信息格式目前是这样：我们将启动信息分成一个头和负载（Payload）部分：

| Type    | Name           | Description                |
| ------- | -------------- | -------------------------- |
| `u16`   | `payload_len`  | 启动信息的有效字节数。                |
| `u8`    | `mem_info_len` | 内存布局的条目数。                  |
| `u8`    | `reserved`     | 保留                         |
| `&[u8]` | `payload`      | 有效字节（负载）。目前它只存BIOS给我们的内存布局 |

{% code expandable="true" lineNumbers="true" %}

```asm
query_memory:
    xor ax, ax
    mov ds, ax
    mov es, ax

    /* Clear the area so unused bytes and short (20-byte) records come out
       zero-filled. */
    mov di, offset boot_info
    mov cx, BOOT_INFO_SIZE
    xor al, al
    rep stosb

    xor ebx, ebx                    /* continuation value: 0 starts the walk */
.Le820_next:
    cmp byte ptr [boot_info + 2], E820_MAX_ENTRIES
    jae .Le820_done

    movzx ax, byte ptr [boot_info + 2]
    imul ax, ax, E820_ENTRY_SIZE
    mov di, offset boot_info + BOOT_INFO_HEADER
    add di, ax                      /* ES:DI = next free entry */

    mov eax, 0xe820
    mov edx, 0x534d4150             /* 'SMAP' */
    mov ecx, E820_ENTRY_SIZE
    int 0x15

    /* Save the results before touching the segments again. */
    pushf
    push eax
    push ebx
    xor ax, ax
    mov ds, ax
    mov es, ax
    pop ebx
    pop eax
    popf

    jc .Le820_done                  /* CF: end of map or unsupported */
    cmp eax, 0x534d4150             /* EAX must echo 'SMAP' on success */
    jne .Le820_done

    inc byte ptr [boot_info + 2]
    test ebx, ebx
    jnz .Le820_next

.Le820_done:
    /* Payload length = header + one record per valid entry. */
    movzx ax, byte ptr [boot_info + 2]
    imul ax, ax, E820_ENTRY_SIZE
    add ax, BOOT_INFO_HEADER
    mov word ptr [boot_info], ax
    ret
```

{% endcode %}

为了让内核知道我们的启动信息放哪里，我们用 `ebx` 寄存器存下启动信息区域的首地址，并带着它跳转到内核：

```asm
.code32
code32_entry:
    /* Setup segment and load kernel... */

    /* Hand the boot info physical address to the kernel in EBX. */
    mov ebx, offset boot_info
    jmp KERNEL_ORIGIN
```

最后我们进入内核以后，我们所有的调用都不能动 `ebx` 这个寄存器了（启动代码保证了这一点）。

最后，我们需要修改 `main` 函数的签名，以接收我们的启动信息首地址：

```asm
long_mode_entry:
    /* Drop ID-mapping, init serial and print hello world... */

    /* Pass the boot info physical address (still in EBX) to main(). */
    mov edi, ebx
    call main

    /* Reaching this point means Rust returned normally. */
    lea rsi, [rip + return_from_rust_msg]
    call serial_puts
halt:
    hlt
    jmp halt
```

最后在Rust中用一个 `Once` 锁接住它并保存下来：

```rust
use spin::Once;
use x86_64::PhysAddr;
pub static BOOT_INFO_PHYS: Once<PhysAddr> = Once::new();

#[unsafe(no_mangle)]
pub extern "C" fn main(boot_info_phys: u64) {
    BOOT_INFO_PHYS.call_once(|| PhysAddr::new(boot_info_phys));
    // init and main loop...
}
```

## 启动信息模块

为了存储各种启动信息相关的操作，我们在源代码目录开一个 `bootinfo` 模块：

```rust
// src/main.rs
mod bootinfo;
```

### 定义内存区域

接下来我们定义一个描述内存布局的字段的结构，它是对照BIOS给我们的内存布局来的：

我们为它实现了 `Debug` 特性，这样我们就能将内存布局转换为字符串并输出出去。

```rust
// src/bootinfo.rs
#[repr(C)]
pub struct MemoryRegion {
    start: u64,
    size: u64,
    typ: MemoryRegionType,
}

impl core::fmt::Debug for MemoryRegion {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        write!(
            f,
            "MemoryRegion [{:#x}, {:#x}), type {:?}",
            self.start,
            self.start + self.size,
            self.typ
        )
    }
}
```

其中还定义了每一个内存区域的类型。这里我们为它导出（`derive`，也就是自动生成）了 `Debug` 和 `Eq` 特性，因为我们后面的代码要查询某个内存段是不是特定的类型的。

反正我用到的就这两个，不知道其他的有没有意义（）

{% code expandable="true" lineNumbers="true" %}

```rust
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u32)]
pub enum MemoryRegionType {
    Usable = 1,
    Reserved,
    AcpiReclaimable,
    AcpiReserved,
    BadMap,
    #[allow(dead_code)]
    Unknown(u32),
    EndOfMap = 0xFFFF_FFFF,
}

impl MemoryRegionType {
    pub fn from_u32(v: u32) -> Self {
        match v {
            1 => MemoryRegionType::Usable,
            2 => MemoryRegionType::Reserved,
            3 => MemoryRegionType::AcpiReclaimable,
            4 => MemoryRegionType::AcpiReserved,
            5 => MemoryRegionType::BadMap,
            0xFFFF_FFFF => MemoryRegionType::EndOfMap,
            _ => MemoryRegionType::Unknown(v),
        }
    }
}
```

{% endcode %}

### 初始化内存区域

接下来开始读取我们存在内存中的内存信息吧！首先我们先实现一个把任意一段起始地址内存区域强制转换为内存布局tag的函数：

显然它是不安全的，因为我们需要保证 `base` 首地址确实是指向一个合法的内存信息。

注意这里必须是 `core::ptr::read_unaligned` 而不是强转成裸指针然后再 `read_volatile()`，因为我们的内存可能是不对齐的，读不对齐的数据就会……panic了：）。

```rust
impl MemoryRegion {
	/// SAFETY: The `base` address should actually points to valid memory information.
    pub unsafe fn from_raw_unchecked(base: VirtAddr) -> Self {
        let ptr = base.as_u64() as *const u64;
        unsafe {
            Self {
                start: core::ptr::read_unaligned(ptr),
                size: core::ptr::read_unaligned(ptr.add(1)),
                typ: MemoryRegionType::from_u32(
                    core::ptr::read_unaligned(ptr.add(2) as *const u32),
                ),
            }
        }
    }
}
```

为了以后实现方便，我们把它包装成一个安全的接口：如果指向的不是一个合法的内存区域，直接返回 `None`。

```rust
impl MemoryRegion {
    pub fn from_raw(base: VirtAddr) -> Option<Self> {
        let ret = unsafe { MemoryRegion::from_raw_unchecked(base) };
        match ret.typ {
            MemoryRegionType::Unknown(_) => None,
            _ => Some(ret),
        }
    }
}
```

### 遍历所有内存信息

为了方便地遍历所有内存信息，我们可以使用迭代器（Iterator）。这样，我们就可以用 `for` 循环遍历每个内存信息了。

我们为我们的内存信息区域创建一个迭代器：

{% code expandable="true" lineNumbers="true" %}

```rust
pub struct MemoryRegionIterator {
    current: VirtAddr,
}

impl MemoryRegionIterator {
    pub fn new(base: VirtAddr) -> Self {
        Self { current: base }
    }
}

impl Iterator for MemoryRegionIterator {
    type Item = MemoryRegion;

    fn next(&mut self) -> Option<Self::Item> {
        let current_tag = MemoryRegion::from_raw(self.current);
        match current_tag {
            Some(tag) => {
                self.current += core::mem::size_of::<MemoryRegion>() as u64;
                if tag.typ == MemoryRegionType::EndOfMap {
                    None
                } else {
                    Some(tag)
                }
            }
            None => None,
        }
    }
}

```

{% endcode %}

## 试试读取内存信息

万事俱备只欠东风。我们新开一个 `mem` 模块，这里我们将存放各种内存管理相关的函数：

```
./src/mem
└── mod.rs
```

我们遍历每个内存区域看看！在这段代码中，我们直接跳转到启动信息的负载区域直接去读内存布局了。

如果以后我们在启动信息里面加了更多的字段，这段代码就要改。其实就是我懒（笑）

{% code expandable="true" lineNumbers="true" %}

```rust
// src/mem/mod.rs
use x86_64::VirtAddr;

use crate::{BOOT_INFO_PHYS, bootinfo::MemoryRegionIterator, println};

/// Physical base of the direct map (`HIGH_BASE` in linker.ld).
pub const DIRECT_MAP_BASE: u64 = 0xFFFF_8000_0000_0000;

pub fn init() {
    parse_mem_info();
}

fn parse_mem_info() {
    // OK to unwrap here -- `BOOT_INFO_PHYS` initialized during startup.
    let bootinfo_base = DIRECT_MAP_BASE + BOOT_INFO_PHYS.get().unwrap().as_u64();
    let first_mmap = VirtAddr::new(bootinfo_base + 4);

    for tag in MemoryRegionIterator::new(first_mmap) {
        println!("{:?}", tag);
    }
}

```

{% endcode %}

在主函数调用它，应该输出类似于这样的结果：可用内存可能随着QEMU配置的不同而变化。

```
Hello world from serial!
Entering `main()` ...
MemoryRegion [0x0, 0x9fc00), type Usable
MemoryRegion [0x9fc00, 0xa0000), type Reserved
MemoryRegion [0xf0000, 0x100000), type Reserved
MemoryRegion [0x100000, 0x1ffe0000), type Usable
MemoryRegion [0x1ffe0000, 0x20000000), type Reserved
MemoryRegion [0xfffc0000, 0x100000000), type Reserved
MemoryRegion [0xfd00000000, 0x10000000000), type Reserved
Hello world is back!
```

