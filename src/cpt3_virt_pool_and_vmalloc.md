# 虚拟内存池与 `vmalloc`

上回我们实现了物理内存分配器（或者前两章的时候我们就已经快进到这里了（笑）），我们终于可以使用Rust的各种动态数据类型了。

但有一个问题，我们的内核堆一般都是比较小的（比如，我们在内核堆里面就分配了100个物理页帧而已，算起来就400kiB）的大小。有时候我们有连续分配大块内存的需求，只有堆内存的话就有点捉襟见肘了。

这里我们仿照Linux的做法：为我们的内核开一段虚拟地址池，然后直接从物理页帧分配器中分配并映射到物理内存。这样，我们就能方便地分配大块的内存了。

接下来我们创建一个 `virt` 子模块来实现虚拟内存的各种操作：

- `framealloc.rs` 实现虚拟页帧分配；
- `paging.rs` 实现分页的映射和拆除。 

```
./src/mem
├── bitmap.rs
├── mod.rs
├── phys
│   ├── framealloc.rs
│   ├── heap.rs
│   └── mod.rs
└── virt
    ├── framealloc.rs
    ├── mod.rs
    └── paging.rs
```

## 划分虚拟内存池与动态位图

我们随便找个未被映射的虚拟内存区域，把它作为我们的虚拟内存池。这段内存空间用于分配大块（页帧粒度）的内存空间用。

比如说，我们开一个4GiB的虚拟地址池看看：

```rust
// src/mem/virt/mod.rs
use x86_64::VirtAddr;

pub mod framealloc;
pub mod paging;

pub const VMALLOC_ZONE_START: VirtAddr = VirtAddr::new(0xFFFF_F000_0000_0000);
pub const VMALLOC_ZONE_END: VirtAddr = VirtAddr::new(0xFFFF_F001_0000_0000);
```

为了更方便地管理虚拟内存池，我们照例为它实现一个位图结构。但这次不同——我们已经实现堆内存了，这允许我们直接从堆上动态分配位图的容器。

我们定义一个动态位图 `Bitmap` 结构，它除了初始化以外和静态位图 `StaticBitmap` 的操作没有区别。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/mem/bitmap.rs
use alloc::{vec, vec::Vec};

/// Same interface as [`StaticBitmap`], but the storage lives on the heap.
pub struct Bitmap {
    container: Vec<u8>,
    len: usize,
}

impl Bitmap {
    /// Allocates a zeroed heap bitmap holding `len` bits.
    pub fn new(len: usize) -> Self {
        Self {
            container: vec![0; len.div_ceil(8)],
            len,
        }
    }
    
    //...
}
```

{% endcode %}

## 虚拟页帧分配器

虚拟页帧分配器的逻辑，几乎完全可以从物理页帧分配器的逻辑照搬过来：

- `start` 存起始可分配地址；
- `frames` 存使用情况位图：这里是动态位图，因为我们有堆分配了；
- 新建一个字段 `guard`：这里是一些保护页，和内核栈保护页的原理一样——如果我们是给内核任务分配栈空间的情况，我们可以用它捕获任务栈溢出。

初始化照例：指定首地址和尾地址，然后计算位图大小，初始化位图。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/mem/virt/framealloc.rs
use crate::mem::bitmap::Bitmap;
use crate::mem::virt::{VMALLOC_ZONE_END, VMALLOC_ZONE_START, paging};
use crate::mem::PAGE_SIZE_4KIB;

pub struct VirtFrameAllocator {
    /// Address of the first page in the pool.
    start: VirtAddr,
    /// One bit per pool page. An allocation of `n` usable pages sets `n + 1`
    /// bits: the guard page plus the pages the caller gets.
    frames: Bitmap,
    /// Every allocation as `(guard page, total reserved pages)`. A fault on a
    /// guard page is a bug in the caller, not a lazy-mapping request.
    guards: Vec<(usize, usize)>,
}

impl VirtFrameAllocator {
    pub fn new(start: VirtAddr, end: VirtAddr) -> Self {
        let total = ((end.as_u64() - start.as_u64()) / PAGE_SIZE_4KIB) as usize;
        Self {
            start,
            frames: Bitmap::new(total),
            guards: Vec::new(),
        }
    }
}

pub static VIRT_FRAME_ALLOCATOR: spin::Mutex<Option<VirtFrameAllocator>> = spin::Mutex::new(None);

pub fn init() {
    *VIRT_FRAME_ALLOCATOR.lock() = Some(VirtFrameAllocator::new(VMALLOC_ZONE_START, VMALLOC_ZONE_END));
}
```

{% endcode %}

### 分配虚拟页帧

逻辑和物理页帧一样：在位图里面找连续 `n+1` 个没被分配的帧。为什么是 `n+1` 个而不是 `n` 个呢，因为还有个保护页呢。

与物理页帧不同：找到后：记录保护页，然后把保护页后的那个可用虚拟帧的首地址返回出去。


{% code expandable="true" lineNumbers="true" %}

```rust
// src/mem/virt/framealloc.rs
/// Reserves `n` virtual pages in the vmalloc pool and returns the address of
/// the first usable one; the page right before it is a guard page. No physical
/// frame is touched until the memory is first accessed.
pub fn alloc_frames(n: usize) -> Option<VirtAddr> {
    VIRT_FRAME_ALLOCATOR.lock().as_mut().and_then(|fa| {
        if n == 0 {
            return None;
        }
        let total = n.checked_add(1)?;
        let len = fa.frames.len();
        if total > len {
            return None;
        }

        let first = (0..=len - total)
            .find(|&i| (i..i + total).all(|idx| fa.frames.get_bit(idx) == Some(false)))?;
        fa.frames.set_range(first, total)?;
        fa.guards.push((first, total));

        Some(fa.start + ((first + 1) * PAGE_SIZE_4KIB as usize) as u64)
    })
}
```

{% endcode %}

你可能会问一个问题：这代码不是只分配出来了虚拟页帧吗？为什么没有物理页帧的映射的步骤呢？

这里我打算实现一个懒加载的物理页帧分配，下文会讲：

- 虚拟页帧分配时只记录分配，真正使用的时候会触发Page Fault；
- 到 Page Fault 的时候就是真正用了，这时再给它映射一个物理页帧。

### 释放虚拟页帧

释放虚拟页帧的逻辑大体上和物理页帧相同：

- 找分配出来的虚拟页帧首地址对应的是哪个帧，然后清空位图——注意：因为我们分配的时候是先分配1个保护页再分配整个虚拟帧的，因此我们需要把对应的位图索引前移，以连同保护页一起释放掉。
- 最后撤掉这段范围内映射的物理页帧。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/mem/virt/framealloc.rs
/// Releases a range reserved by [`alloc_frames`], unmapping the pages that were
/// faulted in and returning their frames to the physical allocator. Pages never
/// touched have nothing to undo.
pub fn dealloc_frames(va: VirtAddr, n: usize) -> Option<()> {
    VIRT_FRAME_ALLOCATOR.lock().as_mut().and_then(|fa| {
        if n == 0 || va.as_u64() % PAGE_SIZE_4KIB != 0 {
            return None;
        }
        let first = (va.as_u64().checked_sub(fa.start.as_u64())? / PAGE_SIZE_4KIB) as usize;
        let first = first.checked_sub(1)?;
        let total = n.checked_add(1)?;

        let pos = fa
            .guards
            .iter()
            .position(|&(start, len)| start == first && len == total)?;
        fa.frames.clear_range(first, total)?;
        fa.guards.swap_remove(pos);
        Some(())
    })?;

    for i in 0..n {
        let page_va = va + (i * PAGE_SIZE_4KIB as usize) as u64;
        if paging::is_mapped(page_va) {
            let frame = paging::unmap(page_va);
            crate::mem::phys::framealloc::dealloc_frames(frame, 1)
                .expect("failed to return a vmalloc frame");
        }
    }
    Some(())
}
```

{% endcode %}

## Page Fault与懒加载页帧

懒加载（Lazy Loading）是一种优化策略，具体而言就是：在真正需要资源的时候才加载它。上文提到了我们使用懒加载实现映射物理页帧的分配，现在就来谈它的细节。

分页错误（Page Fault，PF）异常实际上在我们处理内核栈溢出的时候就已经初见过了，让我们复习一下：

- 当内核栈溢出的时候，栈指针指向未映射到物理页帧的保护页，引发PF异常；
- 在处理PF异常的时候，CPU又尝试向无效的栈指针保存上下文，引发第二个PF异常；
- 最终升级为二重故障DF异常，我们为其分配了独立的异常栈，最终成功接住内核栈溢出并panic掉。

实际上引发PF的因素有很多，不只是访问未映射的虚拟地址，还有访问出现了错误（如尝试写入一个只读页等）。

接下来我们就开始实现一个完整的PF处理函数。

- 首先我们从 `cr2` 寄存器中读引发异常的地址；如果读不出来直接panic掉了；
- 接下来看异常地址是不是来自虚拟内存池：如果是，我们在 `framealloc::handle_fault` 中为它分配一个物理页帧。
- 如果是其他地址，或者是其他原因导致的PF异常，我们目前还没法处理它，直接kernel panic。

> 注意：记得把它注册到IDT里面，不然异常处理函数不生效的。这里就不细说了：）

```rust
// src/traps/exceptions.rs
use crate::mem::virt::{VMALLOC_ZONE_END, VMALLOC_ZONE_START, framealloc};

pub extern "x86-interrupt" fn on_page_fault(frame: InterruptStackFrame, err: PageFaultErrorCode) {
    let va = Cr2::read().expect("page fault with a non-canonical address");
    if va < VMALLOC_ZONE_START
        || va >= VMALLOC_ZONE_END
        || err.contains(PageFaultErrorCode::PROTECTION_VIOLATION)
    {
        panic!("unhandled page fault at {va:?} ({err:?})\nframe: {frame:#?}");
    }
    framealloc::handle_fault(va);
}
```

接下来我们处理虚拟内存池里面的PF：

- 如果访问的是保护页→以后有了任务之后，我们需要把异常的任务清除掉。现在我们只能kernel panic；
- 访问的是被分出去的虚拟页帧→给它分配一个物理页帧。为了简单起见，分配不出来直接kernel panic。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/mem/virt/framealloc.rs
/// Services a not-present fault on an allocated pool page by mapping a fresh
/// zeroed frame into it. Panics on guard pages and unallocated addresses.
pub fn handle_fault(va: VirtAddr) {
    let va = va.align_down(PAGE_SIZE_4KIB);
    let idx = ((va.as_u64() - VMALLOC_ZONE_START.as_u64()) / PAGE_SIZE_4KIB) as usize;

    {
        let mut lock = VIRT_FRAME_ALLOCATOR.lock();
        let fa = lock.as_mut().expect("vmalloc fault before allocator init");
        let is_guard = fa.guards.iter().any(|&(first, _)| first == idx);
        assert!(
            fa.frames.get_bit(idx) == Some(true) && !is_guard,
            "vmalloc fault at {va:?}: guard or unallocated page"
        );
    }

    let frame = crate::mem::phys::framealloc::alloc_frames_raw(1)
        .expect("out of physical memory on page fault")
        .start;
    // No NO_EXECUTE: the boot path never enabled EFER.NXE.
    unsafe { paging::map(va, frame.start_address(), PageTableFlags::PRESENT | PageTableFlags::WRITABLE) };
}

```

{% endcode %}

## 建立与撤掉物理页帧映射

接下来是如何处理物理页帧映射的问题。幸运的是 `x86_64` crate已经为我们安排好了这一切。关于使用 `x86_64` 内置的内存映射函数的更多信息，可以看看 [Writing an OS in Rust 的相关章节](https://os.phil-opp.com/zh-CN/paging-implementation/#shi-xian)。这里不赘述了：）

### 获取4级页表（根页表）的指针

但首先，我们需要知道系统的根页表（也就是4级页表）的指针到底存在哪里。为了实现这一点，我们实现一个将物理页帧里面的内容强转为一个页表的函数：

显然这个函数是不安全的——调用者需要确保 `pf` 的内容确实是一个合法的页表。

```rust
// src/mem/virt/paging.rs
use ...;
/// Convert the content in a 4kiB page to a page table.
///
/// # Safety
/// `pf` should contain a valid page table.
unsafe fn frame_to_page_table(pf: PhysFrame) -> &'static mut PageTable {
    unsafe { &mut *(phys_to_virt(pf.start_address()).as_mut_ptr()) }
}
```

然后从 `cr3` 寄存器中读取根页表的地址：显然 `cr3` 里面的根页表指针是有效的，不然系统连跑都跑不起来：）

```rust
use ...;

/// Return current active table.
fn root_page_table() -> &'static mut PageTable {
    let (frame, _) = Cr3::read();
    unsafe { frame_to_page_table(frame) }
}
```

### 给 `x86_64` crate 提供一个物理页帧分配器

我们已经有了一个自己的物理页帧分配器了。接下来我们需要把我们的分配页帧接口分配给crate使用。

这里我们新开了一个零大小类型，它是我们的物理页帧分配模块的wrapper。`crate::mem::phys::framealloc::alloc_frames_raw` 这个函数也是分配物理页帧的，但它分配的页帧没有 RAII wrapper。我们这里选择直接分配不要RAII，不然编译器不知道什么时候就把我们分配的页帧给 `Drop` 掉了。

```rust
/// Hands out zeroed physical frames for page-table levels the mapper creates.
struct GlobalFrameAllocator;

unsafe impl FrameAllocator<Size4KiB> for GlobalFrameAllocator {
    fn allocate_frame(&mut self) -> Option<PhysFrame<Size4KiB>> {
        crate::mem::phys::framealloc::alloc_frames_raw(1).map(|range| range.start)
    }
}
```

### 分配和撤掉映射

接下来就是各种给crate提供接口了。这里 Writing an OS in Rust 已经说得很清楚，我就不再多费口舌了：）

- `mapper()` 返回一个从根页表建立的页表实例，crate分配页表需要它。
- `map` 用于创建 `va -> pa` 的虚拟映射；
- `unmap` 用于拆除 `va` 处的虚拟映射；
- `is_mapped()` 用于判断 `va` 有没有被映射。在拆除页帧的时候会用它判断是否需要把分配的物理页帧还回去。

{% code expandable="true" lineNumbers="true" %}

```rust
/// The boot direct map reaches every page table, so no recursive mapping is
/// needed to walk them.
fn mapper() -> OffsetPageTable<'static> {
    unsafe { OffsetPageTable::new(root_page_table(), VirtAddr::new(DIRECT_MAP_BASE)) }
}

/// Maps `va` to `pa` with `flags`. Panics if `va` is already mapped.
///
/// # Safety
/// `pa` must not be mapped anywhere else with conflicting flags.
pub unsafe fn map(va: VirtAddr, pa: PhysAddr, flags: PageTableFlags) {
    let mut alloc = GlobalFrameAllocator;
    unsafe {
        mapper()
            .map_to(
                Page::<Size4KiB>::containing_address(va),
                PhysFrame::<Size4KiB>::containing_address(pa),
                flags,
                &mut alloc,
            )
            .expect("failed to map page")
            .flush()
    }
}

/// Whether `va` currently has a mapping.
pub fn is_mapped(va: VirtAddr) -> bool {
    mapper().translate_addr(va).is_some()
}

/// Removes the mapping for `va` and returns the physical frame behind it.
pub fn unmap(va: VirtAddr) -> PhysFrame {
    let (frame, flush) = mapper()
        .unmap(Page::<Size4KiB>::containing_address(va))
        .expect("failed to unmap page");
    flush.flush();
    frame
}

```

{% endcode %}

## 下一步？

呼！终于做完内存管理了！接下来就由以后的内容来验证它的有效性吧（其实就是我懒，不想写测试用例罢了（笑））
