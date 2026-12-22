# 构造用户空间项目

我们已经实现了内核空间的任务和任务同步和互斥机制。但在真正的OS中，大部分的进程（线程）都是由用户编写的——因此我们还得想个办法能够创建用户态的任务，然后再据此实现进程。

我们目前还没有磁盘驱动和文件系统，因此我们采用 [rCore的做法](https://rcore-os.cn/rCore-Tutorial-Book-v3/chapter2/2application.html)，临时将用户态程序预编译进内核中，等我们有了文件系统之后，我们会实现真正地从ELF文件中加载代码。

我们打算新开一个 `oslearning-userspace` crate来存储各种用户态程序。但这次不同——这个crate里面的程序都需要有OS环境（比如说，Linux或者我们自己的内核）。

```bash
cargo new oslearning-userspace
```

然后，我们需要按照 [独立式可执行文件](./cpt1_freestanding_exec.md) 这一文章中的方法，构建出一个至少可用的独立可执行程序出来。

{% hint style="warning" %}
**注意**

本章的代码编译可以跨平台，但是只能在Linux x86\_64上执行。
{% endhint %}

## 用 `cargo` 构建多个二进制文件

`cargo` 实际上是支持编译多个二进制文件的。我们只需要在 `src` 目录下新开一个 `bin` 目录，然后它默认就会去编译 `src/bin/*.rs` 为一系列二进制可执行文件出来。

比如说，我们实现三个独立可执行程序：

- `helloworld`：输出一个 `Hello world`，然后正常退出（就如第一章一样）；
- `fib`：计算斐波那契数列的第 `n` 项，然后正常退出（用于测试代码段和数据段都能正常使用）；
- `segfault`：通过访问非法地址（比如说，空指针解引用）触发一个段错误。
- `ring3hlt`：通过在用户态（低特权级）访问高特权级触发一个段错误。

预期结果：`helloworld` 和 `fib` 正常运行并输出，其他两个程序全部因为段错误异常退出。

照例，crate布局：

```
./src
├── bin
│   ├── fib.rs
│   ├── helloworld.rs
│   ├── ring3hlt.rs
│   └── segfault.rs
├── lib.rs
├── main.rs
├── print.rs
└── syscall.rs
```

## 创建一个库

我们现在的用户空间项目编译出来的不再是一个可执行文件，而是多个可执行文件了。为了给各个程序提供共享的代码（系统调用指令、以及各种系统调用的封装）等，我们可以开一个库给各个可执行文件用。

我们在 `src/lib.rs` 里面添加共享代码。还是和独立式可执行程序一样：`#![no_std]`、`#![no_main]` 和一个panic handler：

{% code expandable="true" lineNumbers="true" %}

```rust
// src/lib.rs
#![no_std]
#![no_main]

use core::arch::asm;
use syscall::exit;

pub mod print;
pub mod syscall;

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

#[panic_handler]
fn panic_handler(info: &core::panic::PanicInfo) -> ! {
    println!("{}", info);
    exit(1);
}
```

{% endcode %}

### 再一次找回 `println!`

第一章我们就用一个 `Print` 框架把 `println!` 宏找回来了。我们这里再贴一遍它的代码：

{% code expandable="true" lineNumbers="true" %}

```rust
// src/print.rs
pub struct Printer;

impl core::fmt::Write for Printer {
    fn write_str(&mut self, s: &str) -> core::fmt::Result {
        crate::syscall::write(1, s.as_bytes(), s.len());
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
    () => ($crate::print!("\n"));
    ($($arg:tt)*) => ($crate::print!("{}\n", format_args!($($arg)*)));
}
```

{% endcode %}

### 封装系统调用

为了不用每次都要调用系统调用 `syscall` 指令，我们实现一个类似于C语言的系统调用封装模块。我们目前只实现两个调用：`write` 用于输出， `exit` 用于退出程序。

```rust
// src/syscall.rs
pub fn write(fd: usize, buf: &[u8], len: usize) -> isize {
    crate::syscall(1, [fd, buf.as_ptr() as usize, len, 0, 0, 0])
}

pub fn exit(status: u8) -> ! {
    crate::syscall(60, [status as usize, 0, 0, 0, 0, 0]);

    #[allow(clippy::empty_loop)]
    loop {}
}
```

## 实现应用程序

### 又一个你好世界

我们输出个世界你好看看！

坑：因为Rust将 `oslearning_userspace` 和 `bin/helloworld` 视为独立的库，我们需要再次声明一遍 `#![no_std]`、`#![no_main]`（panic handler就不用了）。

```rust
// src/bin/helloworld.rs
#![no_std]
#![no_main]

use oslearning_userspace::{println, syscall::exit};

#[unsafe(no_mangle)]
pub extern "C" fn _start() -> ! {
    println!("Hello world");
    exit(0);
}
```

### 空指针解引用

用户态程序中可能触发非法内存访问——我们写一个测试用例程序来确认内核会把有问题的程序结束掉而不是kernel panic。

```rust
// src/bin/segfault.rs
#![no_std]
#![no_main]

use oslearning_userspace::println;

#[unsafe(no_mangle)]
pub extern "C" fn _start() -> ! {
    println!("Triggering a user space segmentation fault by null pointer dereferencing...");
    unsafe {
        (0 as *const u8).read_volatile();
    }
    unreachable!("It survived after segmentation fault!");
}
```

### 调用高特权级指令

用户态程序不能调用只有内核才能做的指令（比如说，各种IO端口指令 `in`、`out` 和 `hlt` 等）。CPU在低特权级时会自动捕获用户态程序调用内核指令的问题，并自动转换为一个通用保护错误（General Protection Fault）。同时，我们也要把有问题的进程 `kill` 掉。

```rust
// src/bin/ring3hlt.rs
#![no_std]
#![no_main]

use oslearning_userspace::{print, println};

#[unsafe(no_mangle)]
pub extern "C" fn _start() -> ! {
    print!("Triggering a user space segmentation fault by ");
    println!("calling a privileged instruction...");
    unsafe {
        core::arch::asm!("hlt");
    }
    unreachable!("It survived after segmentation fault!");
}

```

### 计算斐波那契数列

一目了然，不言而喻：

```rust
#![no_std]
#![no_main]

use oslearning_userspace::{println, syscall::exit};

#[unsafe(no_mangle)]
pub extern "C" fn _start() -> ! {
    fn fib(n: usize) -> usize {
        if n == 0 {
            0
        } else if n == 1 {
            1
        } else {
            fib(n - 1) + fib(n - 2)
        }
    }
    println!("fib(10) = {}", fib(10));
    exit(0);
}
```

## 编译并运行

试试！但当我们兴冲冲地 `cargo run` 时，它报错了：

```bash
$ cargo run
error: `cargo run` could not determine which binary to run. Use the `--bin` option to specify a binary, or the `default-run` manifest key.
available binaries: fib, helloworld, ring3hlt, segfault
```

这是因为我们编译出了好几个可执行程序，`cargo` 不知道我们要运行哪个了。因此，我们显式指定要运行哪个可执行程序：

```bash
$ cargo run --bin helloworld
    Finished `dev` profile [unoptimized + debuginfo] target(s) in 0.00s
     Running `target/x86_64-unknown-none/debug/helloworld`
Hello world
```

同理，我们可以运行另外两个程序。预期结果：除了 `helloworld` 和 `fib` 剩下两个全部段错误。运行结果就不全部贴出来了：）

```bash
$ cargo run --bin segfault
    Finished `dev` profile [unoptimized + debuginfo] target(s) in 0.01s
     Running `target/x86_64-unknown-none/debug/segfault`
Triggering a user space segmentation fault by null pointer dereferencing...
[1]    17428 segmentation fault (core dumped)  cargo run --bin segfault
```