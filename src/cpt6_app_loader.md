# 应用加载器

有了用户态的独立可执行文件后，下一步：想个办法能够运行这些程序。

{% hint style="warning" %}
**注意**

本章的代码编译可以跨平台，但是只能在Linux x86\_64上执行。
{% endhint %}

## 位置无关可执行程序（PIE）

还记得当初我们在[独立可执行程序](./cpt1_freestanding_exec.md#修复又一个段错误)那一章的时候，遇到的“位置无关可执行程序（PIE）”吗？当时我们在编译为独立程序的时候，遇到了PIE的重定位问题。

在那时我们简要介绍了一下PIE是什么东西：

> 位置无关可执行程序（Position Independent Executable/Code，PIE/PIC）主要是用于共享库中，起始地址一般都是0。这样，内核就可以在共享库加载的过程中，动态地调整每一个共享库被加载到哪个内存地址，而不用担心加载后库使用的内存地址是否会改变。

现在正是需要它的时候——我们希望最后产生的用户程序裸二进制能够在内存的任意位置都能正确的运行，正好是PIE的用武之地。

### 全局偏移表（GOT）

为了实现位置无关的重定位（毕竟我们还要处理各种链接 `core` 库的事情），PIE程序使用了一个叫作全局偏移表（Global Offset Table，GOT）的数据结构存储各种符号的偏移量。

有了GOT以后，我们顺带回答一下为什么当时第一章独立程序的时候会段错误了：

当时我们的PIE程序没有处理重定位的问题，也就是没有加载GOT表。当尝试访问外部函数（如 `core::fmt::write_fmt` ）的时候，访问了一个无效的GOT表，这样就导致跳转到错误的地方，导致段错误了。

为了解决GOT的加载问题，我们在 `lib.rs` 中增加一段跳板函数，它用于加载GOT表并跳转到真正的入口点 `_start`：

又要写汇编了，还是请AI大人来吧（笑

{% code expandable="true" lineNumbers="true" %}

```rust
// Apply R_X86_64_RELATIVE relocs using the actual load address, then enter
// `_start`. Linked at vaddr 0, so the lea of `_reloc_start` is the image base.
#[cfg(target_os = "none")]
core::arch::global_asm!(
    r#"
    .pushsection .text.entry, "ax", @progbits
    .globl _reloc_start
    .type _reloc_start, @function
    .align 16
_reloc_start:
    lea rax, [rip + _reloc_start]
    lea rcx, [rip + __rela_start]
    lea rdx, [rip + __rela_end]
1:
    cmp rcx, rdx
    jae 2f
    mov r8, [rcx]
    mov r9d, [rcx + 8]
    mov r10, [rcx + 16]
    add rcx, 24
    cmp r9d, 8
    jne 1b
    add r10, rax
    mov [rax + r8], r10
    jmp 1b
2:
    jmp _start
    .popsection
    "#
);
```

{% endcode %}

### 创建链接器脚本

为了能够生成真正的PIE程序，我们写个链接器脚本。它做了几件事：

- 将起始地址设为 `0`，这样在映像中我们就能直接加载裸二进制，而不用加偏移量。
- 设置入口点为我们的跳板函数 `_reloc_start`；
- 链接各种数据段（`.text`，`.data`，`.rodata`，`.bss` 以及GOT表等等）。

{% code title="linker.ld" expandable="true" lineNumbers="true" %}

```c
OUTPUT_FORMAT(elf64-x86-64)
OUTPUT_ARCH(i386:x86-64)
ENTRY(_reloc_start)

/* One RWX load segment linked at 0. The raw binary is that segment;
 * the kernel copies it anywhere and jumps to the first byte. */
PHDRS
{
    ram PT_LOAD FLAGS(7);
}

SECTIONS
{
    . = 0;

    .text : {
        KEEP(*(.text.entry))
        *(.text .text.*)
    } : ram

    .rodata : ALIGN(16) {
        *(.rodata .rodata.*)
        *(.srodata .srodata.*)
        *(.rodata.cst*)
    } : ram

    .data.rel.ro : ALIGN(16) {
        *(.data.rel.ro .data.rel.ro.*)
    } : ram

    .rela.dyn : ALIGN(8) {
        __rela_start = .;
        KEEP(*(.rela.*))
        __rela_end = .;
    } : ram

    .got : ALIGN(8) {
        *(.got .got.*)
    } : ram

    .data : ALIGN(16) {
        *(.data .data.*)
        *(.sdata .sdata.*)
    } : ram

    .bss : ALIGN(16) {
        *(.bss .bss.*)
        *(.sbss .sbss.*)
        *(COMMON)
    } : ram

    /DISCARD/ : {
        *(.eh_frame*)
        *(.comment)
        *(.note*)
        *(.interp)
        *(.dynsym)
        *(.dynstr)
        *(.gnu.hash)
        *(.hash)
        *(.dynamic)
        *(.plt)
        *(.got.plt)
        *(.gcc_except_table*)
    }

    ASSERT(_reloc_start == 0, "_reloc_start must sit at vaddr 0 so a raw binary can be entered at its first byte")
}

```

{% endcode %}



### 链接出PIE程序

为了能够链接出PIE程序，我们在 `.cargo/config.toml` 中增加链接器参数，叫它生成位置无关的代码出来：

```toml
[target.x86_64-unknown-none]
rustflags = [
    "-C", "relocation-model=pic",
    "-C", "link-arg=-Tlinker.ld",
    "-C", "link-arg=-pie",
    "-C", "link-arg=--image-base=0",
    "-C", "link-arg=-z",
    "-C", "link-arg=text",
    "-C", "link-arg=-u",
    "-C", "link-arg=_reloc_start",
]
```




## 创建应用映像

我们的内核目前还没有ELF解析器，因此目前只能通过加载裸二进制程序的方式运行用户态程序。为了实现这一点，我们创建一个内核映像文件，下一章我们就把它动态链接到内核里面。

为了将ELF格式的程序打包成裸二进制，我们写个Makefile来控制编译流程。这个Makefile做了两件事：

- `cargo build` 构造出各个应用（ELF格式）；
- 从 `src/bin/*.rs` 中去读各个应用的文件名，`cargo build` 会在 `./target/x86_64-unknown-none/debug` 生成对应的ELF格式文件；
- 将各个ELF用 `objcopy` 转为裸二进制；
- 调用Python写的打包脚本 `pack_img.py` 生成最终应用映像 `userspace-apps.img`。

{% code expandable="true" lineNumbers="true" %}

```makefile
TARGET     := x86_64-unknown-none
PROFILE    ?= debug
IMG        := userspace-apps.img
BINS       := $(sort $(basename $(notdir $(wildcard src/bin/*.rs))))

ifeq ($(PROFILE),release)
  CARGO_PROFILE := --release
  OUT_DIR    := target/$(TARGET)/release
else
  CARGO_PROFILE :=
  OUT_DIR    := target/$(TARGET)/debug
endif

ELFS       := $(addprefix $(OUT_DIR)/,$(BINS))
RAWS       := $(addsuffix .bin,$(ELFS))
CARGO_BINS := $(foreach b,$(BINS),--bin $(b))

.PHONY: all apps img loader clean

all: img loader

apps:
	cargo build --features bare --target $(TARGET) $(CARGO_PROFILE) $(CARGO_BINS)

$(OUT_DIR)/%.bin: $(OUT_DIR)/%
	objcopy -O binary $< $@

img: apps $(RAWS) pack_img.py Makefile
	@test $(words $(BINS)) -le 255 || { echo "too many apps for u8 count" >&2; exit 1; }
	python3 pack_img.py $(IMG) $(RAWS)

loader:
	cargo build $(CARGO_PROFILE)

clean:
	cargo clean
	rm -f $(IMG)

```

{% endcode %}

`pack_img.py` 是一个Python写的打包器脚本，它将各个应用程序裸二进制打包到一个镜像文件中。为了更方便地加载应用程序，我们在映像的开头插入了一个映像头。现在的映像格式是这样：

| Offset | Type  | Function           |
| ------ | ----- | ------------------ |
| `0x0`  | `u8`  | 映像头：表示有多少个程序。      |
| `0x1`  | `u64` | 映像头：第0个程序在映像内的偏移量。 |
| `0x9`  | `u64` | 映像头：第0个程序的大小。      |
| `0x11` | `u64` | 映像头：第1个程序的偏移量      |
| `0x19` | `u64` | 映像头：第1个程序的大小       |
| ……     | ……    | ……                 |
| `...`  | `...` | 代码区：这里存放各个程序的裸二进制。 |

{% code expandable="true" lineNumbers="true" %}

```python
#!/usr/bin/env python3
"""Pack raw userspace binaries into userspace-apps.img.

Layout (little-endian):
  u8 app_count
  for each app: u64 offset, u64 size
  concatenated payloads
"""
import struct
import sys
from pathlib import Path


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("usage: pack_img.py <out.img> [app.bin ...]")
    out = Path(sys.argv[1])
    bins = sys.argv[2:]
    n = len(bins)
    if n > 255:
        raise SystemExit("too many apps for u8 count")
    payloads = [Path(b).read_bytes() for b in bins]
    off = 1 + 16 * n
    hdr = bytearray([n])
    body = bytearray()
    for p in payloads:
        hdr += struct.pack("<QQ", off, len(p))
        body += p
        off += len(p)
    out.write_bytes(hdr + body)
    print(f"{out}: {n} apps, {len(hdr) + len(body)} bytes")
    for i, b in enumerate(bins):
        print(f"  [{i}] {Path(b).stem}")


if __name__ == "__main__":
    main()

```

{% endcode %}

## Linux下的用户程序加载器

我们现在有用户程序映像了。现在我们就来演示如何加载它！我们首先写一个简易的加载器看看！

我们新建 `src/main.rs`，它是一个 `std` 环境下的程序，能够使用Linux的系统调用实现加载裸二进制并运行它。

```
./src
├── bin
│   ├── fib.rs
│   ├── helloworld.rs
│   ├── ring3hlt.rs
│   └── segfault.rs
├── lib.rs
├── main.rs       // new
├── print.rs
└── syscall.rs
```

同时，我们在 `Cargo.toml` 中，把 `cargo run` 默认执行的程序指向应用加载器，这样我们就能方便地运行它：

{% code expandable="true" lineNumbers="true" %}

```toml
[package]
name = "oslearning-userspace"
version = "0.1.0"
edition = "2024"
default-run = "oslearning-userspace"

[features]
# Freestanding userspace apps; built by Makefile for x86_64-unknown-none.
bare = []

[dependencies]

[profile.dev]
panic = "abort"

[profile.release]
panic = "abort"

[[bin]]
name = "helloworld"
required-features = ["bare"]
test = false
bench = false

[[bin]]
name = "ring3hlt"
required-features = ["bare"]
test = false
bench = false

# "segfault" and "fib" bin...
```

{% endcode %}

### Rust映像加载器

以下是映像加载器的主逻辑：`cargo run` 支持传一个数字参数 `0..n`，代表待运行的程序号。

- 处理命令行参数：如果不传或者传了不合法的参数，输出 `usage()` 使用方法后退出。
- 获取映像路径并读取映像文件。如果文件读取失败，报错退出。
- 然后解析映像头，找到程序的偏移量以及大小；
- 将程序加载到内存，然后运行之。

{% code expandable="true" lineNumbers="true" %}

```rust
// src/main.rs
use std::env;
use std::fs;
use std::path::PathBuf;
use std::process;

fn main() {
    let mut args = env::args().skip(1);
    let idx: usize = match args.next() {
        Some(s) => match s.parse() {
            Ok(n) => n,
            Err(_) => usage(),
        },
        None => usage(),
    };
    if args.next().is_some() {
        usage();
    }

    let path = img_path();
    let img = fs::read(&path).unwrap_or_else(|e| {
        eprintln!("failed to read {}: {e} (run `make` first)", path.display());
        process::exit(1);
    });
    let (count, apps) = parse_header(&img);
    if idx >= count as usize {
        eprintln!("app index {idx} out of range (count={count})");
        process::exit(1);
    }
    let (start, size) = apps[idx];
    let start = start as usize;
    let size = size as usize;
    let end = start.checked_add(size).unwrap_or_else(|| {
        eprintln!("app {idx} range overflow");
        process::exit(1);
    });
    if end > img.len() {
        eprintln!("app {idx} is outside the image");
        process::exit(1);
    }
    load_and_run(&img[start..end]);
}

fn usage() -> ! {
    eprintln!(
        "usage: {} <app-index>",
        env::args().next().unwrap_or_else(|| "loader".into())
    );
    process::exit(1);
}
```

{% endcode %}

以下代码获取映像路径：

```rust
fn img_path() -> PathBuf {
    if let Ok(p) = env::var("USERSPACE_APPS_IMG") {
        return PathBuf::from(p);
    }
    let cwd = PathBuf::from("userspace-apps.img");
    if cwd.exists() {
        return cwd;
    }
    if let Ok(dir) = env::var("CARGO_MANIFEST_DIR") {
        return PathBuf::from(dir).join("userspace-apps.img");
    }
    cwd
}
```


### 解析映像头

当有了映像文件以后，我们就可以按刚才的协议解析映像头部了：

{% code expandable="true" lineNumbers="true" %}

```rust
fn parse_header(img: &[u8]) -> (u8, Vec<(u64, u64)>) {
    if img.is_empty() {
        eprintln!("userspace-apps.img is empty");
        process::exit(1);
    }
    let count = img[0];
    let header_len = 1 + 16 * count as usize;
    if img.len() < header_len {
        eprintln!("userspace-apps.img header truncated");
        process::exit(1);
    }
    let mut apps = Vec::with_capacity(count as usize);
    for i in 0..count as usize {
        let off = 1 + i * 16;
        let start = u64::from_le_bytes(img[off..off + 8].try_into().unwrap());
        let size = u64::from_le_bytes(img[off + 8..off + 16].try_into().unwrap());
        apps.push((start, size));
    }
    (count, apps)
}
```

{% endcode %}

### 加载应用程序

有了裸二进制后，我们还需要把它加载到内存中。为此，我们需要使用Linux的 `mmap` 系统调用创建一个内存映射。`mmap` 函数的声明长这样，它支持六个参数：

- `addr`：待映射的虚拟内存首地址。设为 `NULL` 以让内核自动选择。
- `len`：待映射的内存长度。
- `prot`：映射权限（读/写/执行）。
- `flags`：映射标志：
	- `MAP_PRIVATE`：表明映射为线程私有。
	- `MAP_SHARED`：表明映射支持在线程间共享。这里我们只用到了线程私有映射。
	- `MAP_PRIVATE`：表示匿名映射，不对应到任何文件。
- `fd`：待映射到内存的文件描述符。匿名映射为 `-1`。
- `offset`：文件的偏移量，默认为 `0`。

```rust
const PROT_READ: i32 = 1;
const PROT_WRITE: i32 = 2;
const PROT_EXEC: i32 = 4;
const MAP_PRIVATE: i32 = 0x02;
const MAP_ANONYMOUS: i32 = 0x20;
const MAP_FAILED: usize = usize::MAX;

unsafe extern "C" {
    fn mmap(
        addr: *mut u8,
        len: usize,
        prot: i32,
        flags: i32,
        fd: i32,
        offset: i64,
    ) -> *mut u8;
}
```

接下来我们就可以实现内核映射了！这段代码做了几件事：

- 创建一个权限为 `rwx` 的内存区域 `mem`，然后将获取到的裸二进制写进去。
- 使用 `std::mem::transmute` 强制转换我们的裸二进制区域 `mem` 为一个函数指针 `entry`。
- 最后跳转到我们的应用。

{% code expandable="true" lineNumbers="true" %}

```rust
fn load_and_run(bytes: &[u8]) -> ! {
    let len = bytes.len();
    if len == 0 {
        eprintln!("app image is empty");
        process::exit(1);
    }
    let mem = unsafe {
        mmap(
            std::ptr::null_mut(),
            len,
            PROT_READ | PROT_WRITE | PROT_EXEC,
            MAP_PRIVATE | MAP_ANONYMOUS,
            -1,
            0,
        )
    };
    if mem as usize == MAP_FAILED {
        eprintln!("mmap RWX failed");
        process::exit(1);
    }
    unsafe {
        std::ptr::copy_nonoverlapping(bytes.as_ptr(), mem, len);
        let entry: extern "C" fn() -> ! = std::mem::transmute(mem);
        entry();
    }
}
```

{% endcode %}

## 试试应用加载器

终于写完了！我们用一个shell指令批量运行它们看看：

```bash
for i in $(seq 0 3); do
	echo "===> Running app $i..."
	cargo run $i
	echo "===> App $i exited with $?"
done
```

效果：第0个程序（`fib`）、第1个程序（`helloworld`）正常退出；第2、3个段错误，返回值 `139`。

![](assets/cpt6_app_loader/file-20261222002414801.png)