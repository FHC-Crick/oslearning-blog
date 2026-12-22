# 物理页帧分配

我们现在拿到可用的内存区域了。接下来我们就可以实现动态内存分配了。首先我们实现一个物理页帧分配器（大小打算只支持4kiB），为以后的虚拟内存分配做准备。

## 处理可用物理内存

为了简洁考虑，我们只找内核所在的那段物理内存区域（一般是 `0x100000` 以后的部分，我们的BL将内核加载到那里的）。我们只取那一部分当可用内存。

这段代码做了两件事：

- 从内存映射中找到内核首地址 `0x100000` 所在的那一段的内存范围；并假设那一段是可用内存；如果不可用，那我们加载内核到这里怎么说得通呢：）
- 开两个变量记录可用内存区域：从内核的尾部直到内存尾部都归物理页帧分配器所有。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/mem/mod.rs
use crate::{
    BOOT_INFO_PHYS,
    bootinfo::{MemoryRegion, MemoryRegionIterator, MemoryRegionType},
    println,
};

/// Physical base of the direct map (`HIGH_BASE` in linker.ld).
pub const DIRECT_MAP_BASE: u64 = 0xFFFF_8000_0000_0000;

pub static USABLE_PHYS_MEM_START: spin::Once<PhysAddr> = spin::Once::new();
pub static USABLE_PHYS_MEM_END: spin::Once<PhysAddr> = spin::Once::new();

fn parse_mem_info() {
    // OK to unwrap here -- `BOOT_INFO_PHYS` initialized during startup.
    let bootinfo_base = DIRECT_MAP_BASE + BOOT_INFO_PHYS.get().unwrap().as_u64();
    let first_mmap = VirtAddr::new(bootinfo_base + 4);

    unsafe extern "C" {
        fn kernel_end();
    }

    println!("kernel_end: {:#x}", kernel_end as *const () as usize);

    let mut kernel_at: Option<MemoryRegion> = None;
    let kernel_end_phys = kernel_end as *const () as u64 - DIRECT_MAP_BASE;

    for tag in MemoryRegionIterator::new(first_mmap) {
        if tag.start() <= kernel_end_phys && kernel_end_phys < tag.start() + tag.size() {
            kernel_at = Some(tag);
            break;
        }
    }

    println!("kernel_at {:?}", kernel_at);
    assert_eq!(kernel_at.unwrap().typ(), MemoryRegionType::Usable);
    let usable_phys_mem_end = kernel_at.unwrap().start() + kernel_at.unwrap().size();

    USABLE_PHYS_MEM_START.call_once(|| PhysAddr::new(kernel_end_phys));
    USABLE_PHYS_MEM_END.call_once(|| PhysAddr::new(usable_phys_mem_end));

    println!(
        "Usable physical memory [{:?}, {:?})",
        USABLE_PHYS_MEM_START.get().unwrap(),
        USABLE_PHYS_MEM_END.get().unwrap()
    );
}
```

{% endcode %}

在链接器脚本 `linker.ld` 中的尾部的所有段的最后，加一个标识符 `kernel_end` 表示内核的尾地址。

这里有坑！`kernel_end` 是虚拟地址，我们需要把它转换为物理地址。这两种地址混用会出panic的。

{% code title="linker.ld" %}

```c
SECTIONS
{
    // ...

    kernel_end = .;

    ASSERT((stack_bottom & 0xFFF) == 0, "stack_bottom is not page aligned")
    ASSERT((stack_size & 0xFFF) == 0, "stack size is not a page multiple")
    ASSERT(stack_size <= 511 * 4096, "stack needs more than one page table")

    /DISCARD/ :
    {
        *(.eh_frame)
        *(.comment)
        *(.note*)
    }
}
```

{% endcode %}

如果一切顺利，应该看到输出类似于这样的东西：

```
kernel_end: 0xffff80000015b000
kernel_at Some(MemoryRegion [0x100000, 0x1ffe0000), type Usable)
Usable physical memory [PhysAddr(0x15b000), PhysAddr(0x1ffe0000))
```

## 页帧分配设计思路

内存管理是一个水很深的领域——我把握不住（笑）。虽然设计一个好的内存管理器很复杂，但是我们现在是分配页帧，不妨就用最原始的方法：用一个数组记录哪些页帧没被使用。

但是有个问题，数组得开多大呢。因为可用内存的大小是不固定的，页帧的数目也是不一定的，因此我们需要动态内存分配。但是我们就是正在实现动态内存分配啊……

为了解决这个问题，我们不妨把整个内存区域一分为二，划一块区域去存那个记录的数组就可以了。

## 位图（Bitmap）数据结构

我们当然可以使用一个 `bool` 数组来存储哪些帧有没有被使用，但是有个问题：太耗内存了：

* `bool` 只有 `true` 和 `false` 两种值，但要占1个字节的空间；也就是有7个位被浪费了；
* Rust的 `bool` 在内存中，0表示`false`，1表示`true`，剩下都是未定义行为。

为此，有个叫作位图（不是图片格式的那种位图！（笑））的东西可以优雅的解决这个问题。简单来说，它相当于一个 `bool` 数组，但是充分利用了剩下的7个位，这样一个字节就可以存储8个 `bool` 了。

### 位图定义

我们新开一个 `mem::bitmap` 结构来存储位图的定义：

```
./src/mem
├── bitmap.rs
└── mod.rs
```

在这里面，我们定义一个 `StaticBitmap` 结构，它包含两个字段：

* `len` 表示位图的长度（单位：bit），
* `container` 表示存储位图的数组（容器）。

```rust
// src/mem/bitmap.rs
pub struct StaticBitmap {
    container: &'static mut [u8],
    len: usize,
}
```

因为我们没有动态内存分配，我们将 `container` 设置为一个指向静态 `u8` 数组的引用。

我们把初始化静态位图标记为不安全 `unsafe` 的函数，因为我们要保证 `container` 的大小确实能够容纳下 `len` 个位。

```rust
impl StaticBitmap {
    pub unsafe fn from_raw(container: &'static mut [u8], len: usize) -> Self {
        Self { container, len }
    }
}
```

### 位图操作

为了实现位图的访问和修改，我们实现能够获取、置位和复位某个位的函数。如果失败（索引越界），就返回一个 `None` 。代码应该很好理解：）

{% code expandable="true" lineNumbers="true" %}

```rust
impl StaticBitmap {
     pub fn get_bit(&self, n: usize) -> Option<bool> {
        if n >= self.len {
            None
        } else {
            let (idx, bit_offset) = (n / 8, n % 8);
            Some(self.container[idx] & (1 << bit_offset) != 0)
        }
    }

    pub fn set_bit(&mut self, n: usize) -> Option<()> {
        if n >= self.len {
            None
        } else {
            let (idx, bit_offset) = (n / 8, n % 8);
            self.container[idx] |= 1 << bit_offset;
            Some(())
        }
    }

    pub fn clear_bit(&mut self, n: usize) -> Option<()> {
        if n >= self.len {
            None
        } else {
            let (idx, bit_offset) = (n / 8, n % 8);
            self.container[idx] &= !(1 << bit_offset);
            Some(())
        }
    }
}
```

{% endcode %}

此外还实现了一个置位和清零多个位的函数，这些函数在分配内存的时候有用：

这段代码的原理大致是：

* 将范围转换成一个迭代器，然后使用 `map` 对每个元素都置位/清零；
* 最后用一个 `collect()`  来返回结果：如果有一个失败就返回 `None` ，都成功就返回 `Option<()>` 。对于 `Result` 也可以这么干。这也是为什么 `set_bit` 和 `clear_bit` 的返回值是 `Option<()>` 的原因。

```rust
impl StaticBitmap {
     pub fn set_range(&mut self, start: usize, size: usize) -> Option<()> {
        (start..start + size).map(|idx| self.set_bit(idx)).collect()
    }

    pub fn clear_range(&mut self, start: usize, size: usize) -> Option<()> {
        (start..start + size).map(|idx| self.clear_bit(idx)).collect()
    }
}
```

## 物理页帧分配器

为了演示位图怎么用，我们用它来实现物理页帧分配。首先新开一个 `phys` 子模块，它里面放物理内存管理的各种逻辑：

```
./src/mem
├── bitmap.rs
├── mod.rs
└── phys
    ├── framealloc.rs
    └── mod.rs
```

`mod.rs` 里面只是 `framealloc.rs` 模块的声明，这里就不写了。

我们在 `mem::phys::framealloc` 中定义一个页帧分配器，包括可管理的第一个页帧起始地址 `start` 和一个用于管理页帧分配情况的位图 `frames`：

```rust
// src/mem/phys/framealloc.rs
use x86_64::{PhysAddr, structures::paging::PhysFrame};
#[derive(Debug)]
pub struct PhysFrameAllocator {
    /// Physical address of the first allocatable frame.
    start: PhysAddr,
    /// One bit per allocatable frame; the bitmap's own frames sit before `start`.
    frames: StaticBitmap,
}
```

### 初始化页帧分配器

初始化页帧分配器很简单，我们只需要提供可用物理地址的范围即可。它做了几件事：

* 首先算物理地址范围有多少个帧，存在 `total` 里；`PAGE_SIZE_4KIB` 是4kiB帧的页大小（4096字节）。
* 然后初始化可用内存的位图区，初始化全0（也就是所有帧都未使用）。
* 最后返回初始化后的分配器实例。注意这里的可分配页帧地址要把位图本身的地址给去掉的。

当然整个初始化函数也是 `unsafe` 的——我们必须保证给定的内存区间真的是没有被使用的。

{% code expandable="true" lineNumbers="true" %}

```rust
use crate::mem::{
    PAGE_SIZE_4KIB, bitmap::StaticBitmap, phys_to_virt
};

impl PhysFrameAllocator {
    /// # Safety
    /// `start..end` must be RAM not used by anything else; the allocator
    /// claims its leading frames for the bitmap and hands out the rest.
    pub unsafe fn new(start: PhysAddr, end: PhysAddr) -> Self {
        let total = ((end - start) / PAGE_SIZE_4KIB) as usize;
        let bitmap_bytes = total.div_ceil(8);
        let bitmap_frames = bitmap_bytes.div_ceil(PAGE_SIZE_4KIB as usize);

        // Physical memory is reached through the direct map.
        let bitmap_ptr = phys_to_virt(start);
        unsafe { core::ptr::write_bytes(bitmap_ptr.as_u64() as *mut u8, 0, bitmap_bytes) };

        Self {
            start: start + (bitmap_frames * PAGE_SIZE_4KIB as usize) as u64,
            frames: unsafe {
                StaticBitmap::from_raw(
                    core::slice::from_raw_parts_mut(bitmap_ptr.as_u64() as *mut u8, bitmap_bytes),
                    total - bitmap_frames,
                )
            },
        }
    }
}
```

{% endcode %}

最后提供一个全局初始化接口：初始化整个可用内存范围为页帧分配器所用。

```rust
use crate::mem::{USABLE_PHYS_MEM_END, USABLE_PHYS_MEM_START};

pub static PHYS_FRAME_ALLOCATOR: spin::Mutex<Option<PhysFrameAllocator>> = spin::Mutex::new(None);

pub fn init() {
    let start = USABLE_PHYS_MEM_START
        .get()
        .unwrap()
        .align_up(PAGE_SIZE_4KIB);
    let end = USABLE_PHYS_MEM_END
        .get()
        .unwrap()
        .align_down(PAGE_SIZE_4KIB);

    *PHYS_FRAME_ALLOCATOR.lock() = Some(unsafe { PhysFrameAllocator::new(start, end) });
}
```

### 页帧分配与释放

有了位图操作的基础，分配若干个页帧就很简单了：在位图中找到第一个连续 `n` 帧都没有被分配的起始索引，计算它的页帧号，然后把它返回回去。

* 首先是边界检查：如果尝试分配大于所有帧的情况，肯定是分不出来的，返回 `None` 。
* 用迭代器从位图中找能够容纳 `n` 帧的空白区域。这里 `?` 操作符的意义是：如果找到就返回第一个可行的索引，如果找不到，直接返回 `None` 。
* 如果找到（找不到的话都在 `?` 操作符的作用下直接返回了），把它标记为被使用，然后把这些页帧都清零（满足一些特殊需要），最后返回物理页帧号。

这里返回的是一个物理页帧的套壳，直接访问它可以得到分配的物理页帧的首个页帧号——下文会说。

{% code expandable="true" lineNumbers="true" %}

```rust
/// Allocates `n` contiguous fresh (zeroed) frames. The frames are returned on
/// drop of the wrapper; use `Deref` to reach the underlying range.
pub fn alloc_frames(n: usize) -> Option<RaiiPhysFrameRange> {
    PHYS_FRAME_ALLOCATOR.lock().as_mut().and_then(|fa| {
        let len = fa.frames.len();
        if n == 0 || n > len {
            return None;
        }

        let first =
            (0..=len - n).find(|&i| (i..i + n).all(|idx| fa.frames.get_bit(idx) == Some(false)))?;
        fa.frames.set_range(first, n)?;

        let addr = fa.start + (first * PAGE_SIZE_4KIB as usize) as u64;
        // The frames are handed out through the direct map, so zero them here.
        unsafe {
            core::ptr::write_bytes(
                phys_to_virt(addr).as_u64() as *mut u8,
                0,
                n * PAGE_SIZE_4KIB as usize,
            )
        };
        let start = PhysFrame::containing_address(addr);
        Some(RaiiPhysFrameRange {
            inner: PhysFrame::range(start, start + n as u64),
        })
    })
}
```

{% endcode %}

释放的逻辑也很清楚，和分配是同理的：根据给定的首帧页帧号找到对应的位图索引，然后把那块位图区域全都清零。

{% code expandable="true" lineNumbers="true" %}

```rust
/// Frees `n` frames starting at `first`. Fails for a frame outside the managed
/// range or one that is already free.
fn dealloc_frames(first: PhysFrame, n: usize) -> Option<()> {
    PHYS_FRAME_ALLOCATOR.lock().as_mut().and_then(|fa| {
        let first_addr = first.start_address();
        if n == 0 || first_addr < fa.start {
            return None;
        }
        let len = fa.frames.len();
        let idx = ((first_addr - fa.start) / PAGE_SIZE_4KIB) as usize;
        if idx > len || n > len - idx {
            return None;
        }
        // Allocated frames have their bit set, so a clear bit means a double free.
        if (idx..idx + n).any(|i| fa.frames.get_bit(i) != Some(true)) {
            return None;
        }
        fa.frames.clear_range(idx, n)?;
        Some(())
    })
}
```

{% endcode %}

### 套RAII壳，实现自动释放页帧

我们知道Rust是一个内存安全的语言——它在编译器层面会自动将未使用的内存释放，这样我们就不用担心我们用完了内存忘记释放了。

这里仿照 [rCore 的做法](https://rcore-os.cn/rCore-Tutorial-Book-v3/chapter4/4sv39-implementation-2.html#id4)，给分配出来的物理页帧范围套一层RAII的壳，我们借它来实现自动释放：

- 在初始化的过程中，我们定义一个RAII壳 `RaiiPhysFrameRange`，它是 `x86_64::structures::paging::frame::PhysFrameRange` 的包装；
- 我们实现了 `Deref` 特性，这样我们就可以直接把它当 `PhysFrameRange` 而不用再显式写一个 getter 了；
- 我们实现了 `Drop` 特性，它允许编译器在页帧使用完毕时自动释放它。

{% code expandable="true" lineNumbers="true" %}

```rust
/// RAII wrapper for a range of allocated frames: freed when dropped.
#[derive(Debug)]
pub struct RaiiPhysFrameRange {
    inner: PhysFrameRange,
}

impl Deref for RaiiPhysFrameRange {
    type Target = PhysFrameRange;

    fn deref(&self) -> &Self::Target {
        &self.inner
    }
}

impl Drop for RaiiPhysFrameRange {
    fn drop(&mut self) {
        // println!("Dropping {:?}", self.inner);
        dealloc_frames(self.inner.start, self.inner.len() as usize);
    }
}

```

{% endcode %}

## 冒烟测试

终于搭建好了。我们接下来测试我们的物理页帧分配器好不好用！

### 随便分几个页帧

```rust
// src/mem/mod.rs
pub fn init() {
    parse_mem_info();
    phys::framealloc::init();

    let frame = phys::framealloc::alloc_frames(1);
    let some_frames = phys::framealloc::alloc_frames(2);
    println!("{:?}", frame);
    println!("{:?}", some_frames);
}
```

应该看到类似于这样的输出：至少能够证明我们的自动释放在工作：）

```
Some(RaiiPhysFrameRange { inner: PhysFrameRange { start: PhysFrame[4KiB](0x16b000), end: PhysFrame[4KiB](0x16c000) } })
Some(RaiiPhysFrameRange { inner: PhysFrameRange { start: PhysFrame[4KiB](0x16c000), end: PhysFrame[4KiB](0x16e000) } })
Dropping PhysFrameRange { start: PhysFrame[4KiB](0x16c000), end: PhysFrame[4KiB](0x16e000) }
Dropping PhysFrameRange { start: PhysFrame[4KiB](0x16b000), end: PhysFrame[4KiB](0x16c000) }
```

### 快进到堆分配

#### 准备堆分配

我们已经可以分配页帧了！接下来我们为内核建立一个堆。在这个堆上，我们将实现堆分配器，这样我们就可以使用Rust的各种动态数据类型了。

为了简单考虑，我们使用 blog_os 同款 `linked_list_allocator` crate 来作为堆分配器：我们下一篇文章就来自己实现一个。

```toml
[dependencies]
linked_list_allocator = "0.10.6"
```

随后我们要在主模块 `main.rs` 里面显式指定使用 `alloc` 库，它存储着各种动态数据结构。

```rust
// src/main.rs
extern crate alloc;
```

由于是裸机内核，我们还要在 `.cargo/config.toml` 中增加 `alloc` 库的重编译：

```toml
[unstable]
build-std = ["core", "compiler_builtins", "alloc"]
```

#### 创建堆内存

我们开一个 `heap` 子模块在 `phys` 子模块下，这里存放堆内存的各种逻辑：

```
./src/mem
├── bitmap.rs
├── mod.rs
└── phys
    ├── framealloc.rs
    ├── heap.rs
    └── mod.rs
```

接下来就可以实现堆内存了；如何连接一个分配器在 [blog_os](https://os.phil-opp.com/zh-CN/heap-allocation/#fen-pei-qi-jie-kou) 说得很清楚了。这里就一笔带过：

- 首先我们需要定义一个全局分配器实例，并用 `#[global_allocator]` 标记之；
- 为它分配一段内存，然后初始化分配器。

比如说，我们为堆分配100帧的空间。注意这里我们用一个静态的 `HEAP_CONTAINER` 来存储分配的页帧信息，不然 `init` 一执行完它就被编译器释放了。

然后接下来就要和Rust的所有权系统斗智斗勇了：我们本来分配的页帧存在 `frames_for_heap` 变量的，但是我们放进 `HEAP_CONTAINER` 里了，它是通过闭包传递的，这时就发生了所有权的转移：现在我们分配的页帧的所有权就跑到 `HEAP_CONTAINER` 里面去了。而它是静态的——这样我们给堆分配的物理页帧就不会自动释放了。

唯一需要注意的是：直接访问堆内存必须通过 `HEAP_CONTAINER`而不是 `frames_for_heap` 变量了，不然Rust的所有权系统不会让编译通过的：

{% code expandable="true" lineNumbers="true" %}

```rust
// src/mem/phys/heap.rs
use alloc::boxed::Box;
use alloc::string::String;
use alloc::vec::Vec;
use linked_list_allocator::LockedHeap;

use crate::mem::phys::framealloc::RaiiPhysFrameRange;
use crate::println;

static HEAP_CONTAINER: spin::Once<RaiiPhysFrameRange> = spin::Once::new();

pub const HEAP_FRAME_SIZE: usize = 100;

#[global_allocator]
static GLOBAL_ALLOCATOR: LockedHeap = LockedHeap::empty();

pub fn init() {
    let frames_for_heap = super::framealloc::alloc_frames(HEAP_FRAME_SIZE)
        .expect("failed to allocate frames for heap, aborting.");

    HEAP_CONTAINER.call_once(|| frames_for_heap);

    let frames_for_heap = HEAP_CONTAINER.get().unwrap();

    unsafe {
        GLOBAL_ALLOCATOR.lock().init(
            crate::mem::phys_to_virt(frames_for_heap.start.start_address()).as_mut_ptr(),
            frames_for_heap.size() as usize,
        )
    };

    smoke_test();
}
```

{% endcode %}

真正的冒烟测试！我们试试使用一些动态类型看看：

预期结果：所有 `assert` 全部通过。

{% code expandable="true" lineNumbers="true" %}

```rust
fn smoke_test() {
    let a = Box::new(67);
    let b = Box::new(78);
    assert_eq!(*a, 67);
    assert_eq!(*b, 78);

    let mut some_vec = Vec::new();
    for i in 0..10 {
        some_vec.push(i);
    }
    assert_eq!(some_vec, alloc::vec![0,1,2,3,4,5,6,7,8,9]);

    let mut some_string = String::from("heap alloc");
    some_string.push_str(" worked!");
    assert_eq!(some_string, "heap alloc worked!");

    // ...

    println!("heap smoke test passed");
}
```

{% endcode %}