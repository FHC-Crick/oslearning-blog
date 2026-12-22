# 内核堆与`kmalloc`

不依赖 `linked_list_allocator` crate，自己写一个堆内存分配器出来。

在上篇文章中，我们完成了物理页帧分配器后，通过使用一个blog_os同款的 `linked_list_allocator` 快进到了堆内存分配，并写了一系列测试用例来验证我们的物理页帧分配器是正确的。接下来我们就来实现自己的堆分配吧！

为什么这篇文章有个 `kmalloc` 呢，这是源自于Linux的各种内存管理API：

| API       | 作用                                 | 物理内存由谁提供 | 用途                                    |
| --------- | ---------------------------------- | -------- | ------------------------------------- |
| `kmalloc` | 分配小块、物理地址连续的内存                     | 内核堆      | 各种动态数据结构，如`Box`、`Vec`、`String` 都在堆上分配 |
| `vmalloc` | 分配大块（主要是页帧粒度）、虚拟地址连续但是物理地址不一定连续的内存 | 物理页帧分配器  | 分配大块空间：如任务的内核栈等                       |

为了存放各种堆内存分配算法，我们开一个模块 `heapalloc` 来实现各种堆分配策略：

```
./src/mem
├── bitmap.rs
├── mod.rs
└── phys
    ├── framealloc.rs
    ├── heap.rs
    ├── heapalloc      // new
    │   ├── bump.rs
    │   └── mod.rs
    └── mod.rs
```

## 统一内存分配接口

在本文中，我们接下来要实现不同的内存分配策略。为了不改动已有的代码，这里我们就统一内存分配接口：按照 `linked_list_allocator` crate的接口实现，这样就不用改动现有任何代码。

为了指定我们现在用哪个分配器，我们用一个 `type` 别名指定它。它就像C语言的 `typedef` 一样。

最后，我们将全局内存分配器实例 `GLOBAL_ALLOCATOR` 的类型改为我们的分配器别名 `GlobalAllocator`。

```rust
// src/mem/phys/heap.rs
#[global_allocator]
static GLOBAL_ALLOCATOR: GlobalAllocator = GlobalAllocator::empty();
```

```rust
// src/mem/phys/heapalloc/mod.rs
use linked_list_allocator::LockedHeap;
pub(super) type GlobalAllocator = LockedHeap;
```

试试！预期结果：更改前后运行结果不变。

坑：我们接下来要为分配器实现 `GlobalAlloc` 特性，但是Rust不允许给另一个crate里面的数据结构实现新特性。 [Writing an OS in Rust](https://os.phil-opp.com/zh-CN/allocator-designs/#shi-xian-globalalloc) 已经帮我们踩过坑了。因此，我们需要提供一个包装类型，通过自旋锁实现内存安全与内部可变性：

`SpinLocked<T>` 是一个带锁的包装类型，它可以给任意类型 `T` 的数据加锁。为了更方便地访问内部数据，我们实现一个 `Deref` 特性来取它内部的互斥锁。

```rust
// src/mem/phys/heapalloc/mod.rs
use core::ops::Deref;
pub(super) struct SpinLocked<T>(pub spin::Mutex<T>);

impl<T> Deref for SpinLocked<T> {
    type Target = spin::Mutex<T>;

    fn deref(&self) -> &Self::Target {
        &self.0
    }
}
```

## 极简 Bump 分配器

Bump分配器是一种最快，也是最简单的内存分配思路——它只用一个指针 `next` 记录当前分配的位置，就像推土机一样一路往前，什么都不管：

- 给定内存区间 `[heap_start, heap_end)`，用一个 `next` 记录当前分配到哪里。
- 当来了一个分配大小为 `size` 的请求时：`next` 指针前移 `size`，然后返回原来的 `next`。
- 当 `next` 跑出堆内存时，说明无内存可用。

没错，就是这么简单粗暴，连回收可用内存的事情都省了（笑）

我们定义一个 `bump` 子模块来放Bump分配器：

```rust
// src/mem/phys/heapalloc/mod.rs
pub mod bump;
```

接下来定义一个Bump分配器，它由一个互斥锁包围的元数据（Metadata）区域组成：

```rust
// src/mem/phys/heapalloc/bump.rs
use crate::mem::phys::heapalloc::SpinLocked;

pub struct BumpAllocatorMeta {
    heap_start: usize,
    heap_size: usize,
    next: usize,
}

pub type BumpAllocator = SpinLocked<BumpAllocatorMeta>;
```

初始化方法如下：这里我们照例是根据 `linked_list_allocator` crate的统一接口实现：

```rust
impl BumpAllocatorMeta {
    pub const fn empty() -> Self {
        Self { heap_start: 0, heap_size: 0, next: 0 }
    }

    pub unsafe fn init(&mut self, heap_start: *mut u8, heap_size: usize) {
        self.heap_start = heap_start.addr();
        self.heap_size = heap_size;
        self.next = self.heap_start;
    }
    
}

impl BumpAllocator {
    pub const fn empty() -> Self {
        Self(spin::Mutex::new(BumpAllocatorMeta::empty()))
    }
}
```

为了实现能够接入Rust的内存分配逻辑，我们需要为其实现 `GlobalAlloc` 特性。它由两个 `alloc` 和 `dealloc` 方法，分别实现内存的分配和释放。

`layout` 参数描述了一个内存分配请求：分配的大小和内存对齐方式。我们的任务：返回一个指向分配内存的首地址的可变裸指针；没有则返回 `null_mut`。

Bump分配器做了几件事：

- 根据当前分配请求计算下一个 `next` 地址；同时做好对齐。
- 当遇到这些情况，就是没内存了：
	- 剩余的内存不能满足 `layout.align()` 的对齐要求；
	- `next` 跑出堆内存区域了；

{% code expandable="true" lineNumbers="true" %}

```rust
use core::alloc::GlobalAlloc;

unsafe impl GlobalAlloc for BumpAllocator {
    unsafe fn alloc(&self, layout: core::alloc::Layout) -> *mut u8 {
        let mut meta = self.0.lock();
        let align = layout.align();
        let aligned = match meta.next.checked_add(align - 1) {
            Some(v) => v & !(align - 1),
            None => return core::ptr::null_mut(),
        };
        let next = match aligned.checked_add(layout.size()) {
            Some(v) => v,
            None => return core::ptr::null_mut(),
        };
        if next > meta.heap_start + meta.heap_size {
            return core::ptr::null_mut();
        }
        meta.next = next;
        aligned as *mut u8
    }

    unsafe fn dealloc(&self, _ptr: *mut u8, _layout: core::alloc::Layout) {
        // Just do nothing ~(・ε・)~
    }
}
```

{% endcode %}

试试！将我们的内存分配器指向刚刚的Bump分配器。预期结果：更换前后一切正常，smoke test依旧通过。

```rust
pub type GlobalAllocator = BumpAllocator;
```

它会报一个 `linked_list_allocator` 依赖未被使用的警告。这是预期的——我们已经使用自己的分配器了。

这里剧透了一下——截图的时候已经有虚拟内存池了（笑）。但如果一切正常，应该看到 `heap smoke test passed` 之类的输出。

![](assets/cpt3_heap_and_kmalloc/file-20261220111721201.png)

## 改进一下 Bump 分配

显然刚才的Bump分配有一个很严重的问题——它只管分配而不管回收。这是Bump分配器的设计决定的，它并没有记录各个内存访问情况。如果要回收的话，只能等到所有内存都被分配过一遍以后才能回收。

我们很容易在冒烟测试中造出一个测试用例，它分配了一大堆 `Box` ，但是在Bump分配场景下，回收的时候什么都不做，可用内存很快就耗尽了。

```rust
for _ in 0..1000 {
	let mut b = Box::new([0u64; 256]);
	b[0] = 67;
	assert_eq!(b[0], 67);
}
```

```
Hello world from serial!
Entering `main()` ...
kernel_end: 0xffff800000176000
kernel_at Some(MemoryRegion [0x100000, 0x1ffe0000), type Usable)
Usable physical memory [PhysAddr(0x176000), PhysAddr(0x1ffe0000))
panicked at /Users/fhc-crick/.rustup/toolchains/nightly-aarch64-apple-darwin/lib/rustlib/src/rust/library/alloc/src/alloc.rs:699:9:
memory allocation of 8000 bytes failed
```

有没有什么改进的办法呢？当然有——比如说，我们可以将一段可用内存分成若干个小块的内存池，然后每一段内存池里面都做Bump分配。这样，对于一次性分配一些较小的内存 `Box` ，这些 `Box` 又有很多个的情况下，我们就有机会把他们全部都释放掉了。

### 多内存池Bump分配

我们新开个子模块来放带有内存池的Bump分配：

```rust
// src/mem/phys/heapalloc/mod.rs
pub mod splitbump;
```

拆分成若干个内存池的Bump分配器的元数据是这样：比如说，我们将可用内存区域分成`1000`个内存池。

```rust
// src/mem/phys/heapalloc/splitbump.rs
pub const MEMPOOLS_CNT: usize = 1000;
pub struct SplitBumpAllocatorMeta {
    pools: [Pool; MEMPOOLS_CNT],
}

pub type SplitBumpAllocator = SpinLocked<SplitBumpAllocatorMeta>;
```

初始化内存池的接口如下，很简单：

- 将可用内存平均分为 `MEMPOOLS_CNT` 个内存池；
- 设置每个内存池的首地址和大小，然后初始化Bump指针为首地址。

{% code expandable="true" lineNumbers="true" %}

```rust
impl Pool {
    const EMPTY: Self = Self { next: 0, start: 0, end: 0 };
}

#[allow(dead_code)]
impl SplitBumpAllocatorMeta {
    pub const fn empty() -> Self {
        Self { pools: [Pool::EMPTY; MEMPOOLS_CNT] }
    }

    pub unsafe fn init(&mut self, heap_start: *mut u8, heap_size: usize) {
        let pool_size = heap_size / MEMPOOLS_CNT;
        let base = heap_start.addr();
        for (i, pool) in self.pools.iter_mut().enumerate() {
            let start = base + i * pool_size;
            *pool = Pool { next: start, start, end: start + pool_size };
        }
    }
}

#[allow(dead_code)]
impl SplitBumpAllocator {
    pub const fn empty() -> Self {
        Self(spin::Mutex::new(SplitBumpAllocatorMeta::empty()))
    }
}
```

{% endcode %}

### 定义一个内存池

一个内存池由以下字段描述：首地址、大小，以及用于Bump分配的 `next` 指针。

```rust
#[derive(Clone, Copy)]
struct Pool {
    next: usize,
    start: usize,
    end: usize,
}
```

对于一个内存池，我们也仿照 `GlobalAlloc` 的trait来实现Bump分配器。它与原始的Bump分配几乎没有任何区别。

{% code expandable="true" lineNumbers="true" %}

```rust
impl Pool {
    const EMPTY: Self = Self { next: 0, start: 0, end: 0 };

    fn try_alloc(&mut self, layout: Layout) -> *mut u8 {
        let align = layout.align();
        let aligned = match self.next.checked_add(align - 1) {
            Some(v) => v & !(align - 1),
            None => return null_mut(),
        };
        let next = match aligned.checked_add(layout.size()) {
            Some(v) => v,
            None => return null_mut(),
        };
        if next > self.end {
            return null_mut();
        }
        self.next = next;
        aligned as *mut u8
    }
}
```

{% endcode %}

有时会出现内存池本身的大小都容纳不下分配请求的情况。我们提供一个函数来判断内存池本身能否容下一个请求：

```rust
impl Pool {
    /// Whether `layout` would fit in this pool after rewinding it to the start.
    fn fits_fresh(&self, layout: Layout) -> bool {
        let align = layout.align();
        match self.start.checked_add(align - 1) {
            Some(v) => {
                let aligned = v & !(align - 1);
                aligned
                    .checked_add(layout.size())
                    .is_some_and(|end| end <= self.end)
            }
            None => false,
        }
    }
}
```
### 内存分配逻辑

将内存拆分为内存池后，当来一个内存分配请求时，我们遍历每个内存池，尝试根据给定的 `layout` 请求分一个内存出来。

当所有内存都不可用的时候，触发内存回收机制：

- 尝试遍历所有内存池，并通过修改 `next` 为开头的方式回收内存池里的所有可用内存；
- 回收过以后，再次尝试内存分配。再分不出来就是真分不出来了。

{% code expandable="true" lineNumbers="true" %}

```rust
unsafe impl GlobalAlloc for SplitBumpAllocator {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        let mut meta = self.0.lock();

        for pool in meta.pools.iter_mut() {
            let ptr = pool.try_alloc(layout);
            if !ptr.is_null() {
                return ptr;
            }
        }

        // No pool has room left: rewind all pools so a new sweep starts.
        // Old pointers from the previous sweep now alias new allocations.
        if !meta.pools.iter().any(|pool| pool.fits_fresh(layout)) {
            return null_mut();
        }
        for pool in meta.pools.iter_mut() {
            pool.next = pool.start;
        }

        for pool in meta.pools.iter_mut() {
            let ptr = pool.try_alloc(layout);
            if !ptr.is_null() {
                return ptr;
            }
        }
        null_mut()
    }
}
```

{% endcode %}

## 固定块大小分配器

既然我们能够将内存分成若干个大小的内存块，那我们为什么不干脆直接管理这些内存块呢？

于是我们可以实现又一种内存分配策略：将内存分成若干个固定大小的块，然后像物理页帧分配一样，用一个位图管理这些块。

顺带一提，这是正点原子（Alientek） STM32单片机的教程中使用的内存管理策略。详情可以Google之 ：）

照例，新开模块：

```rust
// src/mem/phys/heapalloc/mod.rs
pub mod fixedblock;
```

我们定义一个固定块大小分配器，将内存分配为16字节的块：然后再新开一个位图结构管理它。道理和物理页帧分配的时候是一样的。坏消息是：

- 位图本身要占用一部分内存；
- 由于分出来的地址是块的首地址，如果一个未被使用的内存属于一个已经被分出去的块，那么这段未被使用的内存在块被释放之前都不可用，也就是说这样会丢掉一部分内存（产生了内部碎片）。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/mem/phys/heapalloc/fixedblock.rs
use crate::mem::bitmap::StaticBitmap;
use crate::mem::phys::heapalloc::SpinLocked;

pub const BLOCK_SIZE: usize = 16;

pub struct FixedBlockAllocatorMeta {
    heap_start: usize,
    blocks: StaticBitmap,
}

pub type FixedBlockAllocator = SpinLocked<FixedBlockAllocatorMeta>;

impl FixedBlockAllocatorMeta {
    pub const fn empty() -> Self {
        Self { heap_start: 0, blocks: StaticBitmap::empty() }
    }

    /// # Safety
    /// `heap_start..heap_start + heap_size` must be unused RAM. The leading
    /// blocks hold the bitmap; the rest are handed out.
    pub unsafe fn init(&mut self, heap_start: *mut u8, heap_size: usize) {
        let total = heap_size / BLOCK_SIZE;
        let bitmap_bytes = total.div_ceil(8);
        let bitmap_blocks = bitmap_bytes.div_ceil(BLOCK_SIZE);

        let bitmap_ptr = heap_start as *mut u8;
        unsafe { core::ptr::write_bytes(bitmap_ptr, 0, bitmap_bytes) };

        let slice = unsafe { core::slice::from_raw_parts_mut(bitmap_ptr, bitmap_bytes) };
        self.blocks = unsafe { StaticBitmap::from_raw(slice, total - bitmap_blocks) };
        self.heap_start = heap_start.addr() + bitmap_blocks * BLOCK_SIZE;
    }
}

impl FixedBlockAllocator {
    pub const fn empty() -> Self {
        Self(spin::Mutex::new(FixedBlockAllocatorMeta::empty()))
    }
}
```

{% endcode %}

分配逻辑和物理页帧一样：

- 根据 `layout` 的大小计算出占用的块数；
- 尝试找一块没有被分配的、能够容纳下 `layout` 的连续块并分配之。
- 对齐检查：我们分出来的内存一定是按块大小对齐；如果对齐要求超出了这个范围，为了简单考虑直接拒绝这个请求。其实它也可以在找块的时候处理这个问题，但这会引入额外的复杂度（其实就是我懒（笑））。

```rust
unsafe impl GlobalAlloc for FixedBlockAllocator {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        // shortcut: alignment is capped at BLOCK_SIZE, upgrade to over-aligned block splitting if >16-byte alignment is needed
        if layout.align() > BLOCK_SIZE {
            return null_mut();
        }
        let n = layout.size().max(1).div_ceil(BLOCK_SIZE);
        let mut meta = self.0.lock();
        let len = meta.blocks.len();
        if n > len {
            return null_mut();
        }
        let first = (0..=len - n)
            .find(|&i| (i..i + n).all(|idx| meta.blocks.get_bit(idx) == Some(false)));
        let Some(first) = first else { return null_mut() };
        meta.blocks.set_range(first, n);
        (meta.heap_start + first * BLOCK_SIZE) as *mut u8
    }
}
```

释放逻辑：

- 根据首地址和 `layout` 的大小计算出块首地址和大小；
- 将那区域的位图全部清空，标记为未被使用。

{% code expandable="true" lineNumbers="true" %}

```rust
unsafe impl GlobalAlloc for FixedBlockAllocator {
    unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
        if layout.align() > BLOCK_SIZE {
            return;
        }
        let mut meta = self.0.lock();
        let addr = ptr.addr();
        if addr < meta.heap_start {
            return;
        }
        let idx = (addr - meta.heap_start) / BLOCK_SIZE;
        let n = layout.size().max(1).div_ceil(BLOCK_SIZE);
        let len = meta.blocks.len();
        if idx > len || n > len - idx {
            return;
        }
        meta.blocks.clear_range(idx, n);
    }
}

```

{% endcode %}