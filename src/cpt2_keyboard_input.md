# 键盘输入

初始化键盘中断，通过读取它的扫描码转换为字符输入。

## 可编程中断控制器 PIC8259

我们知道在一个计算机里面是有很多外设的，这些外设都有可能向CPU发中断请求。但是外设实在太多了，我们很难（实际上也不可能）给每一个设备分配一个外部中断引脚，这样未免也太浪费空间了。

为了解决这个问题，CPU中一般都预留一个中断输入引脚来通知是否有中断；而具体是由哪个外设引起的中断，则由中断控制器代理。

在以前的x86系统中，中断控制器是由一种叫做8259的芯片实现的；现在虽然8259已经很少用了，但现在的PIC为了兼容旧时代的计算机仍然支持8259操作。

一个8259能够支持最多8个外部中断。为了能够支持更多的外部中断，8259支持级联，也就是将两个8259拼在一起，这样就可以支持最多15个外部中断了：

（这个图是从 [blog_os](https://os.phil-opp.com/zh-CN/hardware-interrupts/#the-8259-pic) 抄下来的）

```
                     ____________                          ____________
Real Time Clock --> |            |   Timer -------------> |            |
ACPI -------------> |            |   Keyboard-----------> |            |      _____
Available --------> | Secondary  |----------------------> | Primary    |     |     |
Available --------> | Interrupt  |   Serial Port 2 -----> | Interrupt  |---> | CPU |
Mouse ------------> | Controller |   Serial Port 1 -----> | Controller |     |_____|
Co-Processor -----> |            |   Parallel Port 2/3 -> |            |
Primary ATA ------> |            |   Floppy disk -------> |            |
Secondary ATA ----> |____________|   Parallel Port 1----> |____________|
```

在这种连接下，默认的各个外设的中断号为：

| Peripheral | IRQ Number |
| --- | --- |
| 定时器（Timer） | 0 |
| 键盘（Keyboard） | 1 |
| 副PIC | 2 |
| 串口2（Serial Port 2） | 3 |
| 串口1（Serial Port 1） | 4 |
| ... | ... |
| 实时时钟（Real Time Clock） | 8 |
| ACPI | 9 |
| ... | ... |

当产生外部中断的时候，PIC会自动向CPU产生一个IRQ Number对应的中断。但我们知道中断号 `0..32` 已经预留给异常了，可用的中断号是从 `32` 开始。

幸运的是：8259也支持设置一个IRQ的偏移量，这样我们就能把IRQ0映射到32号中断，IRQ1映射到33号中断……

在Rust里面有一个 `pic8259` crate已经将PIC的相关IO操作给封装好了，我们只需要引用它：

```toml
[dependencies]
pic8259 = "0.11.0"
```

## 初始化PIC

为了能够接收来自各种设备的外部中断，我们需要对PIC进行配置。我们新开一个 `traps::pic` 模块来存放各种与PIC相关的逻辑。

在初始化的代码中：

* 定义了一个级联的PIC实例，主8259外部中断映射为32号，副8259映射到40号；
* 调用 `pics.initialize()` 初始化PIC。它已经将相关的IO操作帮我们干完了。
* 接下来通过 `write_masks` 屏蔽掉除了键盘中断以外的所有中断。


{% hint style="warning" %}
**不屏蔽其他中断会怎样呢？**

如果不屏蔽其他中断，那么当打开中断的那一刻，你就会发现内核因为Double Fault而立刻panic了。

为什么会这样呢，因为当我们在BIOS里面的时候，被初始化的外设不只是键盘，还有定时器等等外设，BIOS也要用它们与外设进行通信的。

我们现在除了键盘以外什么外部中断都没有配置，但是定时器在BIOS里面是默认启用的。CPU找不到定时器中断处理程序，然后……你懂的：）
{% endhint %}


```rust
// src/traps/pic.rs
use pic8259::ChainedPics;

pub const PIC1_OFFSET: u8 = 32;
pub const PIC2_OFFSET: u8 = PIC1_OFFSET + 8;

pub static PICS: spin::Mutex<ChainedPics> =
    spin::Mutex::new(unsafe { ChainedPics::new(PIC1_OFFSET, PIC2_OFFSET) });

pub fn init() {
    let mut pics = PICS.lock();
    unsafe {
        pics.initialize();

        // Mask all interrupts except keyboard.
        pics.write_masks(0xfd, 0xff);
    }
}

```

## 设置键盘

### 键盘模块与键盘中断设置

我们新建一个键盘 `keyboard` 模块在 `dev` 子模块下，在这里放键盘相关的逻辑：

```
./src/dev
├── display
│   ├── mod.rs
│   └── vga.rs
├── keyboard
│   └── mod.rs
└── mod.rs
```

我们在里面首先定义一个键盘缓冲区。但是手写缓冲区未免也太复杂了。

幸运的是，有个 `heapless` crate为我们提供了各种方便的数据结构，不仅能够在没有内存分配的环境下使用，而且使用起来和标准库几乎没有区别。让我们把它引进来：

```toml
[dependencies]
heapless = "0.9.4"
```

然后我们定义一个键盘缓冲区，它是一个基于双端队列实现的环形缓冲区：

```rust
// src/dev/keyboard/mod.rs
pub static KEYBOARD_RX_QUEUE_SIZE: usize = 64;

pub static KEYBOARD_RX_QUEUE: spin::Mutex<heapless::Deque<u8, KEYBOARD_RX_QUEUE_SIZE>> =
    spin::Mutex::new(heapless::Deque::new());
```

有了环形缓冲区后，我们在中断中就能够将键盘扫描码放入缓冲区等待处理了。我们在 `traps::interrupts` 中增加键盘中断的实现。这段代码做了几件事：

* 从固定端口 `0x60` 去读键盘扫描码；
* 尝试将扫描码放到缓冲区的队尾。如果缓冲区已满，扫描码会丢失。
* 最后记得通知一下PIC：键盘中断处理完毕。[不然PIC还会以为我们还在处理中断，下一个键盘中断是处理不了的](https://os.phil-opp.com/zh-CN/hardware-interrupts/#jie-shu-zhong-duan)。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/traps/interrupts.rs
use x86_64::structures::idt::InterruptStackFrame;

use crate::{
    dev::keyboard::KEYBOARD_RX_QUEUE,
    traps::{IrqNums, pic::PICS},
};

pub extern "x86-interrupt" fn on_keyboard_interrupt(_frame: InterruptStackFrame) {
    let scancode = unsafe { crate::dev::inb(0x60) };
    let mut keyboard_rx_queue = KEYBOARD_RX_QUEUE.lock();

    let _ = keyboard_rx_queue.push_back(scancode);

    unsafe {
        PICS.lock()
            .notify_end_of_interrupt(IrqNums::Keyboard.as_u8())
    };
}

```

{% endcode %}

最后别忘了在IDT中添加键盘中断的条目。键盘中断对应的是33号中断，但我们不要把它硬编码进去；我们用一个枚举来存特定的中断号。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/traps/mod.rs
#[repr(u8)]
#[derive(Debug, Clone, Copy)]
pub enum IrqNums {
    Keyboard = 33,
}

impl IrqNums {
    pub fn as_u8(&self) -> u8 {
        *self as u8
    }
}

static IDT: spin::LazyLock<InterruptDescriptorTable> = spin::LazyLock::new(|| {
    let mut idt = InterruptDescriptorTable::new();
    idt.breakpoint.set_handler_fn(exceptions::on_breakpoint);
    unsafe {
        idt.double_fault
            .set_handler_fn(exceptions::on_double_fault)
            .set_stack_index(0)
    };
    idt[IrqNums::Keyboard.as_u8()].set_handler_fn(interrupts::on_keyboard_interrupt);
    idt
});
```

{% endcode %}

### 试试键盘输入

差不多了！我们在主函数里面尝试轮询键盘缓冲区，看看我们的扫描码里面有什么东西：

最后别忘了启动中断，我们在启动代码里面把中断关了——不然键盘按什么都没有反应的。

```rust
pub extern "C" fn main() {
    println!("Hello world is back!");

    traps::init();

    // Enable interrupts after all initializations are completed.
    x86_64::instructions::interrupts::enable();

    loop {
        let sc = KEYBOARD_RX_QUEUE.lock().pop_front();
        if let Some(sc) = sc {
            println!("scan code: {:#x}", sc);
        }
    }
}
```

试试！编译，运行。但结果我们无论怎么按键盘都没有反应……

## 解决键盘死锁

为什么没有反应呢，因为中断实际上是一种异步逻辑。当我们在轮询键盘缓冲区的时候，就会出现这种场景：

* 主函数正在暴力轮询键盘缓冲区，而每次访问缓冲区都尝试拿缓冲区的锁；
* 当我们按下按键时，进入了键盘中断，中断里面尝试将扫描码入队，但也要拿缓冲区的锁；
* 但是锁已经被主函数持有，要等到键盘中断结束后主函数才会释放锁；然后……就死锁了。

实际上键盘缓冲区是一种临界资源，在主函数里面访问缓冲区的代码是临界区。于是解决方法就很简单了——只需要在主函数访问缓冲区时，添加临界区保护代码即可。

目前我们是单核单线程有中断，实现临界区的方法很简单——只需要在读缓冲区时关闭中断即可：

`without_interrupts` 能够让一个闭包代码在无中断条件下运行。我们就用它来实现简易的临界区吧：）

需要注意的是，临界区的代码应当尽可能简短，以防止其他中断的处理延迟增加，这样就影响系统的实时性了。

```rust
use x86_64::instructions::interrupts::without_interrupts;
pub extern "C" fn main() {
    println!("Hello world is back!");

    traps::init();

    // Enable interrupts after all initializations are completed.
    x86_64::instructions::interrupts::enable();

    loop {
        let sc = without_interrupts(|| KEYBOARD_RX_QUEUE.lock().pop_front());
        if let Some(sc) = sc {
            println!("scan code: {:#x}", sc);
        }
    }
}
```

现在应该可以了。我们按几下键盘上的 `A` 键看看。键盘在按键按下和松开的时候都会发送一个扫描码（至于为什么，这个后面再说）。

![](assets/cpt2_keyboard_input/keyboard-demo.gif)

## 解析键盘扫描码

我们都知道在世界的不同地方，键盘的布局一般都不同。比如，中文的键盘一般是采用美式键盘布局，而在其他地方（比如日本）就和美式键盘不一样了：比如说，在下面的图中，我们可以看到：在数字键2的上方不是 `@` 而是 `"` 。

![](assets/cpt2_keyboard_input/jis-keyboard-layout.png)

日本JIS键盘布局。图片来源：[https://toolbase.cc/zh/hardware/standards/keyboard](https://toolbase.cc/zh/hardware/standards/keyboard)

根据不同的键盘布局翻译扫描码是一件很费时的事情。好在有个 `pc-keyboard` 的库已经做好了这些工作：

```toml
[dependencies]
pc-keyboard = "0.9.0"
```

为了实现扫描码转义，我们实现一个能将扫描码转换为字符的函数。这段代码是仿照 blog_os 写的，只不过把扫描码转义的逻辑放到了主函数里面。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/dev/keyboard/mod.rs
use pc_keyboard::{DecodedKey, HandleControl, PS2Keyboard, ScancodeSet1, layouts};

static KEYBOARD: spin::Mutex<PS2Keyboard<layouts::Us104Key, ScancodeSet1>> =
    spin::Mutex::new(PS2Keyboard::new(
        ScancodeSet1::new(),
        layouts::Us104Key,
        HandleControl::Ignore,
    ));

/// Try decode a keyboard scancode to char. Raw key returns `None` for now.
pub fn try_decode_scancode(sc: u8) -> Option<char> {
    let mut kbd = KEYBOARD.lock();

    if let Ok(Some(ev)) = kbd.add_byte(sc) {
        if let Some(key) = kbd.process_keyevent(ev) {
            match key {
                DecodedKey::RawKey(_) => return None,
                DecodedKey::Unicode(c) => return Some(c),
            }
        }
    }

    None
}

```

{% endcode %}

最后我们修改主函数，试试读取到扫描码以后把它对应的字符输出到显示器上！

为了节约一点计算机资源，如果没有键盘输入，我们就用一个 `hlt` 指令等待有中断在继续进行。这样，我们就不用每次都暴力轮询键盘缓冲区了。

{% code expandable="true" lineNumbers="true" %}

```rust
pub extern "C" fn main() {
    println!("Hello world is back!");

    traps::init();

    // Enable interrupts after all initializations are completed.
    x86_64::instructions::interrupts::enable();

    loop {
        let sc = without_interrupts(|| KEYBOARD_RX_QUEUE.lock().pop_front());
        if let Some(sc) = sc {
            dev::keyboard::try_decode_scancode(sc).and_then(|ch| {
                print!("{}", ch);
                Some(())
            });
        } else {
            x86_64::instructions::hlt();
        }
    }
}
```

{% endcode %}

试一试！尝试在键盘上输入一些什么东西：

![](assets/cpt2_keyboard_input/keyboard-typing-demo.gif)

## 简易人机交互

### 支持更多控制按键

现在我们有了键盘输入了。但是我们只能输入英文字符，还是太不好用了（笑）。现在我们就来完善键盘扫描码解析。

我们定义一个按键的枚举 `Key` ，用它来存我们简易终端中可用的字符：我们目前先实现退格（Backspace）和方向键的解析：

```rust
// src/dev/keyboard/mod.rs
/// A decoded key the console cares about.
pub enum Key {
    Char(char),
    Backspace,
    Left,
    Right,
    Up,
    Down,
}
```

接下来修改键盘扫描码解析的函数，让它返回 `Option<Key>` 而不是 `Option<char>`：

```rust
pub fn try_decode_scancode(sc: u8) -> Option<Key> {
    let mut kbd = KEYBOARD.lock();

    if let Ok(Some(ev)) = kbd.add_byte(sc) {
        if let Some(key) = kbd.process_keyevent(ev) {
            return match key {
                // The US layout decodes backspace to '\u{8}'.
                DecodedKey::Unicode('\u{8}') => Some(Key::Backspace),
                DecodedKey::Unicode(c) => Some(Key::Char(c)),
                DecodedKey::RawKey(KeyCode::ArrowLeft) => Some(Key::Left),
                DecodedKey::RawKey(KeyCode::ArrowRight) => Some(Key::Right),
                DecodedKey::RawKey(KeyCode::ArrowUp) => Some(Key::Up),
                DecodedKey::RawKey(KeyCode::ArrowDown) => Some(Key::Down),
                DecodedKey::RawKey(_) => None,
            };
        }
    }
    None
}
```

在主函数的主循环中，我们同步更新键盘按键处理的逻辑：

- 按下退格键实现发送一个 `\b` 字符，同时终端后退一格；
- 按下方向键移动VGA显示器上的光标；

{% code expandable="true" lineNumbers="true" %}

```rust
pub extern "C" fn main() {
    // vga init, traps init and print hello world...

    loop {
        let sc = x86_64::instructions::interrupts::without_interrupts(|| {
            dev::keyboard::KEYBOARD_RX_QUEUE.lock().pop_front()
        });
        if let Some(sc) = sc {
            match dev::keyboard::try_decode_scancode(sc) {
                Some(Key::Char(c)) => print!("{}", c),
                Some(Key::Backspace) => print::backspace(),
                Some(Key::Left) => vga::move_cursor(-1, 0),
                Some(Key::Right) => vga::move_cursor(1, 0),
                Some(Key::Up) => vga::move_cursor(0, -1),
                Some(Key::Down) => vga::move_cursor(0, 1),
                None => {}
            }
        } else {
            x86_64::instructions::hlt();
        }
    }
}
```

{% endcode %}

### 退格键动作

为了实现按下退格键在不同终端下的显示效果，我们在 `print` 框架中提供一个 `backspace()` 接口，用于模拟发送退格键的情况。在里面，分别对串口和VGA进行处理。

在输入一个退格键时：对于串口终端来说，我们需要发送 `Backspace + ' ' + Backspace` ，在终端里面看起来才是退格；

```rust
// src/print.rs
/// Erase the last console cell on both serial and VGA.
pub fn backspace() {
    if !crate::dev::display::vga::backspace() {
        return;
    }

    // A terminal erases the previous glyph on BS, space, BS.
    let printer = Printer;
    for byte in [0x08, b' ', 0x08] {
        printer.write_serial(byte);
    }
}
```

对于VGA来说：光标左移一格。到行首就往上一行。

```rust
// src/dev/display/vga.rs
/// Move the cursor one cell left and erase that cell. Returns false when the
/// cursor is already at (0, 0).
pub fn backspace() -> bool {
    let (x, y) = CURSOR.get();
    let (x, y) = if x > 0 {
        (x - 1, y)
    } else if y > 0 {
        (VGA_WIDTH - 1, y - 1)
    } else {
        return false;
    };

    put_char_at(x, y, ' ');
    CURSOR.set(x, y);
    flush_cursor_location(x, y);
    true
}
```

### 方向键动作

为了实现按下按钮时移动光标，我们在VGA模块中实现一个移动光标的函数：

```rust
// src/dev/display/vga.rs
/// Move the cursor by (dx, dy) cells, clamped to the screen edges.
pub fn move_cursor(dx: isize, dy: isize) {
    let (x, y) = CURSOR.get();
    let x = x.saturating_add_signed(dx).min(VGA_WIDTH - 1);
    let y = y.saturating_add_signed(dy).min(VGA_HEIGHT - 1);
    CURSOR.set(x, y);
    flush_cursor_location(x, y);
}
```

试试！随便按几下方向键，然后再输入几个字符看看！原来的字符应该被新输入的字符覆盖。

![](assets/cpt2_keyboard_input/output.gif)