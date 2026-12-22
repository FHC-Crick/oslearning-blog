# 互斥量 `Mutex`

本文主要参考了这个网页：[https://zhuanlan.zhihu.com/p/1923342140324446546](https://zhuanlan.zhihu.com/p/1923342140324446546)

有了信号量 `Semaphore` 以后，我们就可以实现自己的互斥（Mutual Exclusion）锁 `Mutex` 了。

互斥锁是信号量的经典应用之一：它允许对临界资源进行保护，以确保同一时刻下只有一个任务能够安全地访问它。如果任务上锁失败，就暂时阻塞任务（资源不可用）。

我们在有多任务以前，为了Rust编译器的内存安全和线程安全考虑，就已经在很多数据结构上（比如堆、虚拟内存池）就使用了自旋锁版本的Mutex。但是在多任务情况下，如果任务一直抢不到锁就一直挂在那里轮询，这样就白白占用CPU时间了。因此，我们使用信号量实现自己的更优雅的锁。

## 定义一个互斥量

首先我们定义一个互斥锁类型 `Mutex<T>`，它允许对任意类型 `T` 的数据实现独占访问。

```rust
// src/sync/mutex.rs
use crate::sync::semaphore::Semaphore;

pub struct Mutex<T> {
    sem: Semaphore,
    data: UnsafeCell<T>,
}

unsafe impl<T> Sync for Mutex<T> where T: Send {}
```

在初始化一个Mutex时，初始化信号量的初值为1。这样就表明：同一时刻只有1个任务能够共享访问该数据，这样就实现了独占访问。

```rust
impl<T> Mutex<T> {
    pub const fn new(data: T) -> Self {
        Self { sem: Semaphore::new(1), data: UnsafeCell::new(data) }
    }
}
```

## 上锁和解锁

有了信号量后，上锁/解锁的操作很简单——只需要获取/释放它内部的信号量即可。

```rust
impl<T> Mutex<T> {
    pub fn lock(&self) -> MutexGuard<'_, T> {
        self.sem.take();
        MutexGuard { mutex: self }
    }

    pub fn unlock(&self) {
        self.sem.release();
    }
}
```

为了更方便地访问内部数据，以及贯彻RAII（资源获取即初始化）的思想，我们给数据套一层保护壳 `MutexGuard`，这样带锁的变量在离开作用域时就会自动解锁了。

{% code expandable="true" lineNumbers="true" %}

```rust
pub struct MutexGuard<'a, T> {
    mutex: &'a Mutex<T>,
}

impl<T> Deref for MutexGuard<'_, T> {
    type Target = T;

    fn deref(&self) -> &Self::Target {
        unsafe { &*self.mutex.data.get() }
    }
}

impl<T> DerefMut for MutexGuard<'_, T> {
    fn deref_mut(&mut self) -> &mut Self::Target {
        unsafe { &mut *self.mutex.data.get() }
    }
}

impl<T> Drop for MutexGuard<'_, T> {
    fn drop(&mut self) {
        self.mutex.unlock();
    }
}
```

{% endcode %}


## 试试互斥锁

试试！我们将上一篇文章的“生产者——消费者”模型用我们的互斥锁替代：

```rust
use crate::sync::mutex::Mutex;
static BUFFER: Mutex<VecDeque<u8>> = Mutex::new(VecDeque::new());
```

其他代码不变。预期结果：和上一章一样。这里就不贴运行截图了：）

## 再试试互斥锁：哲学家用餐问题

就这么点？让我们试试更多测试用例（笑）。比如：经典的哲学家用餐问题：

有 `N` 个哲学家，坐在圆桌上。两个哲学家之间有一根筷子。哲学家们就做两件事：

- 吃饭：拿上左边和右边各一根筷子，两根筷子才能吃饭嘛：）
- 思考：不能吃饭时，就什么都不做。

哲学家们不会互相交谈。任务：设计一个好办法，让每一个哲学家都能在吃饭和思考两种状态交替下去。

这里采用一个比较简单的解法：

- 定义一个“筷子”数组，每个“筷子”是一个互斥量，表示一个筷子只有一名哲学家能持有。
- 防死锁限流：我们定义一个信号量 `SEM_MAX_CHOPSTICK_HOLDERS`，表示最多只能有 `N - 1` 个哲学家拿筷子。如果不这样做，某个时刻正好每个哲学家都拿一根筷子，恰好都在等第二根——这样就死锁了。

{% code expandable="true" lineNumbers="true" %}

```rust
const NR_PHILOSOPHERS: usize = 5;
const SEM_MAX_CHOPSTICK_HOLDERS: Semaphore = Semaphore::new(NR_PHILOSOPHERS - 1);

static CHOPSTICKS: [Mutex<()>; NR_PHILOSOPHERS] = [const { Mutex::new(()) }; NR_PHILOSOPHERS];

fn philosopher_task(args: TaskArgs) -> ! {
    let id = args[0].as_str().parse::<usize>().unwrap();
    loop {
        SEM_MAX_CHOPSTICK_HOLDERS.take();
        let g1 = CHOPSTICKS[id].lock();
        let g2 = CHOPSTICKS[(id + 1) % NR_PHILOSOPHERS].lock();
        println!("philosopher_task[{id}] eating...");
        task::sched::delay(200);
        drop(g2);
        drop(g1);
        SEM_MAX_CHOPSTICK_HOLDERS.release();
        task::sched::delay(100);
    }
}

fn philosophers_generator_task(_args: TaskArgs) -> ! {
    for i in 0..NR_PHILOSOPHERS {
        task::spawn(philosopher_task, &[i.to_string().as_str()]);
    }
    task::sched::exit(0);
}
```

{% endcode %}

这里有个坑：我们是在任务中召唤（`spawn`）任务，如果任务生成的过程中被调度打断（`spawn` 函数是需要取就绪队列的锁的），那么在第一次定时器中断调度时就死锁了。

因此，我们要在生成任务时进入一个关中断的临界区：

```rust
// src/task/mod.rs
pub fn spawn(entry: TaskEntry, args: &[&str]) {
    // Build the task before touching the queue: allocating and zeroing the
    // stack is slow, and a timer tick must never spin on TASK_READY_QUEUE.
    let task = Task::new(entry, args);
    x86_64::instructions::interrupts::without_interrupts(|| {
        TASK_READY_QUEUE.lock().push(sched::TaskPtr(task));
    });
}

```

或者在 `philosophers_generator_task` 任务中关中断生成任务，两种方法各选其一。

试试！它应该产生类似这样的输出（每次执行的结果都会不同）。但同一时刻最多只能有2位哲学家吃饭，也就是同时输出两条信息。原因很明显：五个哲学家，五根筷子，吃饭要用两根筷子，所以最多就是 `floor(5 / 2) = 2` 个哲学家吃饭。

```
philosopher_task[0] eating...
philosopher_task[2] eating...
task: reclaimed task Task: entry 0xffff8000001238f0, args TaskArgs { args: [] } with status 0
philosopher_task[1] eating...
philosopher_task[4] eating...
philosopher_task[0] eating...
philosopher_task[3] eating...
philosopher_task[4] eating...
philosopher_task[2] eating...
philosopher_task[3] eating...
philosopher_task[1] eating...
```

![](assets/cpt5_mutex/202612352101650.gif)