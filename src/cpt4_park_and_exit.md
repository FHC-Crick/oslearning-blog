# 让任务能够退出

我们都知道真正的OS内核（除了RTOS）以外，进程（和线程）都是能够退出的。因此，我们需要为任务提供一种能够以特定状态码退出的函数。

## 添加任务退出状态字段

我们完善我们的任务控制块结构，增加一个退出代码 `exit_status`。它将在任务退出的时候被设置，在任务运行时始终为0。

```rust
// src/task/mod.rs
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
    /// Status passed to `exit`; 0 until the task exits.
    exit_status: u8,
    /// Last on purpose: the stack grows down into the TCB from here, so an
    /// overflow clobbers this before any other field.
    stack_canary: u64,
}
```

任务退出的逻辑如下：和任务阻塞延时很像：设置任务退出码，然后触发上下文切换。我们将退出的任务都放到一个 `TASK_EXITED_QUEUE` 里面，等到合适的时候逐步将任务的TCB释放掉。

```rust
// src/task/sched.rs
static TASK_EXITED_QUEUE: spin::Mutex<Vec<TaskPtr>> = spin::Mutex::new(Vec::new());
```

{% code expandable="true" lineNumbers="true" %}

```rust
// src/task/sched.rs
/// Terminate the current task with `status`, then schedule another task. Never
/// returns: the exited task stays out of the ready queue and is reclaimed
/// later by `reclaim_all_exited_tasks`.
pub fn exit(status: u8) -> ! {
    let cur = current_task();
    assert_stack_intact(cur);
    let idle = IDLE_TASK.load(Ordering::Relaxed);
    assert!(!idle.is_null(), "exit called before init_idle");
    assert!(cur != idle, "the idle task cannot exit");

    let next = x86_64::instructions::interrupts::without_interrupts(|| {
        unsafe { (*cur).exit_status = status };
        TASK_EXITED_QUEUE.lock().push(TaskPtr(cur));

        let mut queue = TASK_READY_QUEUE.lock();
        if queue.is_empty() {
            idle
        } else {
            queue.remove(0).0
        }
    });

    // SAFETY: `cur` is alive in the exited queue; `next` came out of the ready
    // queue (or is idle) and owns the CPU until it yields.
    unsafe { switch_context(&mut (*cur).context, &(*next).context, next) };
    unreachable!("an exited task was resumed");
}
```

{% endcode %}

## 释放任务

我们创建任务时，是从虚拟页帧分配器上分配一段地址的。当任务退出时，我们要把分配的地址还回去。

为了能够方便地释放任务，我们为任务控制块TCB实现 `Drop` 特性：

```rust
// src/task/mod.rs
impl Drop for Task {
    fn drop(&mut self) {
        framealloc::dealloc_frames(self.kernel_stack, TASK_STACK_FRAMES)
            .expect("task: failed to free its kernel stack");
    }
}
```

在任务退出后，我们需要想个办法把已退出任务的TCB回收掉。具体而言：逐个把所有被标记为退出的任务释放掉，直到退出队列中没有待回收的任务。

为了调试方便，我们输出已经退出任务的状态码。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/task/sched.rs
/// Drop every task in the exited queue, freeing its kernel stack.
pub fn reclaim_all_exited_tasks() {
    loop {
        let task = x86_64::instructions::interrupts::without_interrupts(|| {
            let mut queue = TASK_EXITED_QUEUE.lock();
            if queue.is_empty() {
                None
            } else {
                Some(queue.remove(0).0)
            }
        });

        let Some(task) = task else { break };
        // Move the TCB onto our stack before dropping: `Drop` frees the pages
        // it currently lives on, and the drop glue must not touch them after.
        // SAFETY: exited tasks are never scheduled again, so nobody else reads
        // this TCB.
        let task = unsafe { core::ptr::read(task) };
        println!("task: reclaimed task {:?} with status {}", task, task.exit_status);
        drop(task);
    }
}
```

{% endcode %}

## 修改主任务，回收任务TCB

为了让退出的任务有机会被释放，我们需要找个地方调用它。为此，我们选择让永不退出的 `main_task` 承担释放任务资源的任务。

{% hint style="success" %}
**为什么选择主任务而不是空闲任务中回收任务资源呢？**

这其实是一个值得讨论的问题。FreeRTOS的实现是在空闲任务中回收任务资源，而现代OS（如Linux）中一般是让进程的父进程承担回收资源的任务。如果任务不是被 `fork` 出来的（也就是它的父进程是 `init`（PID1）），那么就由 `init` 任务回收资源。

但我们的内核实际上没有“父任务”的概念，系统只有一个主任务在一直跑。所以这里就选择了让主任务暂时充当 `init` 的角色。

如果主任务退出的话怎么办呢？为了解决这个问题，我们可以选择在空闲任务中释放资源。但是有一个问题：我们的主任务虽然调用了 `delay(1)` 进行阻塞延时，但阻塞的时间是比较短的（就一个tick），空闲任务能运行的时间很短，这样就导致空闲任务被“饿死”了。我曾经试过在空闲任务中回收资源，但结果是主任务一直在跑，空闲任务基本上调度不到CPU，导致任务的资源一直没办法得到回收。

目前的实现不打算显式退出主任务。毕竟这就相当于在OS中让 `init` 进程退出。但我们知道在真正的OS中， `init` 挂了以后肯定会kernel panic的，所以主任务永不退出是说得通的：）
{% endhint %}

{% code expandable="true" lineNumbers="true" %}

```rust
fn main_task(_args: TaskArgs) -> ! {
    loop {
        task::sched::reclaim_all_exited_tasks(); //new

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
            task::sched::delay(1);
        }
    }
}
```

{% endcode %}

## 试试任务退出

试试看！我们修改传给任务的参数，让它在输出指定次数后退出：

```rust
fn task1(args: TaskArgs) -> ! {
    let cnt = args[1].as_str().parse::<usize>().unwrap();
    for _ in 0..cnt {
        println!("{}", args[0]);
    }
    task::sched::exit(0);
}

fn task2(args: TaskArgs) -> ! {
    let cnt = args[1].as_str().parse::<usize>().unwrap();
    for _ in 0..cnt {
        println!("{}", args[0]);
    }
    task::sched::exit(67);
}
```

我们传给任务两个参数，第二个是输出的次数。

```rust
pub extern "C" fn main(boot_info_phys: u64) {
    // inits...

    task::spawn(task1, &["task1", "5"]);
    task::spawn(task2, &["task2", "10"]);
    task::spawn(main_task, &[]);
    task::idle::init();

    // Interrupts stay off until the first task's popfq: CURRENT_TASK is still
    // null here, so a timer tick would crash in `current_task`.
    task::sched::start_scheduler();
}
```

预期结果：任务1输出5个 `task1`，任务2输出10个 `task2`，然后成功退出。键盘输入仍然可用。任务2的退出代码是我们设置的 `67`。

![](assets/cpt4_park_and_exit/file-20261215200537785.png)