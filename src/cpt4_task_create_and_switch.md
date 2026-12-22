# 创建一个任务以及任务切换

接下来我们即将实现OS内核最具代表性的功能之一——多任务！历经千辛万苦终于来真正的OS内容了吗 \\(^o^)/

任务、进程和线程的区别也是一个老生常谈的话题了。具体而言：

- **任务** 是一个抽象的概念，它指的是由软件完成的各种活动；它的载体可以是进程或者线程；
- **进程** 是指一个正在进行中的程序实例，是OS资源分配的基本单位；
- **线程** 是进程内部的执行单元，OS调度的最小单位。

我们现在实现的 “任务” 实际上应该称作 “线程” 更贴切一点。这里及以后，我们也仿照Linux的做法，将 “线程” 和 “进程” 都抽象成 “任务”，也就是 “任务” 这个结构同时承载着调度和资源分配的功能。

同时，为了方便，我也会把 “任务” 和 “线程” 这两个名词混用，看作是同一个东西。反正知道这是什么东西就可以了：）

照例，模块布局：

```
./src/task
├── context.rs
├── mod.rs
└── sched.rs
```

## 定义一个任务

### 任务控制块 TCB

首先我们在 `task` 主模块里面，定义一个任务控制块（Task Control Block，TCB）的结构：

- `kernel_stack` 是任务栈的地址；这里有个 `kernel` 前缀，是为了将其与以后的用户栈区分开来；
- `entry` 是任务的入口函数；
- `args` 是任务的参数；
- `context` 是任务的上下文，任务切换的时候会保存和读取它。
- `stack_canary` 是一个预定义的魔数，它是用来检测是否发生栈溢出的，必须是最后一个字段。虽然我们有Guard Page这种东西，但栈溢出还是提早预防为好：）

```rust
// src/task/mod.rs
/// For stack overflow canary test. The value is `"canary\0\0"` read as 
/// a little-endian u64.
pub const STACK_CANARY_MAGIC: u64 = 0x0000_7972_616e_6163;

#[repr(C)]
pub struct Task {
    /// Base of the whole frame reservation, kept so `Drop` can release it.
    /// The TCB itself sits at the *aligned* stack base, not here.
    kernel_stack: VirtAddr,
    entry: TaskEntry,
    args: TaskArgs,
    context: TaskContext,
    // ...
    /// Last on purpose: the stack grows down into the TCB from here, so an
    /// overflow clobbers this before any other field.
    stack_canary: u64,
}
```

任务的入口定义如下：它支持传参数，目前我们将它设计为永不返回的函数：

```rust
pub type TaskEntry = fn(args: TaskArgs) -> !;
```

任务参数的定义如下：我们支持传8个参数，每个参数都是至多为32长度的字符串。为了限定大小，我们使用的是 `heapless` 的 `Vec` 和 `String` 而不是动态的。同时，我们还实现 `Index` 特性以方便地访问每个参数。

{% code expandable="true" lineNumbers="true" %}

```rust
pub const TASK_ARGS_MAX_LEN: usize = 32;
pub const TASK_ARGS_MAX_CNT: usize = 8;

#[derive(Debug, Clone)]
pub struct TaskArgs {
    args: heapless::Vec<heapless::String<TASK_ARGS_MAX_LEN>, TASK_ARGS_MAX_CNT>,
}

impl TaskArgs {
    pub fn new(args: &[&str]) -> Self {
        let mut ret = Self {
            args: heapless::Vec::new(),
        };
        for arg in args.iter() {
            let mut s = heapless::String::new();
            s.push_str(*arg).expect("task: argument too long");
            ret.args.push(s).expect("task: too many arguments");
        }
        ret
    }
}

impl Index<usize> for TaskArgs {
    type Output = heapless::String<TASK_ARGS_MAX_LEN>;

    fn index(&self, index: usize) -> &Self::Output {
        &self.args[index]
    }
}
```

{% endcode %}

### 任务上下文

任务上下文结构如下：它里面存储的是堆栈指针 `rsp` 以及SysV ABI要求的被调保存（callee-saved）寄存器。

```rust
// src/task/context.rs
#[repr(C)]
#[derive(Debug)]
pub struct TaskContext {
    pub(super) r15: u64,
    pub(super) r14: u64,
    pub(super) r13: u64,
    pub(super) r12: u64,
    pub(super) rbp: u64,
    pub(super) rbx: u64,
    /// RFLAGS captured at switch time. Restoring it re-enables interrupts for
    /// tasks switched out from an IRQ handler.
    pub(super) rflags: u64,
    pub(super) rsp: u64,
}
```

我们为它定义一些方法：

- `empty()` 返回一个占位符，它用于初始化任务控制块；
- `new()` 能够根据给定的栈顶地址 `stack_top` 和入口函数地址 `entry` 构造出一个初步的任务栈帧；我们待会在初始化任务的时候再讲它。

{% code expandable="true" lineNumbers="true" %}

```rust
impl TaskContext {
    /// Placeholder used for the throw-away context that starts the scheduler.
    pub fn empty() -> Self {
        Self {
            r15: 0,
            r14: 0,
            r13: 0,
            r12: 0,
            rbp: 0,
            rbx: 0,
            rflags: 0,
            rsp: 0,
        }
    }

    /// Build a context that starts executing `entry` on the stack ending at
    /// `stack_top`.
    pub fn new(stack_top: VirtAddr, entry: extern "C" fn() -> !) -> Self {
        // ...
    }
}

```

{% endcode %}


## 召唤一个任务

### 初始化一个 TCB

以下代码实现将任务入口和参数打包成新TCB。它做了几件事：

- 首先为任务的内核栈分配页帧。
	- 这里我们不在堆上分配栈空间，而是通过上篇文章的虚拟页帧分配器来分配大块的内存空间。这样就不会出现让本来就小的堆内存的可用空间更加雪上加霜了：）
- 其次我们通过显式访问栈空间，触发Page Fault使栈空间的每个虚拟页帧都映射到物理页帧。
	- 不然如果在任务中发生了中断，我们的内核就有可能因为将上下文压入未映射的虚拟地址，从而当作栈溢出把内核误杀了。
- 最后生成一个TCB的结构，把我们的TCB写到栈底。因为TCB和内核栈共用一段虚拟空间，所以我们要时刻监测栈溢出，防止栈溢出把TCB写坏了。这就是 `stack_canary` 字段的意义。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/task/mod.rs
use crate::mem::virt::framealloc;

pub const TASK_STACK_FRAMES: usize = 4;
pub const TASK_STACK_SIZE: usize = TASK_STACK_FRAMES * crate::mem::PAGE_SIZE_4KIB as usize;

impl Task {
    /// Allocate a kernel stack and place the TCB at its base.
    pub fn new(entry: TaskEntry, args: &[&str]) -> *mut Task {
        assert!(core::mem::size_of::<Task>() <= TASK_STACK_SIZE);

        let base = framealloc::alloc_frames(TASK_STACK_FRAMES)
            .expect("task: out of virtual frames for a kernel stack");
        let stack_top = base + TASK_STACK_SIZE as u64;

        // Pre-fault every stack page. If a task's stack touches a lazy page
        // while the CPU is pushing an interrupt frame, that push faults again
        // and double faults before the page-fault handler can ever run.
        unsafe { core::ptr::write_bytes(base.as_mut_ptr::<u8>(), 0, TASK_STACK_SIZE) };

        let task = Task {
            kernel_stack: base,
            entry,
            args: TaskArgs::new(args),
            context: TaskContext::new(stack_top, sched::task_entry_trampoline),
            // ...
            stack_canary: STACK_CANARY_MAGIC,
        };
        let tcb = base.as_mut_ptr::<Task>();
        unsafe { tcb.write(task) };
        tcb
    }
}
```

{% endcode %}

在上下文初始化时，我们将所有任务的第一次被调度上CPU的入口都设为一个跳板函数 `task_entry_trampoline`。它的任务很简单：就是去调用真正的任务入口。

```rust
// src/task/sched.rs
pub(crate) extern "C" fn task_entry_trampoline() -> ! {
    // SAFETY: switch_context stored this task's TCB before resuming its stack;
    // only one task runs on a single core.
    let task = unsafe { &*current_task() };
    (task.entry)(task.args.clone())
}
```


最后我们提供一个全局接口来召唤一个TCB出来。 `spawn` 这个名称的来源是 `std` 库中创建线程的函数：）

道理很简单：生成一个新TCB，然后把它丢到就绪队列里面。

```rust
use crate::task::sched::TASK_READY_QUEUE;

pub fn spawn(entry: TaskEntry, args: &[&str]) {
    TASK_READY_QUEUE.lock().push(sched::TaskPtr(Task::new(entry, args)));
}
```

### 实现就绪队列

就绪队列的定义如下。这里没有直接定义为 `Vec<*mut Task>`而是又包了一层 `TaskPtr` 的壳。

这是和Rust的所有权系统斗智斗勇的妥协——因为我们生成的TCB类型是 `*mut Task`的，而裸指针 `*mut T` 没有实现 `Send` 特性，也就是它不能在线程之间共享。但是我们又要用自旋锁 `Mutex` 保护它，然后编译器就报错了……

```
`*mut Task` cannot be sent between threads safely
within `Vec<*mut Task>`, the trait `Send` is not implemented for `*mut Task`
required for `Mutex<Vec<*mut Task>>` to implement `Sync`
```

这是为什么呢，因为 `Mutex` 是一个互斥锁，它实现的是独占访问。在标准库 `std::sync::Mutex<T>` 的实现中，要求泛型 `T` 必须实现 `Send` 特性，也就是它的所有权能在任务（线程）之间安全地移动。`spin::Mutex<T>` 也继承了这一点。

但我们目前是单核CPU上跑，目前没什么并发的问题，我们就套个壳 `TaskPtr`，让它实现 `Send` 特性即可：这样编译器就不会报错，显示恼人的红波浪线了。

```rust
// src/task/sched.rs
use alloc::vec::Vec;

/// Raw task pointers in the ready queue. `*mut Task` is `!Send`, but the queue
/// is only touched on a single core, never concurrently from two CPU threads.
#[repr(transparent)]
pub(super) struct TaskPtr(pub(super) *mut Task);
unsafe impl Send for TaskPtr {}

pub(super) static TASK_READY_QUEUE: spin::Mutex<Vec<TaskPtr>> = spin::Mutex::new(Vec::new());
```

### 初始化任务上下文

在任务的初始化过程中，为了能够让调度器能够切换到正确的任务上下文，我们在一开始的时候就要在栈中把上下文设置好。

这段代码做了两件事：

- 将入口函数 `entry` 的地址写入堆栈，它会被以后的上下文切换函数 `switch_context` 调用；
- 在标志寄存器 `rflags` 中设置 `IF=1`，以标示返回后启动中断。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/task/context.rs
impl TaskContext {
    /// Build a context that starts executing `entry` on the stack ending at
    /// `stack_top`.
    pub fn new(stack_top: VirtAddr, entry: extern "C" fn() -> !) -> Self {
        // The fabricated stack holds only the return address; `ret` consumes
        // it and lands in `entry`.
        let return_slot = stack_top - 8;
        unsafe { return_slot.as_mut_ptr::<u64>().write(entry as usize as u64) };

        Self {
            r15: 0,
            r14: 0,
            r13: 0,
            r12: 0,
            rbp: 0,
            rbx: 0,
            // IF=1 plus the always-set bit 1: the first task starts with
            // interrupts on, which is what delivers the pending timer tick.
            rflags: 0x202,
            rsp: return_slot.as_u64(),
        }
    }
}

```

{% endcode %}

## 任务调度

### 开始第一个任务

启动第一个任务的逻辑很简单：去就绪队列里面找一个就绪的任务。如果没有的话我们暂时panic。

实际上就绪队列没有任务的时候，应该转而去执行空闲任务；但我们现在还没有它，我们以后再加回来：）

找到第一个任务后，我们调用 `switch_context` 函数，切换到它的上下文去：

```rust
// src/task/sched.rs
/// Start task scheduler. Never returns.
pub fn start_scheduler() -> ! {
    // ...
    let next = {
        let mut queue = TASK_READY_QUEUE.lock();
        if queue.is_empty() {
            panic!("scheduler: no ready tasks");
        } else {
            queue.remove(0).0
        }
    };

    // The boot context is saved once and never resumed.
    let mut boot_context = TaskContext::empty();
    unsafe { switch_context(&mut boot_context, &(*next).context, next) };

    unreachable!("scheduler: resumed the boot context");
}
```

### 切换上下文

为了以后各种实现方便，我们需要动态维护当前具体在跑什么任务，为此，用一个 `CURRENT_TASK` 裸指针存放它。它是一个全局可变的变量，我们依旧利用原子变量提供内部可变性。

```rust
/// TCB of the task currently owning the CPU. `switch_context` updates it as
/// the stack is swapped, so it always matches the running stack.
static CURRENT_TASK: AtomicPtr<Task> = AtomicPtr::new(null_mut());

pub fn current_task() -> *mut Task {
    CURRENT_TASK.load(Ordering::Relaxed)
}
```

接下来是真正的上下文切换逻辑。因为涉及到寄存器操作需要写汇编，我们使用裸函数（Naked function）实现它。

裸函数是纯汇编编写的函数，没有编译器保存各种被调保存寄存器——因为我们需要手动改它们。

这段代码做了几件事：

- 从旧的上下文裸指针 `_old` 中，将当前的所有寄存器按 `TaskContext` 结构的布局写入旧上下文；
- 根据 `TaskContext` 的布局，将各种寄存器修改为新的任务的；
- 动态修改 `CURRENT_TASK` 指针，指向新的任务。

{% code expandable="true" lineNumbers="true" %}

```rust
#[unsafe(naked)]
extern "C" fn switch_context(_old: *mut TaskContext, _new: *const TaskContext, _next: *mut Task) {
    core::arch::naked_asm!(
        // rdi = old, rsi = new, rdx = next task. Field offsets come from the
        // #[repr(C)] TaskContext layout.
        "pushfq",
        // Keep interrupts off until the new context's popfq, so no tick can
        // observe the new rsp paired with the old CURRENT_TASK.
        "cli",
        "pop rax",
        "mov [rdi + {rflags_off}], rax",
        "mov [rdi + {r15_off}], r15",
        "mov [rdi + {r14_off}], r14",
        "mov [rdi + {r13_off}], r13",
        "mov [rdi + {r12_off}], r12",
        "mov [rdi + {rbp_off}], rbp",
        "mov [rdi + {rbx_off}], rbx",
        "mov [rdi + {rsp_off}], rsp",
        // Resume the new task; its rsp points at the return address `ret`
        // consumes.
        "mov r15, [rsi + {r15_off}]",
        "mov r14, [rsi + {r14_off}]",
        "mov r13, [rsi + {r13_off}]",
        "mov r12, [rsi + {r12_off}]",
        "mov rbp, [rsi + {rbp_off}]",
        "mov rbx, [rsi + {rbx_off}]",
        "mov rsp, [rsi + {rsp_off}]",
        "mov [rip + {current}], rdx",
        "push qword ptr [rsi + {rflags_off}]",
        "popfq",
        "ret",
        r15_off = const core::mem::offset_of!(TaskContext, r15),
        r14_off = const core::mem::offset_of!(TaskContext, r14),
        r13_off = const core::mem::offset_of!(TaskContext, r13),
        r12_off = const core::mem::offset_of!(TaskContext, r12),
        rbp_off = const core::mem::offset_of!(TaskContext, rbp),
        rbx_off = const core::mem::offset_of!(TaskContext, rbx),
        rflags_off = const core::mem::offset_of!(TaskContext, rflags),
        rsp_off = const core::mem::offset_of!(TaskContext, rsp),
        current = sym CURRENT_TASK,
    );
}

```

{% endcode %}

### 主动触发上下文切换

我们目前没有任务阻塞机制——这样一个任务就霸占着CPU，其他任务没有执行的机会了。为了让其他任务有机会运行，我们提供一个主动将当前任务让出CPU并触发任务调度的函数：

- 首先取当前任务的指针，然后从就绪队列拉下一个任务。
- 切换到新任务的上下文中去。

```rust
pub fn yield_now() {
    let cur = current_task();
    assert_stack_intact(cur);
    
    let next = x86_64::instructions::interrupts::without_interrupts(|| {
        let mut queue = TASK_READY_QUEUE.lock();
        let next = if queue.is_empty() {
            panic!("no ready tasks")
        } else {
            queue.remove(0).0
        };
        next
    });

    // SAFETY: `cur` is alive (queued unless it is idle); `next` was taken out
    // of the queue and is this task's until it yields again.
    unsafe { switch_context(&mut (*cur).context, &(*next).context, next) };
}
```

在任务调度的间隙，我们每次都定期查询是否发生了栈溢出——通过我们定义的 `stack_canary` 魔数实现。正常运行没有栈溢出时，它必须一直是我们预定义的值。

```rust
/// Panic if the task's stack overflowed into its TCB and clobbered the canary.
fn assert_stack_intact(task: *mut Task) {
    assert!(
        unsafe { (*task).stack_canary } == STACK_CANARY_MAGIC,
        "kernel stack overflow: TCB canary corrupted"
    );
}
```

## 试试多任务

搞定！我们试试在主函数里面召唤几个任务看看：

我们新建了两个任务 `task1` 和 `task2` ，交替输出 `task1` 和 `task2` 字符串。同时我们把以前轮询键盘输入的主循环放到 `main_task` 任务里面。

我们目前没有阻塞延时——只能让它空转一会然后，执行完以后让它们显式触发调度。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/main.rs
fn task1(args: TaskArgs) -> ! {
    loop {
        println!("{}", args[0]);
        for _ in 0..10000000 {};
        task::sched::yield_now();
    }
}

fn task2(args: TaskArgs) -> ! {
    loop {
        println!("{}", args[0]);
        for _ in 0..10000000 {};
        task::sched::yield_now();
    }
}

fn main_task(_args: TaskArgs) -> ! {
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
            task::sched::yield_now();
        }
    }
}

```

{% endcode %}

最后在主函数里面召唤它们！

```rust
#[unsafe(no_mangle)]
pub extern "C" fn main(boot_info_phys: u64) {
    BOOT_INFO_PHYS.call_once(|| PhysAddr::new(boot_info_phys));
    vga::init();
    traps::init();
    mem::init();

    task::spawn(task1, &["task1"]);
    task::spawn(task2, &["task2"]);
    task::spawn(main_task, &[]);

    task::sched::start_scheduler();
}
```

`cargo run` 运行看看！预期结果：`task1` 和 `task2` 交替显示在屏幕上。

![](assets/cpt4_task_create_and_switch/out.gif)