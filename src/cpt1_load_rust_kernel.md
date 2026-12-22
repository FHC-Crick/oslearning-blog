# 加载Rust写的内核

让Rust沉睡了这么多章节，今天是时候唤醒它了！接下来就来跳转到Rust的世界。

## 准备Rust代码

### 去除系统调用

接下来要实现真·裸机内核了。因此我们需要清理 [独立式可执行程序](https://fhc-crick.gitbook.io/ke-li-ke-de-cao-zuo-xi-tong-xue-xi-bi-ji/huan-jing-da-jian-yu-zui-xiao-nei-he/du-li-shi-ke-zhi-xing-cheng-xu.md) 中的所有涉及到系统调用的代码：

```rust
// src/main.rs
#![no_std]
#![no_main]

mod print;

#[unsafe(no_mangle)]
pub extern "C" fn _start() -> ! {
    println!("Hello world is back!");
    loop {}
}

#[panic_handler]
fn panic_handler(info: &core::panic::PanicInfo) -> ! {
    println!("{}", info);
    loop {}
}
```

```rust
// src/print.rs
pub struct Printer;

impl Printer {
    fn write_byte(&mut self, _byte: u8) {
        //TODO
    }
}

// impl core::fmt::Writer, print! and println!...
```

### 让Rust使用串口

我们现在已经没有系统调用了，但我们在启动代码中初始化了串口。因此，我们把串口输出字符的逻辑搬到`Printer`即可。

为了实现方便，我们新开一个`dev`模块，在 mod.rs 里存放与端口相关操作的汇编代码的封装：

{% code expandable="true" lineNumbers="true" %}

```rust
// src/dev/mod.rs
pub unsafe fn inb(port: u16) -> u8 {
    let value: u8;
    unsafe {
        core::arch::asm!(
            "in al, dx",
            out("al") value,
            in("dx") port,
            options(nomem, nostack, preserves_flags)
        );
    }
    value
}

pub unsafe fn outb(port: u16, value: u8) {
    unsafe {
        core::arch::asm!(
            "out dx, al",
            in("dx") port,
            in("al") value,
            options(nomem, nostack, preserves_flags)
        );
    }
}
```

{% endcode %}

随后，我们把启动代码中轮询串口输出缓冲并输出字节的逻辑搬过来：

```rust
pub const COM1_BASE: u16 = 0x3f8;
impl Printer {
    fn write_byte(&mut self, byte: u8) {
        // COM1 is already initialized by startup.asm.  Poll LSR bit 5
        // (transmitter holding register empty) and then write the byte.
        unsafe {
            while (crate::dev::inb(COM1_BASE + 5) & 0x20) == 0 {}
            crate::dev::outb(COM1_BASE, byte);
        }
    }
}
```

## 让启动代码调用Rust

我们现在的启动代码只是初始化并输出一些字符串而已。接下来在启动代码中添加调用Rust入口的逻辑。

现在64位的内核入口做三件事：

* 关闭所有中断并初始化串口；
* 进入Rust的世界！在进入前和返回后都会输出一段提示信息。

```asm
.code64
long_mode_entry:
    /* Drop ID-mapping, print banner, serial init and print hello world */

    /* Announce the Rust entry, then call it. */
    lea rsi, [rip + enter_rust_msg]
    call serial_puts

    call main

    /* Reaching this point means Rust returned normally. */
    lea rsi, [rip + return_from_rust_msg]
    call serial_puts
halt:
    hlt
    jmp halt

```

## 让编译器直接编译出内核

接下来我们重新整理一个新的 `main.rs` 代码，应用我们的启动代码。我们使用 `global_asm!` 宏来引入我们的启动代码。

现在我们的启动代码直接包含在主模块里面，编译Rust的时候会自动包含它。这样就不用再重新用GNU as再编译一次启动代码了。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/main.rs
#![no_std]
#![no_main]

use core::arch::global_asm;

mod print;
mod dev;

global_asm!(include_str!("./asm/startup.asm"));

#[unsafe(no_mangle)]
pub extern "C" fn main() -> ! {
    println!("Hello world is back!");
    loop {}
}

#[panic_handler]
fn panic_handler(info: &core::panic::PanicInfo) -> ! {
    println!("{}", info);
    loop {}
}
```

{% endcode %}

最后修改 `.cargo/config.toml`，将我们的链接器代码提供给编译器：

```toml
[build]
target = "x86_64-unknown-none"

[target.x86_64-unknown-none]
rustflags = ["-C", "relocation-model=static", "-C", "link-arg=-no-pie", "-C", "link-arg=-Tlinker.ld"]
```

最后`cargo build`，就可以得到真正的可执行内核了！

{% code expandable="true" lineNumbers="true" %}

```
$ cargo build
$ readelf -h target/x86_64-unknown-none/debug/oslearning
ELF 头：
  Magic：  7f 45 4c 46 02 01 01 00 00 00 00 00 00 00 00 00 
  类别:                              ELF64
  数据:                              2 补码，小端序 (little endian)
  Version:                           1 (current)
  OS/ABI:                            UNIX - System V
  ABI 版本:                          0
  类型:                              EXEC (可执行文件)
  系统架构:                          Advanced Micro Devices X86-64
  版本:                              0x1
  入口点地址：              0x1002d8
  程序头起点：              64 (bytes into file)
  Start of section headers:          742184 (bytes into file)
  标志：             0x0
  Size of this header:               64 (bytes)
  Size of program headers:           56 (bytes)
  Number of program headers:         7
  Size of section headers:           64 (bytes)
  Number of section headers:         16
  Section header string table index: 14

```

{% endcode %}


{% hint style="success" %}
编译器可能会报这警告：

```
warning: avoid using `.intel_syntax`, Intel syntax is the default
--> src/main.rs:7:25
  |
7 | core::arch::global_asm!(include_str!("asm/startup.asm"));
  |                         ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
  |
  = note: `#[warn(bad_asm_style)]` on by default

```

这是因为GNU as默认采用的是AT\&T语法，Rust的汇编器默认用的是Intel语法。消除这个警告很简单，把启动代码的 `.intel_syntax noprefix` 这句话删掉即可。
{% endhint %}


## 添加cargo runner，运行新的内核

每一次编译、运行都要重新跑一大堆代码，未免也太复杂了。但好在cargo允许我们自定义 `cargo run` 的时候应该跑什么代码。

我们在 `.cargo` 里面新建一个 `runner.sh`，对我们各种打包和运行QEMU操作进行封装。最后记得给脚本赋可执行权限，不然`cargo run`会报错的。

{% code expandable="true" lineNumbers="true" %}

```bash
set -eu
cd "$(dirname "$0")/.."

kernel="$1"
shift

[ -f "$kernel" ] || {
    echo "kernel not found: $kernel" >&2
    exit 1
}

# Sizes/addresses below must agree with LOADER_SECTOR_SIZE in mbr.asm and
# KERNEL_LBA in bl.asm.
loader_sectors=4
kernel_lba=5

# Binutils prefix: x86_64-elf-* cross tools by default, or the native
# as/ld/objcopy on an x86_64 host. Override with PREFIX=<prefix>.
PREFIX=${PREFIX-x86_64-elf-}
command -v "${PREFIX}as" >/dev/null 2>&1 || PREFIX=

mkdir -p build/boot

# Only the .text section goes into each boot stage. Native binutils on an
# x86_64 host also emits a .note.gnu.property (CET) section at 0x8000;
# `objcopy -O binary` would pad the image out to that address and blow the
# MBR/loader sector budget.
"${PREFIX}as" --32 src/asm/mbr.asm -o build/boot/mbr.o
"${PREFIX}ld" -m elf_i386 -Ttext 0x7c00 -e _start \
    -o build/boot/mbr.elf build/boot/mbr.o
"${PREFIX}objcopy" -O binary -j .text build/boot/mbr.elf build/boot/mbr.bin

# The loader gets the kernel's sector count from the actual image size, so
# the two cannot drift and there is no fixed kernel budget to raise.
"${PREFIX}objcopy" -O binary "$kernel" build/boot/kernel.bin
kernel_bytes=$(wc -c < build/boot/kernel.bin | tr -d ' ')
kernel_sectors=$(( (kernel_bytes + 511) / 512 ))
[ "$kernel_sectors" -ge 1 ] || {
    echo "kernel image is empty" >&2
    exit 1
}

"${PREFIX}as" --32 --defsym KERNEL_SECTORS="$kernel_sectors" \
    src/asm/bl.asm -o build/boot/bl.o
"${PREFIX}ld" -m elf_i386 -Ttext 0x7e00 -e bl_entry \
    -o build/boot/bl.elf build/boot/bl.o
"${PREFIX}objcopy" -O binary -j .text build/boot/bl.elf build/boot/bl.bin

# Fail loudly instead of hanging when a stage outgrew its reserved sectors.
fits() {
    size=$(wc -c < "$1" | tr -d ' ')
    [ "$size" -le "$2" ] || {
        echo "$1: $size bytes, exceeds $2-byte budget" >&2
        exit 1
    }
}
fits build/boot/mbr.bin 512
fits build/boot/bl.bin $((loader_sectors * 512))

# Raw image: zero the reserved sectors, then write each stage at its LBA.
img=build/oslearning.img
dd if=/dev/zero of="$img" bs=512 count=$((kernel_lba + kernel_sectors)) 2>/dev/null
dd if=build/boot/mbr.bin of="$img" bs=512 conv=notrunc,sync seek=0 2>/dev/null
dd if=build/boot/bl.bin of="$img" bs=512 conv=notrunc,sync seek=1 2>/dev/null
dd if=build/boot/kernel.bin of="$img" bs=512 conv=notrunc,sync seek="$kernel_lba" 2>/dev/null

exec qemu-system-x86_64 -m 512 -serial mon:stdio -vga std \
    -drive file="$img",format=raw,if=ide "$@"
```

{% endcode %}

最后在 `.cargo/config.toml` 中设置runner：

```toml
[build]
target = "x86_64-unknown-none"


[target.x86_64-unknown-none]
rustflags = ["-C", "relocation-model=static", "-C", "code-model=large", "-C", "link-arg=-no-pie", "-C", "link-arg=-Tlinker.ld"]
# Add a runner to run QEMU directly.
runner = ".cargo/runner.sh"
```


运行QEMU，它应该在控制台输出这段话。这说明我们成功地进入了Rust，然后又成功地回来了！

顺带一提，在VS Code里面点那个主函数上面的Run箭头也会自动启动QEMU了 \\(^o^)/

```
Hello world from serial!
Entering `start_rust_kernel()` ...
Hello world is back!
Entering Rust and return successfully, halting.
```

现在我们就可以用 `cargo build` 自动编译出内核、`cargo run` 自动运行QEMU了。

`Makefile` 已经完成了它的使命，我们可以安全地删除它了。

## 那么下一步是？

我们成功地自己写了个BL，然后从16位一路跳转到32位，最后再跳转到64位，最终进入了Rust的世界！

接下来我们就可以为这内核添砖加瓦了。下一步，不如让我们的内核支持基本的输入输出吧：）