# x86_64中断系统

有了输出之后接下来就是输入了。设置x86_64中断系统，为基于键盘中断的输入做好准备。

上回我们已经成功地实现了将输出显示到屏幕上。接下来就是实现输入了——在电脑上，最直接的输入方式就是通过键盘输入。

为什么不用串口呢，因为真机上一般很难拿到裸机串口的数据，除非我们有那种类似于RS232的接口可以直接插的那种。虽然它仍然能在一些主机上见到，但现在的电脑一般很少有了：）

因此，我们计划通过键盘中断的方式实现输入。但首先，我们得了解如何配置x86_64的中断。

## x86_64中断系统

中断（Interrupt）的概念应该是老生常谈了，相信玩过嵌入式的童鞋们都知道——它允许外设通过异步的方式与CPU进行通信。这里就不赘述了（笑）

一般来说，中断的处理过程大概是这样：

1. CPU在每个（或者每几个）固定的时钟周期轮询是否有中断请求；如果有中断请求的话，进入中断处理流程；
2. CPU根据中断类型，判断是否要阻断其他中断，以确保当前中断不被其他中断抢占。
3. CPU将当前的处理器上下文（寄存器、程序计数器等）压入堆栈。
4. CPU根据中断的类型，去一个叫做中断描述符表（Interrupt Descriptior Table，IDT）的数据结构中找到对应的中断子程序。如果没有找到，就会触发一个异常。
5. CPU进入中断子程序处理中断。处理完毕后，通过 `iretq` 指令进行中断返回：将上下文从堆栈中弹出，然后回到被中断的程序继续运行。

### 中断描述符表 IDT

中断描述符表是一个存储在内存中的数组，每一个元素 `IDT[n]` 表示对应的中断号 `n` 的一些信息。具体而言，中断描述符的每一个字段长这样：

（下面两张表是从 [Writing an OS in Rust](https://os.phil-opp.com/zh-CN/cpu-exceptions/#zhong-duan-miao-shu-fu-biao) 抄下来的）

| Type | Name                      | Description                                                                        |
| ---- | ------------------------- | ---------------------------------------------------------------------------------- |
| u16  | Function Pointer [0:15]  | 处理函数地址的低位（最后16位）                                                                   |
| u16  | GDT selector              | [全局描述符表](https://en.wikipedia.org/wiki/Global_Descriptor_Table)中的代码段标记。我们可以暂时先不管它。 |
| u16  | Options                   | （如下所述）                                                                             |
| u16  | Function Pointer [16:31] | 处理函数地址的中位（中间16位）                                                                   |
| u32  | Function Pointer [32:63] | 处理函数地址的高位（剩下的所有位）                                                                  |
| u32  | Reserved                  |                                                                                    |

Options字段的格式如下：

| Bits | Name | Description |
| --- | --- | --- |
| 0-2 | Interrupt Stack Table Index | 0: 不要切换栈, 1-7: 当处理函数被调用时，切换到中断栈表的第n层。 |
| 3-7 | Reserved |  |
| 8 | 0: Interrupt Gate, 1: Trap Gate | 如果该比特被置为0，当处理函数被调用时，中断会被禁用。 |
| 9-11 | must be one |  |
| 12 | must be zero |  |
| 13-14 | Descriptor Privilege Level (DPL) | 执行处理函数所需的最小特权等级。 |
| 15 | Present |  |

为了能够让CPU找到IDT的地址，x86_64提供了一个叫做 `lidt` 的汇编指令手动指定IDT的首地址：

```asm
lidt [IDT_BASE]
```

又要写汇编了吗：（，其实不用。Rust里面有个 `x86_64` crate已经帮我们把体系结构相关的东西给封装好了，其中就包括IDT。我们只需要在 `Cargo.toml` 引入它：

```toml
[dependencies]
x86_64 = "0.15.5"
```

我们在下面会讲怎么用它来定义一个IDT并加载它。

### 异常与外部中断

在CPU处理指令出错的情况，CPU就会自动地引发一个异常。异常的处理方式和中断很类似，也是要通过IDT去找对应的处理子程序。

常见的异常有：

* CPU处理指令的时候，遇到了一个它不认识的指令（非法指令异常）；
* CPU在计算过程中，遇到了除数为0的情况（除以0异常）；
* CPU访问了它不该访问的地方（如尝试写入一个只读的内存页等等）；
* ……

在x86_64中，IDT的 `0..32` （不含端点）中断号范围是预留给异常使用的。下面这个表是一些常见的中断的中断号，我们会在以后的文章里面经常见到它们。更多完整的异常号可以看看 [OSDev](https://wiki.osdev.org/Exceptions) 里面的这个表。

| Name | Vector nr. | Type | Mnemonic | Error code? |
| --- | --- | --- | --- | --- |
| [Breakpoint](https://wiki.osdev.org/Exceptions#Breakpoint) | 3 (0x3) | Trap | #BP | No |
| [Double Fault](https://wiki.osdev.org/Exceptions#Double_Fault) | 8 (0x8) | Abort | #DF | Yes (Zero) |
| [Page Fault](https://wiki.osdev.org/Exceptions#Page_Fault) | 14 (0xE) | Fault | #PF | Yes |

### 中断描述符表（Rust版）

在 `x86_64` 中，一个IDT的抽象大概是这样的（可以在VS Code里面Ctrl点击这个类型，进去看它的定义）。

这个crate定义的中断描述符表中，前面32个条目都是按照中断矢量号顺序预留的（如0号表示除以0异常、1号表示debug等等…………）。在最后还有 `256-32` 个条目为外部中断而留出。

```rust
// x86_64::structures::idt
#[derive(Clone, Debug)]
#[repr(C)]
#[repr(align(16))]
pub struct InterruptDescriptorTable {
    pub divide_error: Entry<HandlerFunc>,
    pub debug: Entry<HandlerFunc>,
    // ...
    pub security_exception: Entry<HandlerFuncWithErrCode>,
    reserved_3: Entry<HandlerFunc>,
    interrupts: [Entry<HandlerFunc>; 256 - 32],
}
```

每一个条目 `Entry` 表示一个中断描述符，它的每一个字段是按照[IDT的内存布局](#zhong-duan-miao-shu-fu-biao-idt)排列的。此外，`Entry` 是一个泛型类，它可以将任意符合中断ABI调用的中断处理函数包装成一个IDT条目。


{% hint style="success" %}
**这个 `PhantomData<T>` 是什么东西呢？**

[Rustonomicon](https://doc.rust-lang.net.cn/nomicon/phantom-data.html) 上是这么说的，当遇到以下情况时，用 `PhantomData<T>`：

> 在处理 `unsafe` 代码时，我们经常会遇到这样的情况：类型或生命周期在逻辑上与结构体关联，但实际上并不是其字段的一部分。这最常发生在生命周期上。

对于这个 `Entry` 来说，这个结构体里面定义了一个泛型 `F`，但它却没有存储函数的入口信息。如果扒一下源代码，看看中断处理函数是如何传入给 `Entry` 的，可以发现它只是将处理函数转换成地址，然后设置各个IDT条目，没有存储函数的本体——因此这里用 `PhantomData` 是合理的。
{% endhint %}


```rust
// x86_64::structures::idt
/// An Interrupt Descriptor Table entry.
///
/// The generic parameter is some [`HandlerFuncType`], depending on the interrupt vector.
#[derive(Clone, Copy)]
#[repr(C)]
pub struct Entry<F> {
    pointer_low: u16,
    options: EntryOptions,
    pointer_middle: u16,
    pointer_high: u32,
    reserved: u32,
    phantom: PhantomData<F>,
}
```

### 中断处理过程

中断处理在CPU侧的过程在开头的时候已经大致地说过了。接下来这里就讲讲 `x86_64` crate是如何和CPU协同处理中断的。

这里假定我们已经有了一个IDT并加载到内存里面了。

首先我们需要在主函数声明一个feature，我们需要它才能声明中断处理函数：

```rust
// src/main.rs
#![no_std]
#![no_main]
#![feature(abi_x86_interrupt)]
```

一个中断处理函数的声明长这样，它就是x86_64 crate 支持的 `HandlerFunc` 类型。

CPU在保存完中断栈后，`abi_x86_interrupt` 调用特性会将我们的中断栈当作参数传给中断处理函数：

```rust
use x86_64::structures::idt::InterruptStackFrame;
pub extern "x86-interrupt" fn some_interrupt(frame: InterruptStackFrame) {
    // ...
}
```

有些中断（主要是异常）是会额外传入一个错误码的，此时对应的就是 `HandlerFuncWithErrCode` 类型：

```rust
use x86_64::structures::idt::InterruptStackFrame;
pub extern "x86-interrupt" fn some_interrupt(
    frame: InterruptStackFrame,
    err_code: u64
) {
    // ...
}
```

## 试试中断处理

为了让我们的内核能够处理中断，我们新开一个 `traps` 模块存储各种中断处理函数：

```
./src/traps
├── exceptions.rs
├── interrupts.rs
└── mod.rs
```

其中

* 属于异常的中断处理函数放在 `exceptions` 里面；
* 外部中断处理函数 `interrupts` 里面；
* `mod.rs` 里放IDT初始化相关的逻辑。

在 `mod.rs` 里面，我们召唤一个IDT出来，然后加载它。

这里没有使用 `lazy_static!` 宏，因为在2024版Rust有了与它功能更相似的 `LazyLock` ，`spin` 也有它的基于自旋锁版本的实现。但总之，它们都是用来造出一个延迟初始化的全局不可变的变量的。我们在 `Cargo.toml` 中引用它：

```toml
[dependencies]
spin = "0.12.3"
```

`traps` 模块的初始化很简单，目前我们就只是把IDT加载到内存而已。

```rust
// src/traps/mod.rs
use x86_64::structures::idt::InterruptDescriptorTable;
use spin::LazyLock;

pub mod exceptions;

static IDT: LazyLock<InterruptDescriptorTable> = LazyLock::new(
    || {
        let mut idt = InterruptDescriptorTable::new();
        idt.breakpoint.set_handler_fn(exceptions::on_breakpoint);
        idt
    }
);


pub fn init() {
    IDT.load();
}
```

为了测试IDT，我们实现一个断点异常看看：在上面的代码中我们把它注册到IDT里了。

```rust
// src/traps/exceptions.rs
use x86_64::structures::idt::InterruptStackFrame;

use crate::println;

pub extern "x86-interrupt" fn on_breakpoint(frame: InterruptStackFrame) {
    println!("breakpoint");
    println!("frame: {frame:#?}");
}
```

试一试！在主函数里初始化中断系统，然后用 `int3` 指令触发一个断点看看：

```rust
pub extern "C" fn main() {
    vga::init();
    traps::init();
    println!("Hello world is back!");

    x86_64::instructions::interrupts::int3();
}
```

预期结果：应该输出类似于这样的东西。中断栈帧结构是实现了 `Debug` 特性的，我们可以通过格式化输出把它打印出来。

```
breakpoint
frame: InterruptStackFrame {
    // ...
}
```

![](assets/cpt2_interrupt_system/file-20261213221148508.png)