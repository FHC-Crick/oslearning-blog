# 空闲任务与阻塞延时

在任务中每次都要用一个 `for` 循环在那里空转，还是太不优雅了。有了定时器以后，我们可以实现让任务延时几个定时器周期。

## 阻塞延时

思路：当任务开始延时时，我们用一个字段记录还有多少个tick；然后把它换出CPU，在延时结束之前都不再调度进CPU。每次定时器中断的时候都去减少一个tick；如果减到0，延时结束。

### 增加延时时间字段

为了实现它，我们在任务控制块结构里面增加一个 `ticks_to_delay` 字段：

{% hint style="warning" %}
注意 `stack_canary` 必须是最后一个字段，不然就不能检测内核栈溢出了。
{% endhint %}

```rust
 #[repr(C)]
pub struct Task {
    /// Base of the kernel stack reservation, where the TCB lives; kept so
    /// `Drop` can release it.
    kernel_stack: VirtAddr,
    entry: TaskEntry,
    args: TaskArgs,
    context: TaskContext,
    /// Ticks left before the task leaves the delayed queue; 0 when not timed.
    ticks_to_delay: u64,
    
    // ...
    
    /// Last on purpose: the stack grows down into the TCB from here, so an
    /// overflow clobbers this before any other field.
    stack_canary: u64,
}
```

### 实现阻塞延时

为了实现阻塞延时，我们新开一个阻塞延时队列来记录哪些任务处于延时状态。

```rust
static TASK_DELAYED_QUEUE: spin::Mutex<Vec<TaskPtr>> = spin::Mutex::new(Vec::new());
```

当任务调用 `task::sched::delay(ticks)` 时，主要发生了这些事情：

- 照例，检测栈溢出；
- 首先我们将当前任务的延时 `ticks` 设为传入的参数；然后丢到阻塞延时队列里面，最后触发上下文切换，把被延时的任务 `yield` 掉。
- 为了防止没任务可运行的情况，如果没有就绪的任务，就转去执行空闲任务（我们待会就来实现它）。


{% code expandable="true" lineNumbers="true" %}

```rust
// src/task/sched.rs
/// Block the current task for `ticks` timer ticks.
pub fn delay(ticks: u64) {
    if ticks == 0 {
        return;
    }

    let cur = current_task();
    assert_stack_intact(cur);
    let idle = IDLE_TASK.load(Ordering::Relaxed);
    assert!(!idle.is_null(), "delay called before init_idle");
    assert!(cur != idle, "the idle task cannot delay");

    // Queue and pick the next task atomically: a tick landing between the two
    // steps would wake `cur` back into the ready queue while it still runs.
    let next = x86_64::instructions::interrupts::without_interrupts(|| {
        unsafe { (*cur).ticks_to_delay = ticks };
        TASK_DELAYED_QUEUE.lock().push(TaskPtr(cur));

        let mut queue = TASK_READY_QUEUE.lock();
        if queue.is_empty() {
            idle
        } else {
            queue.remove(0).0
        }
    });

    // SAFETY: `cur` is alive in the delayed queue; `next` came out of the
    // ready queue (or is idle) and owns the CPU until it yields.
    unsafe { switch_context(&mut (*cur).context, &(*next).context, next) };
}
```

{% endcode %}

## 完善定时器中断

有了阻塞延时之后，我们的定时器的作用不再只是将当前任务 `yield` 掉了。我们还需要轮询每个被延时的任务，让它们的 `tick` 减一；如果减到0，就把它重新拉到就绪队列里面。

```rust
/// Age the delayed queue by one tick, moving expired tasks to the ready queue.
/// Called from the timer interrupt.
pub fn on_timer_tick() {
    let mut delayed = TASK_DELAYED_QUEUE.lock();
    let mut ready = TASK_READY_QUEUE.lock();

    let mut i = 0;
    while i < delayed.len() {
        let task = delayed[i].0;
        let left = unsafe { (*task).ticks_to_delay };
        if left <= 1 {
            ready.push(delayed.swap_remove(i));
        } else {
            unsafe { (*task).ticks_to_delay = left - 1 };
            i += 1;
        }
    }
}
```

最后记得在定时器中断里面加上轮询延时任务的逻辑：

```rust
// src/traps/interrupts.rs
pub extern "x86-interrupt" fn on_timer_interrupt(_frame: InterruptStackFrame) {
    unsafe {
        PICS.lock()
            .notify_end_of_interrupt(IrqNums::Timer.as_u8())
    };

    // Wake expired delays, then round-robin from the interrupt context. The
    // IRQ gate leaves IF clear, and `yield_now` keeps it clear while touching
    // the ready queue, so this handler cannot nest on itself mid-switch.
    crate::task::sched::on_timer_tick();
    crate::task::sched::yield_now();
}
```

## 空闲任务

我们知道CPU总是要有代码执行的。为了防止没有任务可以执行的尴尬情况，当没有就绪的任务时，OS的调度器一般会提供一个兜底的空闲任务（Idle task）并把它调度上。

空闲任务不显式进入任务的调度队列——它只在没有就绪任务时才被调度上。

我们新开一个 `task::idle` 模块实现它：

```
./src/task
├── context.rs
├── idle.rs    //new
├── mod.rs
└── sched.rs
```

空闲任务的逻辑很简单：用 `hlt` 指令暂时挂起CPU，在那里慢慢等待下一个中断到来。

下面的代码初始化了空闲任务的TCB，然后依旧使用原子指针作为全局可变变量存放它。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/task/idle.rs
use core::{
    ptr::null_mut,
    sync::atomic::{AtomicPtr, Ordering},
};

use crate::task::{Task, TaskArgs};

/// The idle task never enters a ready queue; the scheduler falls back to it
/// when nothing else is runnable.
pub(super) static IDLE_TASK: AtomicPtr<Task> = AtomicPtr::new(null_mut());

fn idle_task(_args: TaskArgs) -> ! {
    loop {
        // Woken by the next timer tick, which then reschedules.
        x86_64::instructions::hlt();
    }
}

pub fn init() {
    let idle = Task::new(idle_task, &[]);
    IDLE_TASK.store(idle, Ordering::Relaxed);
}

```

{% endcode %}

有了空闲任务后，我们需要修改我们的 `yield_task` 任务调度逻辑，以便当没有就绪任务可调度的时候，转而去调度空闲任务。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/task/sched.rs
/// Yield task and put it to ready queue. When nothing else is runnable, hand
/// the CPU to the idle task instead.
pub fn yield_now() {
    let cur = current_task();
    assert_stack_intact(cur);
    let idle = IDLE_TASK.load(Ordering::Relaxed);
    assert!(!idle.is_null(), "yield_now called before init_idle");

    let next = x86_64::instructions::interrupts::without_interrupts(|| {
        let mut queue = TASK_READY_QUEUE.lock();
        let next = if queue.is_empty() {
            idle
        } else {
            queue.remove(0).0
        };
        if cur != idle {
            queue.push(TaskPtr(cur));
        }
        next
    });

    // Idle with nothing runnable: no switch needed.
    if next == cur {
        return;
    }

    // SAFETY: `cur` is alive (queued unless it is idle); `next` was taken out
    // of the queue and is this task's until it yields again.
    unsafe { switch_context(&mut (*cur).context, &(*next).context, next) };
}
```

{% endcode %}

## 试试阻塞延时

有了延时之后，我们终于不用使用一个空循环忙等了——我们在任务中直接调用我们的延时函数。比如说，让 `task1` 延时100个tick，让 `task2` 延时200个tick：

```rust
fn task1(args: TaskArgs) -> ! {
    loop {
        println!("{}", args[0]);
        task::sched::delay(100);
    }
}

fn task2(args: TaskArgs) -> ! {
    loop {
        println!("{}", args[0]);
        task::sched::delay(200);
    }
}
```

预期结果：仍是 `task1/task2` 交替输出，但 `task1` 的输出明显比 `task2` 速度快一倍。

![](assets/cpt4_idle_and_delay/out.gif)

