# 克里克的操作系统学习笔记

一个使用Rust编写的，x86\_64位架构的简易操作系统内核blog。最初是做RISCV64的，但后面想试试更多架构，于是就从x86继续了：）

同时记录Rust与操作系统学习的过程。

这篇文章更偏向于踩坑记录而不是教程，所以我可能会略过一下代码的实现细节，而更多地讲述实验现象（甚至它还有可能是错的：）

[源码仓库](https://github.com/FHC-Crick/oslearning)

[最小内核，快进到第二章](https://github.com/FHC-Crick/oslearning-minimal-rust-kernel)

[博客仓库](https://github.com/FHC-Crick/oslearning-blog)

## 碎碎念

最近突发奇想，想编写一个操作系统。不只是对这方面比较感兴趣，最近做的项目中使用了很多（RT）OS的东西，也不禁想要了解OS里面内部的原理是什么东西了。

在大三的时候，我上了学院的嵌入式系统课。是讲ARM处理器和操作系统的东西的。在上完了嵌入式后，我开始接触了Linux。然后我发现我开始享受配置Linux的一切过程——从折腾美化到日用，再到学习简易运维，最终想要了解它背后的原理是怎样的。

同时也是兼有怀念我的本科生活的一份意义所在——我永远也不会忘记当初的日子的，大三那一年是我过得最充实的一年。

我打算给它起名叫”嵌入式回响“ （ `embedded-echoes` ）——当然这是在这个blog写完以后的后话了。在编写它的过程中，我想到了以前的自己，还有我曾经为了理想和兴趣奋斗的一切。

## 开发环境

* `(x86_64-elf-)as`、`ld`
* Rustup + Rust nightly，2024 version
* QEMU v11.1.3
* 至少需要一个bash语法兼容的shell（笑）

## 待办

* 把第一章给写完

## 参考资料

* <a href="https://os.phil-opp.com/zh-CN/" target="_blank">Writing an OS in Rust</a> （第一版、第二版）
* <a href="https://rcore-os.cn/rCore-Tutorial-Book-v3/index.html" target="_blank">清华大学 rCore 系统教程</a>
* 网上找的RV64 OS Blog：<a href="https://rcore-os.cn/osblog-translation/index.html" target="_blank"><https://rcore-os.cn/osblog-translation/index.html></a>
* 《操作系统真象还原》郑钢
