# 实现带锁的终端

有了进程级别的信号量和互斥锁以后，我们就可以用我们的锁对终端进行保护了！接下来我们就来用我们的锁解决输出被截断的问题。

照例，模块结构：我们新开一个 `dev::tty` 描述一个终端设备。然后将我们的串口终端和VGA终端都接入这模块里面。

```
./src/dev
├── display
│   ├── mod.rs
│   └── vga.rs
├── keyboard
│   └── mod.rs
├── mod.rs
├── timer
│   └── mod.rs
└── tty            // new
    ├── mod.rs
    ├── serial.rs
    └── vgatty.rs
```

## 电传打字机（Teletype，TTY）

电传打字机（Teletype）最初是用于通过物理线缆连接计算机，与用户交互的一种终端设备。在计算机发展的早期，它的体型是非常庞大的——那时的用户都是用一种终端设备向计算机发消息，然后终端能够接收来自计算机的响应，并将它打印（print）到纸上。说来有趣的是，这就是很多编程语言的输出语句都叫做 `print` 的原因：）

现在TTY基本上已经绝迹了，但它作为一个抽象的概念留了下来：我们将能够进行交互的终端（不论是物理上的还是虚拟的）都叫做tty了。

对于不同的tty（如串口和VGA），它们的行为一般都不同。因此，我们使用一个特性来描述一个tty该做什么：

```rust
// src/dev/tty/mod.rs
pub trait Tty {
    fn write_byte(&self, byte: u8);
    fn read_byte(&self) -> Option<u8>;
}
```

为了让后面给数据上锁方便，我们在 `sync` 模块里面提供一个 `Locked<T>` 的抽象，这样就表示某个类型受互斥锁保护。

```rust
// src/sync/mod.rs
pub struct Locked<T>(pub mutex::Mutex<T>);
```

### 实现串口tty

比如说，我们的串口输出抽象成一个`SerialTty`  类，并为它实现  `Tty` trait。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/dev/tty/serial.rs
pub struct SerialTty {
    com_base: u16,
}

impl SerialTty {
    pub const fn new(com_base: u16) -> Self {
        Self { com_base }
    }
}

impl Tty for SerialTty {
    fn write_byte(&self, byte: u8) {
        unsafe {
            while (crate::dev::inb(self.com_base + 5) & 0x20) == 0 {}
            crate::dev::outb(self.com_base, byte);
        }
    }

    fn read_byte(&self) -> Option<u8> {
        None // output only
    }
}
```

{% endcode %}

我们的终端输出路径准备分为无锁和有锁的（这是为了启动早期输出日志的考虑）。在上面我们已经实现了一个 串口终端 `SerialTty`，到了后面我们还要给串口上锁的，于是，我们定义一个 `LockedSerialTty` 以使用互斥锁。

{% code expandable="true" lineNumbers="true" %}

```rust
pub type LockedSerialTty = Locked<SerialTty>;
impl LockedSerialTty {
    pub const fn new(com_base: u16) -> Self {
        Self(Mutex::new(SerialTty { com_base }))
    }
}

impl Tty for LockedSerialTty {
    fn write_byte(&self, byte: u8) {
        let serial = self.0.lock();
        unsafe {
            while (crate::dev::inb(serial.com_base + 5) & 0x20) == 0 {}
            crate::dev::outb(serial.com_base, byte);
        }
    }

    fn read_byte(&self) -> Option<u8> {
        None // output only
    }
}
```

{% endcode %}


### 实现VGA tty

我们为VGA显示器也实现一个tty。功能：输出到显示器，通过键盘输入与用户交互。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/dev/tty/vgatty.rs
const RX_QUEUE_SIZE: usize = 64;

pub struct VgaTty {
    rx_queue: heapless::Deque<u8, RX_QUEUE_SIZE>,
}

pub type LockedVgaTty = Locked<VgaTty>;

impl Tty for LockedVgaTty {
    fn write_byte(&self, byte: u8) {
        x86_64::instructions::interrupts::without_interrupts(|| {
            let _guard = self.0.lock();
            crate::dev::display::vga::put_char(byte as char);
        })
    }

    fn read_byte(&self) -> Option<u8> {
        x86_64::instructions::interrupts::without_interrupts(|| {
            self.0.lock().rx_queue.pop_front()
        })
    }
}
```

{% endcode %}

最后再提供一些以前用到的辅助方法：退格、移动以及扫描码放到缓冲区里：

{% code expandable="true" lineNumbers="true" %}

```rust
// Everything that touches the VGA mutex runs with interrupts off: the keyboard
// IRQ pushes scancodes under the same lock, and a blocking lock must never
// contend inside an IRQ (the interrupted task already owns it).
impl LockedVgaTty {
    pub fn push_scancode(&self, sc: u8) {
        x86_64::instructions::interrupts::without_interrupts(|| {
            let mut vga = self.0.lock();
            let _ = vga.rx_queue.push_back(sc);
        });
    }

    pub fn backspace(&self) -> bool {
        x86_64::instructions::interrupts::without_interrupts(|| {
            let _guard = self.0.lock();
            crate::dev::display::vga::backspace()
        })
    }

    pub fn move_cursor(&self, dx: isize, dy: isize) {
        x86_64::instructions::interrupts::without_interrupts(|| {
            let _guard = self.0.lock();
            crate::dev::display::vga::move_cursor(dx, dy);
        })
    }
}
```

{% endcode %}

### tty 主模块

后在 `tty` 主模块，我们定义

- 一个无锁的串口终端（用于启动早期输出）和有锁的串口终端实例。
- 以及一个有锁的VGA显示+键盘输入终端。

因为初始化锁要用到动态内存分配的，所以有锁的终端要延迟初始化。

```rust
// src/dev/tty/mod.rs
pub const COM1_BASE: u16 = 0x3f8;

pub const EARLY_SERIAL_CONSOLE: SerialTty = SerialTty::new(COM1_BASE);
pub static SERIAL_CONSOLE: spin::Once<LockedSerialTty> = spin::Once::new();
pub static VGA_CONSOLE: spin::Once<LockedVgaTty> = spin::Once::new();

pub fn init() {
    SERIAL_CONSOLE.call_once(|| LockedSerialTty::new(COM1_BASE));
    VGA_CONSOLE.call_once(|| LockedVgaTty::new());
}
```


## 修改 `print` 框架

现在我们有了两个带锁的终端了。我们需要修改我们的输出函数：当有锁终端未初始化时，改用无锁的串口终端。代价是这样会丢掉在 `dev::tty::init()` 之前能够显示在屏幕上的输出。

```rust
// src/print.rs
impl Printer {
    fn write_byte(&mut self, byte: u8) {
        // After `tty::init`, both consoles are locked and we mirror output to
        // serial and VGA; before that only early serial is available.
        match (tty::SERIAL_CONSOLE.get(), tty::VGA_CONSOLE.get()) {
            (Some(serial), Some(vga)) => {
                serial.write_byte(byte);
                vga.write_byte(byte);
            }
            _ => tty::EARLY_SERIAL_CONSOLE.write_byte(byte),
        }
    }
}
```

为了防止往两个终端输出的过程被打断，还需要一个全局的打印锁 `PRINT_LOCK`，不然就会串口打印完，VGA来不及打印任务就被调度走了，然后导致两个终端显示不一致。

```rust
/// Serializes whole `print!` calls so tasks never interleave mid-line.
pub static PRINT_LOCK: Mutex<()> = Mutex::new(());

#[macro_export]
macro_rules! print {
    ($($arg:tt)*) => {{
        use core::fmt::Write;
        let _guard = $crate::print::PRINT_LOCK.lock();
        let _ = $crate::print::Printer.write_fmt(format_args!($($arg)*));
    }};
}

#[macro_export]
macro_rules! println {
    () => ($crate::print!("\r\n"));
    ($($arg:tt)*) => ($crate::print!("{}\r\n", format_args!($($arg)*)));
}

```

## 试试带锁的终端

试试我们的终端锁效果怎么样！我们把第一篇文字开头那个超长和超短的输出再拿过来看看！

```rust
fn task1(_args: TaskArgs) -> ! {
    loop {
        print!("ThisIsAVeryLongStringSoIAmGoingToPrintItToShowWhatWillHappenIfTheConsoleIsNotLocked...");
    }
}

fn task2(_args: TaskArgs) -> ! {
    loop {
        print!("⬛");
    }
}
```

为了让键盘能够正常操作，我们还需要修改主任务，将键盘缓冲区轮询的逻辑改掉：

{% code expandable="true" lineNumbers="true" %}

```rust
fn main_task(_args: TaskArgs) -> ! {
    loop {
        task::sched::reclaim_all_exited_tasks();

        let sc = dev::tty::VGA_CONSOLE.get().unwrap().read_byte();
        if let Some(sc) = sc {
            match dev::keyboard::try_decode_scancode(sc) {
                Some(Key::Char(c)) => print!("{}", c),
                Some(Key::Backspace) => print::backspace(),
                Some(Key::Left) => dev::tty::VGA_CONSOLE.get().unwrap().move_cursor(-1, 0),
                Some(Key::Right) => dev::tty::VGA_CONSOLE.get().unwrap().move_cursor(1, 0),
                Some(Key::Up) => dev::tty::VGA_CONSOLE.get().unwrap().move_cursor(0, -1),
                Some(Key::Down) => dev::tty::VGA_CONSOLE.get().unwrap().move_cursor(0, 1),
                None => {}
            }
        } else {
            task::sched::delay(1);
        }
    }
}
```

{% endcode %}

现在要记得把tty都初始化了：

```rust
pub extern "C" fn main(boot_info_phys: u64) {
    BOOT_INFO_PHYS.call_once(|| PhysAddr::new(boot_info_phys));
    vga::init();
    traps::init();
    mem::init();
    dev::timer::init();
    dev::tty::init();  //new
    
    // mem test...

    task::spawn(main_task, &[]);
    task::spawn(task1, &[]);
    task::spawn(task2, &[]);
    task::idle::init();

    // Interrupts stay off until the first task's popfq: CURRENT_TASK is still
    // null here, so a timer tick would crash in `current_task`.
    task::sched::start_scheduler();
}
```

预期结果：终端改造后，会输出很多信息，但截断几乎看不到了：

![](assets/cpt5_console_with_mutex/file-20261219003540962.png)