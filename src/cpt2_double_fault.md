# 妥善处理双重故障

为了能够在内核运行时捕捉所有异常，首先我们为内核实现一个双重故障（Double Fault）处理函数。在CPU硬件上未被处理的异常会被转发到这里，我们的任务就是接住所有未经处理的异常然后将系统panic掉。

## 双重故障和三重故障

首先我们从双重故障（Double Fault，DF）说起：DF故障是CPU在处理异常的时候，又遇到了 **不可恢复的** 异常引起的。

什么叫作不可恢复的异常呢？实际上更严格的说法是：[CPU在处理一层异常的时候，又触发了二层异常引起的](https://os.phil-opp.com/zh-CN/double-fault-exceptions/#double-faults-de-cheng-yin)。

为了更方便理解，举几个例子：

| 场景                                | 要不要触发DF？                                                                                   |
| --------------------------------- | ------------------------------------------------------------------------------------------ |
| CPU在处理除以0异常时，触发了断点异常？             | 没有DF：有时候我们希望调试异常处理函数，调试器会在断点安插一个 `int3` 指令，这样就会命中断点；从断点继续执行的时候，把 `int3` 指令换回去就行。这种情况是可恢复的。 |
| CPU在处理除以0异常时，触发了分页错误（Page Fault）？ | 没有DF：有时候可能中断处理函数被换出内存了，由此产生分页错误；只需要从磁盘中把它加载回来即可。                                           |
| CPU发生了除以0异常，但没有在IDT中注册处理函数？       | 有DF：没有处理函数会触发General Protection Fault（GP Fault），命中了二层异常的条件——这是说得通的，因为没有处理函数，CPU不知道怎么处理异常了。 |

在异常处理中又出现了不可恢复的异常时，CPU会触发一个叫作双重故障（Double Fault，DF）的异常。DF异常的中断矢量号是8，因此我们可以在IDT中注册一个8号位的处理函数来处理DF异常。

那如果DF异常又触发了异常怎么办呢？那就有三重故障、四重故障了…………完了，触发连锁反应了。

但实际上连锁反应不会出现——CPU在三重故障的时候就直接将计算机重启了。

防止三重故障的方法很简单：我们只需要妥善处理好双重故障，不要让它触发“异常连锁反应”就可以了。

## Double Fault Handler

说干就干！我们在上一篇文章的中断描述符表 IDT 里直接注册一个DF异常的处理函数看看：

DF异常是一个带错误码的异常。在x86_64中，它的错误码恒为0，所以我们就不输出它了。

但与其他异常不同的是，x86_64不允许从DF异常中返回，所以我们应该在输出关键信息后把系统panic掉。

```rust
// src/traps/mod.rs
static IDT: LazyLock<InterruptDescriptorTable> = LazyLock::new(|| {
    let mut idt = InterruptDescriptorTable::new();
    idt.breakpoint.set_handler_fn(exceptions::on_breakpoint);
    idt.double_fault.set_handler_fn(exceptions::on_double_fault);
    idt
});
```

```rust
// src/traps/exceptions.rs
pub extern "x86-interrupt" fn on_double_fault(frame: InterruptStackFrame, _err_code: u64) -> ! {
    println!("double fault");
    println!("frame: {frame:#?}");
    panic!("double fault occurred, giving up.");
}
```

最后，我们在主函数里面触发一个分页错误看看（随便加在哪里）：我们目前没有它的处理函数，因此会触发DF异常：

```rust
pub extern "C" fn main() {
	// ...
	unsafe {
        (67 as *const u8).read_volatile();
    }
    // ...
}
```

运行，它应该出现 分页错误（PF）→ Double Fault，而不是陷入无尽重启循环，在我们的DF异常里面panic掉了。

{% code expandable="true" lineNumbers="true" %}

```
double fault
frame: InterruptStackFrame {
    instruction_pointer: VirtAddr(
        0xffff80000010d913,
    ),
    code_segment: SegmentSelector {
        index: 1,
        rpl: Ring0,
    },
    cpu_flags: RFlags(
        SIGN_FLAG | PARITY_FLAG | 0x2,
    ),
    stack_pointer: VirtAddr(
        0xffff800100010f90,
    ),
    stack_segment: SegmentSelector {
        index: 2,
        rpl: Ring0,
    },
}
panicked at src/traps/exceptions.rs:13:5:
double fault occurred, giving up.
```

{% endcode %}

## 妥善处理DF异常，防止三重故障

这就完了吗？Nope。我们现在已经能拦住大多数的异常了，但这还不够。[比如说，在内核栈溢出的时候](https://os.phil-opp.com/zh-CN/double-fault-exceptions/#nei-he-zhan-yi-chu)：

我们在启动代码中为内核栈设置了一个保护页，这个保护页未映射到物理内存，因此栈溢出时会访问到保护页，从而产生异常。

在内核栈溢出时我们的异常调用链是这样的：

```
栈溢出 
    -> page fault
    -> CPU尝试将上下文保存到栈上，但此时栈指针已经在保护页上
    -> page fault ×2
    -> 触发二层异常，进入 double fault
        -> CPU尝试将上下文保存到栈上，但此时栈指针已经在保护页上
        -> page fault ×3
        -> triple fault 💥
```

也就是说，在内核栈溢出的时候，CPU一直尝试访问一个无效的内存地址，连Double Fault Handler都进不去！但是中断保存上下文到栈上的逻辑是内置在CPU的，我们改变不了它。

但好消息：为了解决这个问题，x86_64允许我们在异常处理函数中使用独立的异常栈，只需要使用一个叫做 “任务状态段（TSS）” 的结构即可。

### 任务状态段 TSS

TSS最初是用于硬件级任务切换的古早数据结构，在64位模式下已经不再适用了。但它有些字段还是在64位模式下有用的：

（这个表是从 [blog_os](https://os.phil-opp.com/zh-CN/double-fault-exceptions/#isthe-tss) 抄下来的）

| 字段 | 类型 |
| --- | --- |
| (保留) | `u32` |
| 特权栈表 | `[u64; 3]` |
| (保留) | `u64` |
| 中断栈表 | `[u64; 7]` |
| (保留) | `u64` |
| (保留) | `u16` |
| I/O映射基准地址 | `u16` |

我们只看 **中断栈表** 这个字段：它允许我们定义几个在异常发生时可用的栈指针。当我们需要指定哪个异常要用哪个栈指针时，我们只需要在IDT中修改对应的字段即可。


### 创建一个TSS

与其手写汇编代码，不如用 `x86_64` crate提供给我们的TSS抽象：）

首先我们开一个数组出来给DF异常当作栈空间使用。注意这里是 `static mut` 而不是 `static`，不然编译的时候这个数组就变成只读的了。因为只有CPU会用到这段空间，我们不动它，不涉及任何不安全代码，因此 `static mut` 是合理的。

```rust
pub const DOUBLE_FAULT_STACK_SIZE: usize = 1024 * 16;
static mut DOUBLE_FAULT_STACK: [u8; DOUBLE_FAULT_STACK_SIZE] = [0; DOUBLE_FAULT_STACK_SIZE];
```

有了DF栈后，我们定义一个TSS，设置它的中断栈表字段，将0号栈分配给DF用：

```rust
use x86_64::{
    VirtAddr,
    structures::{
        gdt::{Descriptor, GlobalDescriptorTable, SegmentSelector},
        idt::InterruptDescriptorTable,
        tss::TaskStateSegment,
    },
};

pub const DOUBLE_FAULT_STACK_IDX: usize = 0;

static TSS: LazyLock<TaskStateSegment> = LazyLock::new(|| {
    let mut tss = TaskStateSegment::new();
    tss.interrupt_stack_table[DOUBLE_FAULT_STACK_IDX] = {
        let start = VirtAddr::from_ptr(&raw const DOUBLE_FAULT_STACK);
        start + DOUBLE_FAULT_STACK_SIZE as u64
    };
    tss
});
```

最后我们还需要定义一个新的GDT，并重载各个段寄存器使用最新的GDT Selector。有关它们的更多信息，可以回去看看 实现一个Bootloader 这个文章：）

```rust
static GDT: LazyLock<(GlobalDescriptorTable, [SegmentSelector; 3])> = LazyLock::new(|| {
    let mut gdt = GlobalDescriptorTable::new();
    let code_selector = gdt.append(Descriptor::kernel_code_segment());
    let data_selector = gdt.append(Descriptor::kernel_data_segment());
    let tss_selector = gdt.append(Descriptor::tss_segment(&TSS));
    (gdt, [code_selector, data_selector, tss_selector])
});
```


### 处理DF异常

最后终于可以在Rust中，向IST注册DF异常的栈了。在IDT中，我们设置IST索引，让DF异常能够使用我们预定义的栈。

```rust
static IDT: LazyLock<InterruptDescriptorTable> = LazyLock::new(|| {
    let mut idt = InterruptDescriptorTable::new();
    idt.breakpoint.set_handler_fn(exceptions::on_breakpoint);
    unsafe {
        idt.double_fault
            .set_handler_fn(exceptions::on_double_fault)
            .set_stack_index(DOUBLE_FAULT_STACK_IDX as u16)
    };
    idt
});
```


## 验证DF异常处理

现在我们的栈溢出问题能够得到妥善解决了。现在我们触发一个栈溢出看看：造成栈溢出的最典型原因之一是递归调用层数太多。

注意这段代码需要在debug构建下才能生效，在release构建下，这代码可能就被编译器优化成一段循环代码，这样就触发不了栈溢出了。

```rust
pub extern "C" fn main() {
    vga::init();
    traps::init();
    println!("Hello world is back!");

    println!("DF test: recursive sum: ");
    fn recursive_sum(n: usize) -> usize {
        if n == 0 { 0 } else { n + recursive_sum(n - 1) }
    }
    println!("{}", recursive_sum(10000))
}
```

预期结果：程序会因为触发DF而panic。如果没有panic，试试把 `recursive_sum` 的参数调大一点：）

![](assets/cpt2_double_fault/截图%202026-12-13%2021-53-07.png)

## （不太优雅的）退出QEMU

我们的内核总是无休止地运行，即使是panic了以后也是就挂在那里不动。有没有什么可以关机的方法呢？答案是有的，我们可以通过ACPI电源管理接口来实现关机。但我们还得写一遍ACPI的驱动，对目前而言还是太麻烦了（。

但我们已经知道了三重故障会导致强制重启。为了调试方便，我们可以手动触发一个三重故障，然后利用QEMU的 `-no-reboot` 参数在重启时退出QEMU。

把runner的最后一行改成这样，就只是加个一个 `-no-reboot` 参数而已。

```bash
# -no-reboot: exit on triple fault instead of looping through the BIOS reset.
exec qemu-system-x86_64 -m 512 -serial mon:stdio -vga std -no-reboot \
    -drive file="$img",format=raw,if=ide "$@"
```


现在问题就变成了：我们在已经有DF Handler的情况下如何触发三重故障。答案很简单——只需要在IDT中，把DF Handler给抹掉即可。但为了方便，我们也可以加载一个完全无效的IDT，这样在panic时，我们随便触发一个异常就能导致三重故障重启。

在下面的代码中，我们加载了一个全 `0` 的IDT，然后触发一个断点异常。现在我们的IDT已经被抹掉了，无论触发什么异常，最终都会三重故障。
```rust
#[panic_handler]
fn panic_handler(info: &core::panic::PanicInfo) -> ! {
    println!("{}", info);

    let null_idt = [0u8; 10];
    unsafe {
        core::arch::asm!("lidt [{}]", "int3", in(reg) &null_idt, options(noreturn));
    }
}

```

试试！预期结果：panic时，连图形窗口还没来得及显示QEMU就退出了。但我们还能在终端中看到panic信息。

