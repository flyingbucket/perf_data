# perf HPC数据采集

perf可以读取一个进程的HPC（harkware performance counter），从而监控程序的运行状况。
这些数据可以在程序运行过程中构成一个时间序列，结合系统cpu核心数、cache大小、内存带宽等的基本硬件信息，
可以构造出一个数据集。后续可以展开研究，比如预测一个程序迁移到其他硬件上的性能表现以及可能的性能瓶颈，
预测一个程序在其他硬件上可能的所需运行时间等等。

目前在数据的采集阶段我们依据“应采尽采”的原则，perf在本机器上支持的各类HPC数据都应该采集，如果可能同时
采集整个系统的背景运行负载（比如cpu占用率、内存占用、内存带宽的占用等等）。

我们考虑目前显示用SPEC cpu2017测试套件(benckmark/cpu2017)的程序作为示例，
采集这些程序的上述运行数据，首先在本机器上进行采集。

## 结构

每台机器有多个编译配置文件，一个编译配置文件可以编译、运行多个benchmakr并生成记录。

.
├── benchmark   # SPEC套件安装位置，gitignore
├── data        # 生成的数据集存放位置,gitignore
└── machines    # 每台机器的编译SPEC配置文件和benchark运行、采集脚本

machines
└── magi_tp
    ├── compile_cfgs
    │   └── linux_gcc_native.cfg
            etc.
    └── scripts
        └── bench_505.mcf_r.sh
            etc.
bash脚本可以提供几个flag,调节基本的运行参数并穿透进去（spec规模、perf采集组、采集频率等）

data/是生成的数据，结构从逻辑上应与machines/一致,实际结构是由scripts代码逻辑决定的。
