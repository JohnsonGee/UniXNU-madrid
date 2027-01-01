# 离线核对 IOHIDFamily（K3）

K3 要核对三处地址：仓库里的 [51 个跳板目标](../package/iokit/abi/ios27-24A446-v57ap/IOHIDBindings.S)、K2 已链接内核中的跳板，以及目标系统 `com.apple.iokit.IOHIDFamily` 子镜像公开定义的方法。目标固定为 iPhone18,3 的 iOS 27.0.1（24A446，V57AP）。

**目前只用合成样本测试过工具。** 发行版 fileset 可能没有保留完整的公开符号表。缺表、缺方法或缺元类都会停止核对，此时 K3 仍待验证。

## 本地运行

```sh
python3 tools/hid_target.py --work /path/to/k2-work --apple /path/to/extracted-ipsw
```

- `--work` 是 K2 的工作目录，应包含 `kernel/kernel.macho` 和 `kernel/kernel.json`。工具调用 [native_kernel](../tools/hid_bindings.py) 检查 arm64e `MH_EXECUTE`、`native-only` 记录、长度和两项 SHA-256。需要保留链接符号。
- `--apple` 是本机已解包的 IPSW 目录。按 [F3](firmware-inputs.md) 保留根目录的 `BuildManifest.plist` 和清单指定的原始 `KernelCache` 文件。K3 只需要这一项组件，不读取其他组件。预先解压的 Mach-O 不能替代原始文件。
- 需要 Python 3.11 或更新版本、项目固定版本的 UniXNU 和 `kits/XnuPrelink`。UniXNU 的解压接口在 macOS 使用 `compression_tool`，在 Linux 使用本地 `lzfse`。Windows 可以运行合成测试。

[hid_target.py](../tools/hid_target.py) 按[系统配置](../os-profiles/ios-27.0.1-24A446-v57ap/profile.toml)核对版本、构建号、机型、设备类别、芯片和板号。它检查原始文件名和 SHA-256，并在交给 `unixnu.ipsw.kernelcache` 前再次核对实际传入的字节。每次解压都使用新建的仓库外临时目录，退出时清理。工具不连接网络，不改动输入，不生成预链接镜像。原始文件和中间产物留在本机。

## 通过条件

1. 在 `MH_FILESET` 中唯一定位 `com.apple.iokit.IOHIDFamily`。只从该子镜像的 `LC_SYMTAB` 读取 `N_EXT | N_SECT` 定义，忽略局部、私有、未定义、绝对和调试符号。
2. 51 个方法及 `IOHIDDevice::gMetaClass` 都要各有一个具名定义。检查节归属和地址范围；方法的入口须四字节对齐，位于可执行段中有指令标志且能从文件读到的节。元类用于确认存在，不作为跳板目标。
3. 方法的未滑动地址须逐项匹配仓库表。再由 `hid_bindings.check()` 对照目标符号表，检查已链接跳板和 `_vm_kernel_slide` 的引用。目标方法没有公开定义时，不从指令或其他组件推测地址。

成功返回 `0`，报告目标版本、匹配数量和元类是否存在；核对失败返回 `1`。成功仅说明这些具名地址和跳板一致，无法证明类布局、运行时行为、系统签名、预链接或真机触控可用。

## 合成测试

```sh
python3 tools/check.py hid_target
```

测试临时构造 K2 文件、清单、IM4P 容器和 fileset，替换外部 LZFSE 解码器。覆盖每个方法的地址变化、目标错版、原件被替换、缺失或重复定义、不可执行段、损坏的表、链接目标错误和解压失败后的清理。无需 Apple 文件或内核编译。
