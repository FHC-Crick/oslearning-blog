# 信号量

经过了几章的探索，我们终于实现了在x86_64上实现多任务。但是随着多任务的实现，我们以前埋下的一个雷终于爆了：

我们的终端输出（也就是 `print.rs` 里面的那个输出框架）是不加锁的，当时为了哄编译器开心以及简单考虑，我们用原子变量硬绕过了Rust的所有权系统，定义了一个全局可变的“坐标”变量。

如果两个任务同时输出字符串的时候，输出就会因为数据竞争而“打架”了。比如说：第一个任务输出很长的字符串，然后第二个就输出很短。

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

然后我们可以明显地看到，在 `task1` 的那个非常长的输出里面出现了字符串截断。这是由于 `task1` 在输出的时候，触发了周期性的任务调度，它还没来得及输出完所有字符就被换出CPU了，而 `task2` 输出的是黑框框，所以看起来就出现了截断。

![](assets/cpt5_semaphore/file-20261215204205983.png)

为了解决这个问题，最直接的方法就是给终端上锁。我们的内核已经引入了自旋锁 `spin` 库，但是自旋锁是一种轮询的锁——它会一直去轮询锁是否被释放，然后等到释放完毕以后才去占用它。

我们现在已经有了任务调度机制，可以实现一个更优雅的锁——它可以在上锁失败时将任务暂时阻塞掉，等到锁被释放后再恢复。

为了实现一个锁，以及以后可能有多个任务共享资源的需求，首先我们先实现信号量（Semaphore），然后再基于它实现互斥锁（Mutex）。

照例，模块布局：

```
./src/sync
├── mod.rs
├── mutex.rs
└── semaphore.rs
```


## 数据竞争的产生与解决

Rust的线程安全特性能够最大程度地减少数据竞争的产生。但为了试试数据竞争具体是什么样，我们写个示例代码，看看数据竞争下会产生什么情况！

这段代码是可以运行的，预期结果：每秒钟输出两个数：先输出 `0,1`（`1,0` 也是有可能的，因为调度机制的随机性），再输出 `2,3`、`4,5` ……。但总之，每个线程都要“字面意义上地”让计数器加一。

但显然很难达到预期，输出会不按顺序（比如 `0,1,2,2,4,4...` ）。多运行几次看看，你会发现每次的结果都不同：）


{% code expandable="true" lineNumbers="true" %}

```rust
use std::{cell::UnsafeCell, time::Duration};

pub struct Counter(pub UnsafeCell<usize>);

// (UN)SAFETY: Not safe at all. For demo purposes only.
unsafe impl Sync for Counter {}

static COUNTER: Counter = Counter(UnsafeCell::new(0));

fn main() {
    let timer_thread = std::thread::spawn(|| {
        std::thread::sleep(Duration::from_secs(3));
        std::process::exit(0);
    });
    let _task1 = std::thread::spawn(|| {
        loop {
            let cnt = COUNTER.0.get();
            println!("{}", unsafe { *cnt });
            unsafe { *cnt += 1 };
            std::thread::sleep(Duration::from_secs(1));
        }
    });
    let _task2 = std::thread::spawn(|| {
        loop {
            let cnt = COUNTER.0.get();
            println!("{}", unsafe { *cnt });
            unsafe { *cnt += 1 };
            std::thread::sleep(Duration::from_secs(1));
        }
    });
    timer_thread.join().unwrap();
}
```

{% endcode %}

为什么会出现不按顺序的情况呢，因为实际上 `*cnt += 1` 可以分成三个操作：读 `*cnt`，加一，写回去。写过汇编的同学们都知道，（在没有优化的情况下）它们至少会对应3条汇编指令——读内存，加，写内存。

但在线程调度的场景下，就会发生另外一番景象。比如：

- 我们创建两个任务（线程） `task1` 和 `task2`，以及一个压根就没有多线程保护的 `Counter` 计数器变量。
- `task1` 尝试去读 `*cnt` ，读到了初值 `0`，但是还没来得及加完就被调度走了；
- `task2` 又尝试去读 `*cnt`，得到了旧值 `0` ，加完以后变成 `1`，然后写入内存；
- `task1` 重新调度上CPU后，去执行 `*cnt += 1`，但是此时读到的是被调度走之前的那个值 `0`，然后把 `1` 写进内存。

也就是说，在这种场景之下，`cnt` 的值不是我们期望的 `2` 而是 `1`！由于任务调度的时机是随机的，以上的流程也会有所不同。这也导致了与数据竞争和并发有关的问题非常难调试。

```mermaid
sequenceDiagram
    participant T1 as 线程 task1
    participant T2 as 线程 task2
    participant M as COUNTER 内存

    Note over M: 初始值 = 0<br/>无锁 / 无原子 / 无同步<br/>unsafe impl Sync 绕过了编译器检查

    par 两个线程几乎同时进入循环
        T1->>M: get() 得到裸指针，读取 *cnt = 0
    and
        T2->>M: get() 得到裸指针，读取 *cnt = 0
    end

    Note over T1,T2: 数据竞争窗口：两个线程都读到了旧值 0

    T1->>T1: println 输出 0
    T2->>T2: println 输出 0

    T1->>M: *cnt += 1，写回 1
    T2->>M: *cnt += 1，写回 1，覆盖 T1 的结果

    Note over M: 期望值是 2，实际是 1<br/>发生丢失更新

    T1->>T1: sleep(1s)
    T2->>T2: sleep(1s)

    Note over T1,T2: 下一轮循环继续并发，竞争重复发生

    T1->>M: 读取 *cnt = 1
    T2->>M: 读取 *cnt = 1
    T1->>M: *cnt += 1，写回 2
    T2->>M: *cnt += 1，写回 2，再次覆盖

    Note over M: 再次丢失更新

    Note over T1,T2: 3 秒后 timer_thread 调用 process::exit(0)
```

## 原子变量

### CPU内部的原子操作指令

好在现代CPU早就为我们解决了这个问题——CPU早就为我们准备好了一个比较和交换指令来实现原子地对数据进行修改。显然一个指令的执行是要么不执行，要么一条指令完全执行完毕，完美符合“原子”操作的定义——哪有指令执行到一半不执行了的道理：）

我们在VGA那一篇文章主要谈了一下什么是原子操作：

> ”原子“操作是一种全或无的操作——这些操作要么全都做完，要么什么都不做。

比如说x86_64中，有一个 `cmpxchg` 操作，它的意义是“比较与交换”（Compare and eXchange，也有叫Compare and Swap的。我们以后就仿着Rust的叫法，并简称它为CAS操作）。它的作用大概可以用这样的伪代码描述：这段逻辑在CPU内是一条指令就完成的。

- 比较内存位置 `location` 与 `expected` 是否相等：如果相等，将 `location` 处的值更新并返回原值；
- 如果不等，则返回 `location` 处的值。

```rust
fn compare_and_swap<T>(location: &mut T, expected: T, new: T) -> T {
    let old = *location;
    if old == expected {
        *location = new;
    }
    return old;
}
```

### Rust中的原子变量

Rust中有一个 `Atomic<T>` 类型实现了原子操作的封装。同时还自带了原子的内置变量类型（如原子的 `u8, u16, i8, i16`）等等。我们在以前的章节中是拿原子变量硬绕Rust的所有权保护，因为它实现了内部可变性。现在就是原子变量真正发挥作用的时候了：）

比如说，将我们在上面的代码中的计数器改成原子的计数器，就能完美地解决计数问题： `fetch_add` 的作用是CAS封装的加法操作。有了原子变量后，更新 `COUNTER` 的流程就不会因为调度而被打断了。

试试！这段代码是可以运行的，它应该能够实现预期的两个数一组的输出了。

{% code expandable="true" lineNumbers="true" %}

```rust
use std::{sync::atomic::{AtomicUsize, Ordering}, time::Duration};

static COUNTER: AtomicUsize = AtomicUsize::new(0);

fn main() {
    let timer_thread = std::thread::spawn(|| {
        std::thread::sleep(Duration::from_secs(3));
        std::process::exit(0);
    });
    let _task1 = std::thread::spawn(|| {
        loop {
            let cnt = COUNTER.fetch_add(1, Ordering::Relaxed);
            println!("{}", cnt);
            std::thread::sleep(Duration::from_secs(1));
        }
    });
    let _task2 = std::thread::spawn(|| {
        loop {
            let cnt = COUNTER.fetch_add(1, Ordering::Relaxed);
            println!("{}", cnt);
            std::thread::sleep(Duration::from_secs(1));
        }
    });
    timer_thread.join().unwrap();
}

```

{% endcode %}

### 内存顺序

但是还有一个问题——CPU内置的 `cmpxchg` 指令只能保证加载操作的原子性，也就是“读—改—写”最多从三步压缩到两步了，因为至少还有一个“改”的操作。那么原子的加（或者说，各种更改操作）是怎么实现的呢？

为了解决这个问题，Rust允许在各种更改操作中传入一个 `Ordering` 参数，编译器能根据不同的用途生成正确的原子操作汇编代码：

- `Relaxed`：仅保证操作的原子性，无内存访问顺序约束。
- `Release`：它建立起了一个“写”的内存屏障：保证在它**之前**的所有内存读写都不会被排到`Release`操作**之后**。也就是说，如果一个任务 以 `Release` 顺序写入一个原子变量后，那么前一个线程在 `Release` **之前**的所有写入，都对后一个线程可见。这就像“发布”了一份数据。
- `Acquire`：它建立起了一个“读”的内存屏障：保证在它**之后**的所有内存读写都不会被排到`Release`操作**之前**。它需要与 `Release` 配合使用。当 `Acquire` 读取到一个由 `Release` 写入的值时，它“获取”了发布者的所有先行写入。这就像“订阅”了一份数据。
- `AcqRel`：兼具 `Acquire` 与 `Release` 效果。适合用于“读-改-写”操作（如 `fetch_add` ）。
- `SeqCst`：约束最强：保证所有线程看到的 `SeqCst` 操作都遵循同一个全局顺序。

> 不知道使用哪种顺序？就用 `SeqCst` 吧。虽然它可能不是最优的，但它能简化并发逻辑的实现。

| Ordering  | 适用操作  | 核心保证                         | 典型场景            |
| --------- | ----- | ---------------------------- | --------------- |
| `Relaxed` | 任意    | 仅保证原子性，无顺序约束                 | 简单的计数器、统计信息     |
| `Release` | Store | 之前的操作不会重排到本操作之后              | 发布数据（写标志位，更新数据） |
| `Acquire` | Load  | 之后的操作不会重排到本操作之前              | 获取数据（读标志位，读取数据） |
| `AcqRel`  | 读-改-写 | 兼具 `Acquire` 与 `Release` 效果  | 自旋锁、引用计数增减      |
| `SeqCst`  | 任意    | `Acquire`/`Release` + 全局统一顺序 | 需要简单、强顺序保证的同步原语 |


## 信号量的定义

信号量（Semaphore）是一种同步机制，最早由荷兰科学家 E. Dijkstra 提出。如果你学过数据结构与算法的话，应该对这个名字不陌生：）

简单而言：信号量是一种特殊的计数器，它主要有两个字段：

- 第一个是一个（原子的）计数器；
- 第二个是由于资源不足而被阻塞的任务。因为我们需要对资源进行共享访问，因此 `UnsafeCell` 是必须的，利用它提供内部可变性；

```rust
// src/sync/semaphore.rs
use core::cell::UnsafeCell;
use alloc::vec::Vec;

pub struct Semaphore {
    cnt: AtomicUsize,
    waiters: UnsafeCell<Vec<TaskPtr>>,
}


// SAFETY: `waiters` is only accessed with interrupts disabled on a single core
// and never across a context switch, so the accesses never overlap.
unsafe impl Sync for Semaphore {}

impl Semaphore {
    pub const fn new(cnt: usize) -> Self {
        Self { cnt: AtomicUsize::new(cnt), waiters: UnsafeCell::new(Vec::new()) }
    }
}
```

信号量有两个操作，在传统的教材里面一般都称作P/V操作：

- **P操作**：尝试取走一个资源，计数器减一。如果取不到，就阻塞当前任务。
- **V操作**：释放一个资源，计数器加一，并尝试唤醒一个正在被阻塞的任务。

为什么要叫P/V操作呢？实际上它们分别是荷兰语Proberen（尝试、测试）以及Verhogen（提高、增加）的缩写而不是英语缩写。为了写博客以及叙述方便，我们就把P操作称为 `take`（取走一个信号量），把V操作称为 `release` （释放一个信号量）了。

### 取走一个信号量（P操作）

有了信号量的定义后，我们就可以实现P/V操作了。首先我们实现一个取走信号量的函数：计数大于0表示有可用资源，计数器减一；否则，没有可用资源，将自己阻塞（`park`）掉（这个我们后面会实现它）。

这里有个坑：`Atomic<T>` 只支持变量的原子操作，对于一个信号量来说，整个P/V操作都不能被打断。（可以想想为什么（笑））。因此，我们需要一个关中断实现的临界区，以保证原子操作。

```rust
use x86_64::instructions::interrupts::without_interrupts;
use crate::task::sched::{TaskPtr, current_task, park, unpark};

impl Semaphore {
	/// Acquire one token (P); blocks the current task until one is available.
    pub fn take(&self) {
        x86_64::instructions::interrupts::without_interrupts(|| {
            if self.cnt.load(Ordering::Relaxed) > 0 {
                self.cnt.fetch_sub(1, Ordering::Relaxed);
                return;
            }
            // SAFETY: interrupts are off, so no other task touches `waiters`.
            unsafe { (*self.waiters.get()).push(TaskPtr(sched::current_task())) };
            // `release` hands the token directly to us, so no re-check needed.
            // Parking inside the interrupts-off block prevents a lost wakeup.
            sched::park();
        });
    }
}
```

### 释放一个信号量（V操作）

根据释放操作（V操作）的定义，实现释放也很简单：

```rust
impl Semaphore {
	/// Release one token (V) and wake one blocked task, if any.
    pub fn release(&self) {
        x86_64::instructions::interrupts::without_interrupts(|| {
            // SAFETY: interrupts are off, so no other task touches `waiters`.
            let waiters = unsafe { &mut *self.waiters.get() };
            if waiters.is_empty() {
                self.cnt.fetch_add(1, Ordering::Relaxed);
            } else {
                // Hand the token straight to the oldest waiter (FIFO) so the
                // releaser cannot re-acquire it before the waiter runs.
                let waiter = waiters.remove(0);
                sched::unpark(waiter.0);
            }
        });
    }
}
```

## 让任务能够阻塞

我们在信号量的操作中需要让任务能够阻塞。因此，我们完善一下任务调度模块，提供一个 `park`/`unpark` 以阻塞和唤醒当前的任务。这里采用了Rust标准库的命名风格——`park`本意是“停车、停住”的意思，用在这里再合适不过了：）

我们照例开一个阻塞队列来存储被阻塞的任务：

```rust
// src/task/sched.rs
static TASK_PARKED_QUEUE: spin::Mutex<Vec<TaskPtr>> = spin::Mutex::new(Vec::new());
```

阻塞操作：当前任务丢到阻塞队列，然后调度下一个任务。

{% code expandable="true" lineNumbers="true" %}

```rust
pub fn park() {
    let cur = current_task();
    assert_stack_intact(cur);
    let idle = IDLE_TASK.load(Ordering::Relaxed);
    assert!(!idle.is_null(), "park called before init_idle");
    assert!(cur != idle, "the idle task cannot park");

    let next = x86_64::instructions::interrupts::without_interrupts(|| {
        TASK_PARKED_QUEUE.lock().push(TaskPtr(cur));

        let mut queue = TASK_READY_QUEUE.lock();
        if queue.is_empty() {
            idle
        } else {
            queue.remove(0).0
        }
    });

    // SAFETY: `cur` is alive in the parked queue; `next` came out of the ready
    // queue (or is idle) and owns the CPU until it yields.
    unsafe { switch_context(&mut (*cur).context, &(*next).context, next) };
}
```

{% endcode %}

解除阻塞操作：尝试去找阻塞队列有没有那个任务，如果有，丢到就绪队列里。

```rust
pub fn unpark(task: *mut Task) {
    x86_64::instructions::interrupts::without_interrupts(|| {
        let mut parked = TASK_PARKED_QUEUE.lock();
        if let Some(pos) = parked.iter().position(|t| t.0 == task) {
            let task = parked.swap_remove(pos);
            TASK_READY_QUEUE.lock().push(task);
        }
    });
}
```

## 试试信号量

试试我们的信号量效果如何！我们接下来就用它实现一个经典的“生产者——消费者”问题实例。

“生产者——消费者”问题比比皆是，我们在键盘缓冲区已经遇到过这个问题了。但总的而言，问题模型是这样：

- 我们有一个固定大小的缓冲区（比如说，键盘扫描码缓冲区）。
- 消费者的作用：从缓冲区里面拿一个数据（比如说，我们的主任务 `main_task`）。
- 生产者的作用：从缓冲区里面放一个数据（比如说，键盘中断）。

> 目前我们的信号量没有实现在中断中释放的机制，这里为了方便地举例就拿键盘来当例子了。
> 
> 为了实现真正的生产者——消费者模型，我们在这里开个坑：实现一个类似于Linux“中断下半部”的机制：将不太紧急的任务（比如把扫描码放到缓冲区）新开一个内核任务处理。这样，我们就能在非中断环境下实现真·生产者——消费者模型了：）


生产者——消费者模型一般包含：

- 一个带互斥锁固定大小的缓冲区 `BUFFER`（我们下一章就来实现自己的互斥锁，目前我们先用 `spin::Mutex` 替代之）；
- 两个信号量，一个 `FULL_SLOTS` 计算有多少个缓冲区槽位已经被使用；一个 `EMPTY_SLOTS` 计算还有多少个槽位空的。

两者的同步机制很简单：

- 当缓冲区空时，消费者不能拿数据；
- 当缓冲区满时，生产者不能放数据。

试试！我们创建一个生产者——消费者实例：

{% code expandable="true" lineNumbers="true" %}

```rust
use crate::sync::semaphore::Semaphore;
const BUF_CAP: usize = 4;
const PRODUCER_ITEMS: usize = 10;

static BUFFER: spin::Mutex<VecDeque<u8>> = spin::Mutex::new(VecDeque::new());
/// Free slots in BUFFER; producers take, consumers release.
static EMPTY_SLOTS: Semaphore = Semaphore::new(BUF_CAP);
/// Filled slots in BUFFER; consumers take, producers release.
static FULL_SLOTS: Semaphore = Semaphore::new(0);

fn producer(_args: TaskArgs) -> ! {
    for i in 0..PRODUCER_ITEMS as u8 {
        sched::delay(50);
        EMPTY_SLOTS.take();
        let mut buffer_guard = BUFFER.lock();
        buffer_guard.push_back(i);
        println!("producer: put {}, {} slots used", i, buffer_guard.len());
        drop(buffer_guard);
        FULL_SLOTS.release();
    }
    sched::exit(0);
}

fn consumer(_args: TaskArgs) -> ! {
    for _ in 0..PRODUCER_ITEMS {
        sched::delay(100);
        FULL_SLOTS.take();
        let mut buffer_guard = BUFFER.lock();
        let byte = buffer_guard.pop_front().expect("consumer: buffer empty despite FULL_SLOTS");
        println!("consumer: take {}, {} slots used", byte, buffer_guard.len());
        drop(buffer_guard);
        EMPTY_SLOTS.release();
    }
    sched::exit(0);
}
```

{% endcode %}

在主函数中召唤这两个任务！我们定义了一个容量为4的缓冲区，生产者每隔0.5s（50ticks）放一个数据，消费者每隔1s拿一个数据。

预期结果：因为生产的速度比消费的速度快，生产者会卡住一段时间。它的输出时序大致是这样：

![](assets/cpt5_semaphore/file-20261218073053188.png)

