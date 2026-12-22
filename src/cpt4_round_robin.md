# 分时多任务

每次任务调度都要在任务里面自己主动让出CPU（也就是 `yield` 掉任务），还是太麻烦了。我们接下来实现一个能够让内核周期性重获主动权的方法——也就是每隔一段时间触发任务调度。但首先，我们得把定时器给驱动起来。

## Intel 8253 可编程定时器

在x86_64系列架构的CPU中有一个内置的定时器8253，它能够周期性地向CPU发送一个定时器中断（中断号是`32`）。

照例，我们在内核的设备驱动 `dev` 模块里面增加一个定时器子模块 `timer`：

```
./src/dev/
├── display
│   ├── mod.rs
│   └── vga.rs
├── keyboard
│   └── mod.rs
├── mod.rs
└── timer
    └── mod.rs
```

### 初始化定时器

以下代码初始化定时器。它都是一些端口IO操作，这里就不赘述了。感兴趣的话，可以看《操作系统真象还原》的相关章节：）

它就做一件事：初始化CPU定时器中断频率为 `TIMER_TICK_RATE_HZ`。我们将定时器的频率设定为100Hz。

```rust
// src/dev/timer/mod.rs
/// 8253/8254 PIT input clock.
pub const TIMER_FREQ_HZ: usize = 1_193_182;
pub const TIMER_TICK_RATE_HZ: usize = 100;

const PIT_CHANNEL0: u16 = 0x40;
const PIT_COMMAND: u16 = 0x43;

/// Program channel 0 to fire IRQ0 at `TIMER_TICK_RATE_HZ`.
pub fn init() {
    let divisor = (TIMER_FREQ_HZ / TIMER_TICK_RATE_HZ) as u16;

    unsafe {
        // channel 0, lobyte/hibyte, mode 3 (square wave).
        crate::dev::outb(PIT_COMMAND, 0x36);
        crate::dev::outb(PIT_CHANNEL0, (divisor & 0xff) as u8);
        crate::dev::outb(PIT_CHANNEL0, (divisor >> 8) as u8);
    }
}
```

为了能够实现定时器中断，我们在中断描述符表IDT里面新增一个定时器中断的条目：

{% code expandable="true" lineNumbers="true" %}

```rust
// src/traps/mod.rs
#[repr(u8)]
#[derive(Debug, Clone, Copy)]
pub enum IrqNums {
    Timer = 32, // new
    Keyboard = 33,
}

static IDT: LazyLock<InterruptDescriptorTable> = LazyLock::new(|| {
    let mut idt = InterruptDescriptorTable::new();
    idt.breakpoint.set_handler_fn(exceptions::on_breakpoint);
    idt.page_fault.set_handler_fn(exceptions::on_page_fault);
    unsafe {
        idt.double_fault
            .set_handler_fn(exceptions::on_double_fault)
            .set_stack_index(DOUBLE_FAULT_STACK_IDX as u16)
    };
    idt[IrqNums::Timer.as_u8()].set_handler_fn(interrupts::on_timer_interrupt); //new
    idt[IrqNums::Keyboard.as_u8()].set_handler_fn(interrupts::on_keyboard_interrupt);
    idt
});
```

{% endcode %}

最后还要修改PIC的初始化函数，把定时器的中断给放出来，不然定时器中断触发不了的：

```rust
// src/traps/pic.rs
pub fn init() {
    let mut pics = PICS.lock();
    unsafe {
        pics.initialize();

        // Mask all interrupts except timer and keyboard.
        pics.write_masks(0xfc, 0xff);
    }
}
```

### 定时器中断处理

中断里面就做一件事：将当前正在运行的任务给 `yield` 掉。

```rust
// src/traps/interrupts.rs
pub extern "x86-interrupt" fn on_timer_interrupt(_frame: InterruptStackFrame) {
    unsafe {
        PICS.lock()
            .notify_end_of_interrupt(IrqNums::Timer.as_u8())
    };

    // new
    crate::task::sched::yield_now();
}
```

## 试试分时多任务

有了分时多任务后，我们就不用显式在任务里面调用 `yield_now()` 主动让出CPU了。因此我们可以安全地删除它们。


```rust
// src/main.rs
fn task1(args: TaskArgs) -> ! {
    loop {
        println!("{}", args[0]);
        for _ in 0..10000000 {};
    }
}

fn task2(args: TaskArgs) -> ! {
    loop {
        println!("{}", args[0]);
        for _ in 0..10000000 {};
    }
}
```

现在再 `cargo run` 看看！预期结果：和上篇文章一致——我们在没有显式让出CPU的情况任务仍能够调度。

![](assets/cpt4_round_robin/out.gif)