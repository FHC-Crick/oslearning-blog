# VGA 文本显示


通过直接写入VGA缓冲区，将日志显示在屏幕上。

## 显示缓冲区

x86_64在32/64位模式下为我们准备了一个VGA字符模式的硬件缓冲区。好消息是，这段缓冲区是内存映射IO的，我们可以像访问普通内存一样访问它。这样实现显示就非常简单了：）

在VGA字符模式下，显示器可以容纳下80行25列的字符。

缓冲区的首地址是 `0xb8000` ，每一个字符用一个 `u16` 表示，低8位表示字符的ASCII码，高8位表示字符的颜色。字符颜色的定义可以在[这里](https://os.phil-opp.com/zh-CN/vga-text-mode/#yan-se)找到。

比如说： `0x0f21` 表示一个黑底白字的感叹号 `!` 。为了简单考虑（其实就是我懒（笑），我们这里将所有字符全都设置为黑底白字，不考虑颜色的问题。

为了描述一个显示器缓冲区，我们在 `dev` 下建立一个子模块 `display` 用于实现显示的操作。在这个子模块下，我们创建一个 `vga` 表示VGA字符模式的显示屏。目前显示器只支持一种，以后等我们有了帧缓冲以后，我们会将它抽象为一个通用的显示层：）

`display` 模块的布局是这样：

```
./src/dev/display
├── mod.rs
└── vga.rs
```

`display` 的代码很简单，声明 `vga` 子模块，并提供一个“坐标”的定义——这个我们以后实现通用显示终端的时候会用到它，这里先放在这。

```rust
// src/dev/display/mod.rs
pub mod vga;
use core::sync::atomic::{AtomicUsize, Ordering};

/// Character-cell cursor position. Atomics let an interrupt handler print
/// without taking a lock that the interrupted code might already hold.
pub struct Point(pub AtomicUsize, pub AtomicUsize);
```

可以看到我们坐标的两个元素 `(x, y)` 不是普通的 `usize` 而是 `AtomicUsize` ，这表明它是一个原子的 `usize` ，对它的各种修改操作都属于原子操作。

”原子“操作是一种全或无的操作——这些操作要么全都做完，要么什么都不做。我们会在后面有了多任务和任务同步和互斥以后，再来详细地讲它。这里就把它看作一个 `usize` 即可。

blog_os 原文是用了一个自旋的互斥锁 `spin::Mutex` 来实现一个全局可变的变量。这里没有采用它而是使用了原子变量。使用它的几个优点：

* 它是不依赖锁的，这样我们就可以在中断中输出东西，而不用担心死锁。[这里有VGA中断输出引发死锁的例子。](https://os.phil-opp.com/zh-CN/hardware-interrupts/#si-suo)
* 它有”内部可变性“，允许我们在持不可变引用时安全修改其内部数据（这对于我们记录光标位置坐标的全局变量来说非常重要）。


> 为什么要用原子的 `usize` 呢？
> 
> 虽然我们的确可以定义一个全局可变的变量（ `static mut` ），但是全局可变的变量在多线程环境下可能导致数据竞争（虽然我们现在还没有”线程“这个概念）。
> 
> 由于Rust的内存安全和线程安全特性，对于这个变量的所有写操作都被认为是不安全 `unsafe` 的，这在Rust中是一种极其不优雅的做法（[参考这里](https://os.phil-opp.com/zh-CN/vga-text-mode/#yan-chi-chu-shi-hua)）。在最新（至少是2024版以后）的Rust中，即使加了 `unsafe`，编译器默认也不会让编译通过。
> 
> 为了解决这个问题，Rust提供了一种叫作“内部可变性（interior mutability）”的机制：它允许我们在持有对一个变量的不可变引用的情况下安全地修改变量的内部数据。很多数据结构（如各种锁、原子数据结构）都是基于内部可变性的，以确保数据能够被安全地修改。有关内部可变性的更多内容可以 [参考这里](https://doc.rust-lang.net.cn/stable/reference/interior-mutability.html)。


接下来我们提供坐标的getter和setter方法。我们来对原子变量有个初步的认识：

* 原子变量是通过 `load` 方法进行读取，`store` 方法赋值。
* 这个 `Ordering` 参数我们暂时不管，使用 `Ordering::Relaxed` 即可。我们以后会讲它的。

```rust
impl Point {
    pub const fn new(x: usize, y: usize) -> Self {
        Self(AtomicUsize::new(x), AtomicUsize::new(y))
    }

    pub fn get(&self) -> (usize, usize) {
        (
            self.0.load(Ordering::Relaxed),
            self.1.load(Ordering::Relaxed),
        )
    }

    pub fn set(&self, x: usize, y: usize) {
        self.0.store(x, Ordering::Relaxed);
        self.1.store(y, Ordering::Relaxed);
    }
}
```

## 在指定位置上输出字符

在指定位置输出字符非常简单。首先我们定义显示屏的宽高和缓冲区首地址：

注意这里是 `0xFFFF8000000B8000` 而不是 `0xB8000`，因为我们的内核在64位模式下是在虚拟地址上运行的，我们将物理内存直接通过加一个偏移量的方式映射到虚拟内存上了。

如果直接访问的物理地址，会直接报错重启的：）

```rust
// src/dev/display/vga.rs

pub const VGA_BUFFER: *mut u16 = 0xFFFF8000000B8000 as *mut u16;
pub const VGA_WIDTH: usize = 80;
pub const VGA_HEIGHT: usize = 25;
```

有了这些以后，输出一个字符就非常简单了。这段代码中：

* 首先判断字符 `ch` 是否ASCII可打印。如果不是，输出一个黑框框（它被硬编码为 `0xfe` ）替代之；
* 写入缓冲区的对应位置：低8位ASCII，高8位颜色：黑底白字无闪烁。

```rust
/// Put a char to given (x, y). Do nothing if (x, y) is outside the display.
pub fn put_char_at(x: usize, y: usize, ch: char) {
    // Check if (x, y) is inside the display range.
    if !(0..VGA_WIDTH).contains(&x) || !(0..VGA_HEIGHT).contains(&y) {
        return;
    }

    // Find `ch`'s ascii code. If not ascii printable, print a ■ instead.
    let b = if ch.is_ascii_graphic() || ch == ' ' {
        ch as u16
    } else {
        0xfeu16
    };

    unsafe {
        VGA_BUFFER
            .add(y * VGA_WIDTH + x)
            .write_volatile(0x0fu16 << 8 | b)
    };
}
```

好了，已经可以用了：）在主函数输出点什么东西看看！

```rust
use crate::dev::display::vga;
pub extern "C" fn main() {
    vga::put_char_at(0, 0, 'H');
    vga::put_char_at(1, 0, '字');
}
```

预期结果：屏幕左上角输出 `H■` ，会覆盖我们原来在启动代码输出的颜文字。

因为“字”不是ASCII可打印的，因此它会显示一个黑框框作为占位符：

![](https://2584734483-files.gitbook.io/~/files/v0/b/gitbook-x-prod.appspot.com/o/spaces%2FX2mP6uFravWIfShAZR7k%2Fuploads%2FdfWeIYasyYbFTwQxGJmE%2F%E5%9B%BE%E7%89%87.png?alt=media&token=386d4557-6cb4-4e1b-8a5b-45d8d792e189)

## 实现光标移动

有时候我们希望实现一个类似于光标的东西，这样就能标示我们目前的字符输入（输出）的位置指向的是哪个字符。

VGA硬件提供了一个 CRT控制（CRTC）寄存器组，其中

* 偏移量 `0x0f` 的寄存器为光标位置的 低位；
* 偏移量 `0x0e` 的寄存器为高位；
* 这里的“位置”指的是一维坐标，因此我们还要把二维转换为一维；

为了访问CRTC寄存器，我们需要做两件事：

* 首先向 CRTC 索引寄存器（默认是 `0x3d4` 端口）写入待读/写的寄存器偏移量；
* 当我们写 `0x3d5` 端口的时候，往对应偏移量写值；读的时候就相当于读值。

以下代码实现将光标设置到给定的 `(x, y)` 位置。首先转换为一维坐标，最后写入各种寄存器即可：

```rust
/// Flush VGA hardware cursor blink location.
fn flush_cursor_location(x: usize, y: usize) {
    let pos = (y * VGA_WIDTH + x) as u16;
    unsafe {
        // CRTC index register / data register, cursor location low then high.
        crate::dev::outb(0x3d4, 0x0f);
        crate::dev::outb(0x3d5, pos as u8);
        crate::dev::outb(0x3d4, 0x0e);
        crate::dev::outb(0x3d5, (pos >> 8) as u8);
    }
}
```

为了实现记录当前光标位置，我们定义一个全局变量来记录它：

```rust
use super::Point;
static CURSOR: Point = Point::new(0, 0);
```

有了当前光标位置的全局变量后，就可以实现在光标位置输出字符了：

* 首先处理回车换行：如果是回车换行，分别进行特判；
* 普通字符的话：就在当前位置输出字符，光标右移；当一行显示完后，切下一行；
* 如果一列也显示完，就滚屏，把每行都往上顶一行。

```rust
/// Put a char to cursor location.
pub fn put_char(ch: char) {
    let (mut x, mut y) = CURSOR.get();
    match ch {
        '\n' => {
            x = 0;
            y += 1;
        }
        '\r' => x = 0,
        _ => {
            put_char_at(x, y, ch);
            x += 1;
            // Wrap to the next line when the right edge is passed.
            if x >= VGA_WIDTH {
                x = 0;
                y += 1;
            }
        }
    }

    // Keep the cursor on screen; a newline on the last row scrolls one line.
    if y >= VGA_HEIGHT {
        scroll();
        y = VGA_HEIGHT - 1;
    }

    CURSOR.set(x, y);
    flush_cursor_location(x, y);
}
```

滚屏的逻辑很简单：每一行往上顶一行，最后一行设为空行（填满空格字符即可）：`core::ptr::copy` 就相当于C语言的 `memcpy` 函数。

```rust
/// Move every line up by one and clear the last line.
fn scroll() {
    for y in 1..VGA_HEIGHT {
        unsafe {
            core::ptr::copy(
                VGA_BUFFER.add(y * VGA_WIDTH),
                VGA_BUFFER.add((y - 1) * VGA_WIDTH),
                VGA_WIDTH,
            );
        }
    }
    for x in 0..VGA_WIDTH {
        unsafe {
            VGA_BUFFER
                .add((VGA_HEIGHT - 1) * VGA_WIDTH + x)
                .write_volatile(0x0f20u16)
        };
    }
}
```

## 初始化显示屏

我们的启动代码实际上在VGA有输出的（就是 \(^o^)/ 那个颜文字）。为了不让输出之间“相互打架”，我们实现一个初始化VGA显示器的函数：清空整个屏幕，将光标移到左上角。

```rust
/// Move cursor to (0, 0) and flush screen to all black.
pub fn init() {
    for y in 0..VGA_HEIGHT {
        for x in 0..VGA_WIDTH {
            put_char_at(x, y, ' ');
        }
    }
    CURSOR.set(0, 0);
    flush_cursor_location(0, 0);
}
```

最后在 `start_rust_kernel` 里调用这个初始化函数：

```rust
// src/main.rs
use crate::dev::display::vga;
#[unsafe(no_mangle)]
pub extern "C" fn start_rust_kernel(mbi_magic: u32, mbi_base: u64) {
    vga::init();
    main();
}
```

## 将字符串输出到屏幕上

因为我们的 `println!` 框架是只需要提供一个输出字符的函数就可以用的，我们只要在串口输出字符的时候，将字符同步输出到显示器，就能实现将字符串显示在屏幕上了！

```rust
// src/print.rs
impl Printer {
    fn write_byte(&mut self, byte: u8) {
        // COM1 is already initialized by startup.asm.  Poll LSR bit 5
        // (transmitter holding register empty) and then write the byte.
        unsafe {
            while (crate::dev::inb(COM1_BASE + 5) & 0x20) == 0 {}
            crate::dev::outb(COM1_BASE, byte);
        }
        crate::dev::display::vga::put_char(byte as char);
    }
}
```

试一试！现在 `main` 函数里面的 `Hello world is back` 等等什么信息应该也能在屏幕上正常显示了：

![](https://2584734483-files.gitbook.io/~/files/v0/b/gitbook-x-prod.appspot.com/o/spaces%2FX2mP6uFravWIfShAZR7k%2Fuploads%2Fae855k660S1uUL9X3r7F%2F%E5%9B%BE%E7%89%87.png?alt=media&token=aa976e87-7e6b-472e-8cf0-c99b2003b35a)
