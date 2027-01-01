# 贡献指南

欢迎提交 Issue 和 PR，中文英文都可以。

## 可以做什么

- **写代码或补测试。** [部署与功能清单](docs/roadmap.md)列出了每项的前置条件、仓库、验证环境和验收标准。第一次参与可以选 T1.1。
- **提供读数。** 有这台手机的话，只读的寄存器和系统信息就很有用。请用 Issue 里的“真机读数”模板。
- **复核资料。** 引脚、电压和时序来自 `OS4.0.37.0.XEOCNXM`，其他版本有差别请告诉我们。

## 认领一项任务

1. 在清单中找「可接」。到[已有 Issue](https://github.com/JohnsonGee/UniXNU-madrid/issues?q=is%3Aissue+is%3Aopen) 搜编号。有人在做就留言商量分工；还没人做就用[任务模板](https://github.com/JohnsonGee/UniXNU-madrid/issues/new?template=task.yml)。
2. 标题以编号开头，例如 `[T1.1] 补 Goodix 信息列表的截断测试`。写清准备交付什么、如何验证、哪些部分留给别人。认领情况以 Issue 为准，无需先改任务表。
3. 只做一部分也可以。例如 A3 可以先接光线传感器。PR 用 `Refs #编号` 关联尚有剩余工作的 Issue，全部验收后再用 `Closes #编号`。暂时无法继续时，留言写明已有结果和下一步。

举例：T1.1 可从 [Goodix 的现有测试](tests/test_touch_protocol.py) 入手。先运行 `python3 tools/check.py touch_protocol`，再构造列表恰好结束和截断的两种输入。说明改坏边界检查时哪个用例会失败。全程只用合成数据。

## 提交代码

1. 从 `main` 开分支，一个 PR 只做一件事。
2. 新行为要有测试，而且去掉改动后测试会失败。
3. 代码变更更新 `porting.toml` 对应领域的 `findings` 或 `evidence`，用英文写。整项达到验收标准后，更新清单状态和刚解除依赖的任务；功能变化同步中英文 README 的表格和日期。
4. 运行下面两项检查，列出跳过的测试和原因。参考[测试指南](docs/testing.md)区分编译、模拟、QEMU 和真机结果。
5. 提交说明用英文祈使句，例如 `Read the battery gauge before the modules start`。

```sh
python3 tools/check.py
python3 ../UniXNU/scripts/porting-record.py check --device . --base origin/main
```

通用控制器和协议在 [UniXNU-sm8975-common](https://github.com/JohnsonGee/UniXNU-sm8975-common) 提交。跨仓任务请互相链接 Issue 和 PR，等公共仓库合入后，在本仓库同时更新 `feeds.toml` 和 `unixnu.lock` 的提交号，再跑集成检查。请写明仓库和任务编号，两边的编号各自独立。

## 代码风格

- C11 和 C++17，行宽约 120，四个空格缩进，短函数。
- 公开的名字以 `mdr_`、`Mdr` 或 `MDR_` 开头，其他都是 `static`。
- 注释写原因和事实，用简短的英文，不重复代码。
- 每个源文件开头是两行声明：

```c
// SPDX-License-Identifier: MPL-2.0
// Copyright (c) 2027, <你的名字>
```

## 来源要求

可以参考公开文档和 GPL 内核源码里的事实，不能复制代码。不要上传原厂固件、充电模块、反编译结果、手机分区镜像，或带序列号的日志。

提交 PR 表示你有权贡献这些内容，并同意以 MPL-2.0 发布。你保留自己的版权。

## 真机操作

任何写入都可能损坏手机。PR 和 Issue 里不接受要求别人刷写的步骤，除非它已经在同型号上验证过，并写明了恢复方法。
