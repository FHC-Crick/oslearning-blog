# 独立式可执行程序

一切的开始。创建一个不依赖标准库的Rust程序，以后再把它改造为内核。

## 初见Rust

我们用cargo新开一个项目 `oslearning` 文件夹，来放下项目里面用到的东西。它会自动给我们生成一个最简单的Hello world示例。我们直接 `cargo run` 就会输出Hello world!来。

```bash
cargo new oslearning
cd oslearning
cargo run
```

```
    Creating binary (application) `oslearning` package
note: see more `Cargo.toml` keys and their definitions at https://doc.rust-lang.org/cargo/reference/manifest.html
   Compiling oslearning v0.1.0 (/home/fhc-crick/Code/rust/oslearning)
    Finished `dev` profile [unoptimized + debuginfo] target(s) in 0.08s
     Running `target/debug/oslearning`
Hello, world!
```

让我们看看cargo生成的项目里都有什么：

```bash
$ tree
.
├── Cargo.lock
├── Cargo.toml
├── src
│   └── main.rs
└── target

```

* `Cargo.toml`：这是cargo用来描述项目信息的文件。
* `Cargo.lock`：由cargo自动生成，这个我们暂时不理会。
* `src/`：代码目录。
* `target/`：编译与构建目录。

看看源代码里面有什么：

```rust
// in src/main.rs
fn main() {
    println!("Hello, world!");
}
```

嗯，非常简单，就一个输出Hello world而已。这里的 `println!` 后面有个感叹号 `!`，说明它不是一个简单的函数。在Rust里，这个叫做“宏规则”。待会我们会简单介绍它，这里可以暂时把它理解为一个输出的函数。

## 改造为独立可执行程序

### 移除标准库依赖

我们接下来要写的是一个OS内核。这就像写嵌入式裸机代码一样——我们需要移除代码对标准库的依赖，因为我们不能在裸机环境下写依赖操作系统特性的代码。

如何创建一个独立可执行程序在 [Writing an OS in Rust](https://os.phil-opp.com/zh-CN/freestanding-rust-binary/) 里面已经说的很清楚了，这里就简单叙述一下。

首先我们需要 `#![no_std]` 、 `#![no_main]` 和一个panic handler：

```rust
// in src/main.rs
#![no_std]
#![no_main]

fn main() {
    println!("Hello, world!");
}

#[panic_handler]
fn panic_handler(_info: &core::panic::PanicInfo) -> ! {
    loop {}
}
```

现在还不能编译，一编译马上报错。主要是两个原因：

* `println!` 需要依赖OS环境：它需要将字符串写到标准输出 `stdout` 文件里面。但我们马上要写裸机内核，连“文件”的概念都没有：）
* 在默认 `panic` 时，Rust会自动收集函数的调用栈信息以便我们调试（也就是栈展开，stack unwinding）。但栈展开需要依赖标准库，我们也应该将其移除。

在Cargo.toml中，加入这些东西，使得在panic时直接终止程序，而不是unwind。

同时我们新增了一个 `[[bin]]` 字段来禁用test和bench，这样 `rust-analyzer` 扩展就不会对裸机程序显示恼人的错误提示。

```toml
[profile.dev]
panic = "abort"

[profile.release]
panic = "abort"

[[bin]]
name = "oslearning"
test = false
bench = false
```

我们现在 cargo build 看看，结果它出现了一堆链接器错误：

```text
Compiling oslearning v0.1.0 (/home/fhc-crick/Code/rust/oslearning)
error: linking with `cc` failed: exit status: 1
 |
 = note:  "cc" "-m64" "<2 object files omitted>" "-Wl,--as-needed" "-Wl,-Bstatic" "<sysroot>/lib/rustlib/x86_64-unknown-linux-gnu/lib/{libcore-*,libcompiler_builtins-*}.rlib" "-L" "/home/fhc-crick/Code/rust/oslearning/target/debug/build/oslearning/88c556095f9f95e5/out/rustcqB1Jpa/raw-dylibs" "-Wl,-Bdynamic" "-B<sysroot>/lib/rustlib/x86_64-unknown-linux-gnu/bin/gcc-ld" "-fuse-ld=lld" "-Wl,--eh-frame-hdr" "-Wl,-z,noexecstack" "-L" "<sysroot>/lib/rustlib/x86_64-unknown-linux-gnu/lib" "-o" "/home/fhc-crick/Code/rust/oslearning/target/debug/build/oslearning/88c556095f9f95e5/out/oslearning" "-Wl,--gc-sections" "-pie" "-Wl,-z,relro,-z,now" "-nodefaultlibs"
 = note: some arguments are omitted. use `--verbose` to show all linker arguments
 = note: rust-lld: error: undefined symbol: main
         >>> referenced by /usr/lib/gcc/x86_64-pc-linux-gnu/16/../../../../lib/Scrt1.o:(_start)
         
         rust-lld: error: undefined symbol: __libc_start_main
         >>> referenced by /usr/lib/gcc/x86_64-pc-linux-gnu/16/../../../../lib/Scrt1.o:(_start)
         collect2: error: ld returned 1 exit status
         

error: could not compile `oslearning` (bin "oslearning") due to 1 previous error
```

嗯？怎么还有libc的事情。这说明我们虽然移除了标准库，但是程序还是会和OS底层的标准C库连接。

到了裸机以后可是没有libc的，因此我们也要把它移除。

### 移除libc的链接

接下来移除标准库的链接。为什么编译器会自动链接标准库呢，这是因为我们目前正在Linux操作系统环境下，cargo默认会编译出符合Linux环境的可执行程序——然后它就 会自己去找系统底层的运行环境，然后链接它。

解决这件事情很简单，我们只需要把我们的编译目标改成 `x86_64-unknown-none` 即可。新建 `.cargo/config.toml`，并填入以下内容：

```toml
[build]
target = "x86_64-unknown-none"
```

再 cargo build 一次，它报了两个警告：

* 一个说 `main()` 函数未被使用；
* 另一个说链接器找不到一个叫做 `_start` 的符号。

```
warning: function `main` is never used
 --> src/main.rs:4:4
  |
4 | fn main() {
  |    ^^^^
  |
  = note: `#[warn(dead_code)]` (part of `#[warn(unused)]`) on by default

warning: linker stderr: rust-lld: cannot find entry symbol _start; not setting start address
 |
 = note: `#[warn(linker_messages)]` on by default

warning: `oslearning` (bin "oslearning") generated 2 warnings
    Finished `dev` profile [unoptimized + debuginfo] target(s) in 0.00s

```

`_start` 是编译器约定的可执行程序入口点，它负责进行一系列初始化操作，最后调用Rust的`main`函数。

它一般是由libc的C运行时库提供的；但我们已经把libc的链接给移除了。因此我们手动将入口点改为 `_start`，就可以消除这个警告：

```rust
// src/main.rs
#![no_std]
#![no_main]

#[unsafe(no_mangle)]
pub extern "C" fn _start() {
    // println!("Hello, world!");
}

#[panic_handler]
fn panic_handler(_info: &core::panic::PanicInfo) -> ! {
    loop {}
}
```

这里禁用了一个叫做名称重整（name mangle）的特性，如果不禁用它，编译器在可执行程序层面就会生成一个乱七八糟的函数名，而不是我们期望的 `_start` 。

同时我们显式声明了 `extern "C"`，这是为了让它编译出符合C语言ABI的函数。实际上Rust是有自己的ABI的（虽然它不太稳定）。为了让我们的独立式程序能够与Linux对接，我们需要用C语言的方式来指定入口点。

同时我们把 `println!` 禁用了，因为我们的裸机程序甚至都不知道怎么输出字符。等有了字符输出的功能以后，我们以后会把它找回来的。

现在 `cargo build` 应该不报警告了：

```
   Compiling oslearning v0.1.0 (/home/fhc-crick/Code/rust/oslearning)
    Finished `dev` profile [unoptimized + debuginfo] target(s) in 0.04s
```

但当我们兴冲冲地尝试 `cargo run` 运行它的时候，程序以一个不太优雅的方式退出了……

```
    Finished `dev` profile [unoptimized + debuginfo] target(s) in 0.00s
     Running `target/x86_64-unknown-none/debug/oslearning`
[1]    188226 segmentation fault (core dumped)  cargo run
```

### 让程序优雅地退出

为什么我们的程序会段错误呢，因为我们现在的 `_start` 实际上是个空壳，程序跑完了以后没有libc进行各种善后工作，然后它就开始乱跑，最后跑飞了。

对于有OS的环境下，这一般会造成程序访问了不该访问的内存地址，所以就会段错误；如果在裸机上，它八成会造成一系列处理器异常，然后就陷入了无限的重启循环。

但现在我们只是独立程序，还没到裸机上，我们可以用Linux的系统调用让程序正常退出。

首先我们实现一个通过内联汇编调用x86\_64系统调用的接口，根据x86\_64的ABI提供需要的参数：

* 系统调用号存放在 `rax` 寄存器；
* 系统调用支持6个参数，分别位于 `rdi, rsi, rdx, r10, r8, r9` ；
* 返回值存储在 `rax` 寄存器中。因为系统调用可能产生负数的错误码，所以返回值是 `isize` 。

这里有个坑，系统调用可能会破坏 `rcx` 和 `r11` 两个寄存器，因此我们使用 `lateout` 参数来保护这两个寄存器。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/main.rs
use core::arch::asm;

pub fn syscall(nr_syscall: usize, args: [usize; 6]) -> isize {
    let ret: isize;
    unsafe {
        asm!(
            "syscall",
            inlateout("rax") nr_syscall as isize => ret,
            in("rdi") args[0],
            in("rsi") args[1],
            in("rdx") args[2],
            in("r10") args[3],
            in("r8") args[4],
            in("r9") args[5],
            lateout("rcx") _,
            lateout("r11") _,
            options(nostack),
        );
    }
    ret
}
```

{% endcode %}

最后在主函数（不对，应该叫做 `_start` 了：）中，调用Linux的60号调用 `sys_exit(status)` 让它正常退出：

```rust
// src/main.rs
#[unsafe(no_mangle)]
pub extern "C" fn _start() -> ! {
    // Call sys_exit to exit normally.
    syscall(60, [0; 6]);
    loop {}
}
```

再 `cargo run` 一次，它应该能够正常退出了。

## 找回 `println!`

`no_std` 环境搭建完成，接下来我们让它实现输出 Hello world 了！

### 通用`print`框架

首先我们新开一个模块 `print`，涉及到打印的东西以及 `print!`、`println!` 宏都在那里定义：

```rust
// src/main.rs
mod print;
```

在这里搭建一个通用的 `Printer` 框架，同时定义两个输出宏。我们只需要修改 `Printer::write_byte` 这个输出字节的函数，就可以用这个框架调用输出宏了：）

为了节省时间，这里就不详细叙述这段代码的原理了，拿去直接复制即可。如果想了解具体原理，可以参考[这个链接](https://os.phil-opp.com/zh-CN/vga-text-mode/#println-hong)。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/print.rs
pub struct Printer;

impl Printer {
    fn write_byte(&mut self, byte: u8) {
        // TODO
    }
}

impl core::fmt::Write for Printer {
    fn write_str(&mut self, s: &str) -> core::fmt::Result {
        for byte in s.bytes() {
            self.write_byte(byte);
        }
        Ok(())
    }
}

#[macro_export]
macro_rules! print {
    ($($arg:tt)*) => {{
        use core::fmt::Write;
        let _ = $crate::print::Printer.write_fmt(format_args!($($arg)*));
    }};
}

#[macro_export]
macro_rules! println {
    () => ($crate::print!("\r\n"));
    ($($arg:tt)*) => ($crate::print!("{}\r\n", format_args!($($arg)*)));
}
```

{% endcode %}

### 将独立可执行代码接入`print`框架

为了演示这框架怎么用，我们用系统调用直接输出一个字节看看：

```rust
// src/print.rs
use core::ptr::addr_of;
impl Printer {
    fn write_byte(&mut self, byte: u8) {
        crate::syscall(
            1, /* sys_write */
            [
                1,                       /* fd: stdout */
                addr_of!(byte) as usize, /* buffer pointer */
                1,                       /* length */
                0,                       /* unused */
                0,
                0,
            ],
        );
    }
}
```

然后新增一个调用语句看看：

```rust
// src/main.rs
#[unsafe(no_mangle)]
pub extern "C" fn _start() -> ! {
    println!("Hello world is back!");
    // Call sys_exit to exit normally.
    syscall(60, [0; 6]);
    loop {}
}
```

cargo run，结果又段错误了：

```
[1]    202189 segmentation fault (core dumped)  cargo run
```

### 修复又一个段错误

问了AI大人一通后，发现我们的可执行文件实际上是一个位置无关程序（Position-Independent Executable）：

{% code expandable="true" lineNumbers="true" %}

```text
$ readelf -h target/x86_64-unknown-none/debug/oslearning
ELF 头：
  Magic：  7f 45 4c 46 02 01 01 00 00 00 00 00 00 00 00 00 
  类别:                              ELF64
  数据:                              2 补码，小端序 (little endian)
  Version:                           1 (current)
  OS/ABI:                            UNIX - System V
  ABI 版本:                          0
  类型:                              DYN (Position-Independent Executable file)
  系统架构:                          Advanced Micro Devices X86-64
  版本:                              0x1
  入口点地址：              0x1bf0
  程序头起点：              64 (bytes into file)
  Start of section headers:          731024 (bytes into file)
  标志：             0x0
  Size of this header:               64 (bytes)
  Size of program headers:           56 (bytes)
  Number of program headers:         8
  Size of section headers:           64 (bytes)
  Number of section headers:         25
  Section header string table index: 23

```

{% endcode %}

位置无关可执行程序（PIE）主要是用于共享库中，起始地址一般都是0。这样，内核就可以在共享库加载的过程中，动态地调整每一个共享库被加载到哪个内存地址，而不用担心加载后库使用的内存地址是否会改变。

但我们不是在写共享库而是在写独立可执行程序啊，这说明我们的程序只是一个编译的半成品，肯定是在链接阶段出了问题。实际上确实是——排查过程这里就不贴了：）

实际上我们的程序发生了这些事情：`println!` 调用了 `core::write::fmt`，它是跨crate引用（`oslearning -> core`），为了保证PIE能够正确运行，它必须要将涉及到 `core` 库的代码进行重定位才能正确的运行。标准库为我们处理了这一切，现在我们的程序没有标准库的支持，瞬间就炸在这里了。

修复方法很简单，我们添加几个链接器参数到 `.cargo/config.toml`，叫它把重定位补齐：

```toml
[target.x86_64-unknown-none]
rustflags = ["-C", "relocation-model=static"]
```

之后再跑一次，应该能够看到 `Hello world is back!` 的输出了。

## 下一步

我们现在有了不依赖标准库的Rust代码了。但它还不能真正在裸机上跑起来（它还依赖系统调用呢）。接下来就是准备让我们的代码在裸机上跑了。但在此之前，我们需要实现将代码加载到裸机上。
