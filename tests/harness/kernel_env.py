"""原生内核的测试隔离辅助：默认关闭内核，并提供基于绝对路径的假内核启动参数。

为什么需要
----------
内核是壳进程的共享 sidecar。测试如果误从真实构建产物或环境变量拉起它，用例就会
依赖机器上装了什么，并且留下后台进程。设计（3.4）约定：常规测试默认把
`CUBBY_NATIVE_KERNEL` 置为 `off`，协议级测试用显式注入的假内核 argv；真实内核
验证只走 `tools/debug/kernel_session.py` 与 CI 的 `kernel-e2e` job。

S1 直接用子进程 + JSON 行驱动假内核（`fake_kernel_argv`）；S3 起协议级用例用
`KernelProcess(argv=...)` 注入假内核（`fake_kernel_process` 是构造该注入的工厂）。
本模块不在顶层 import 任何内核模块，延迟 import 保证 S1 的骨架用例不依赖 S3。

用法：
    from tests.harness import kernel_env

    def setUpModule():
        kernel_env.set_kernel_off()                 # CUBBY_NATIVE_KERNEL=off

    with kernel_env.kernel_off():                   # 只在一个块内关闭
        ...

    argv = kernel_env.fake_kernel_argv('--mode', 'reorder')   # 绝对路径 + sys.executable -u
"""

from __future__ import annotations

import contextlib
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

#: 3.4：环境变量只接受可执行文件路径或 `off`，测试隔离用 `off`。
ENV_VAR = 'CUBBY_NATIVE_KERNEL'

#: 假内核脚本的绝对路径（`KernelProcess` 的 cwd 固定在系统临时目录，不能靠相对路径）。
FAKE_KERNEL_PATH = Path(__file__).resolve().parent / 'fake_kernel.py'


def fake_kernel_argv(*args: str) -> list[str]:
    """假内核的启动 argv：`[sys.executable, '-u', <绝对路径>, *args]`（逐行 flush）。"""
    return [sys.executable, '-u', str(FAKE_KERNEL_PATH), *args]


def set_kernel_off() -> str | None:
    """把 `CUBBY_NATIVE_KERNEL` 置为 `off`，返回原值（`None` 表示原本未设置）。

    直接 `unittest` / `discover` 不会经过 `tools/plugin_ci.py` 的默认值，所以加载
    壳后端的测试模块要在 `setUpModule` 里自己调用它；`tools/plugin_ci.py` 的
    `setdefault` 只是兜底。
    """
    previous = os.environ.get(ENV_VAR)
    os.environ[ENV_VAR] = 'off'
    return previous


def restore_kernel_env(previous: str | None) -> None:
    """恢复 `set_kernel_off` 之前的值；`None` 表示删除该变量。"""
    if previous is None:
        os.environ.pop(ENV_VAR, None)
    else:
        os.environ[ENV_VAR] = previous


@contextlib.contextmanager
def kernel_off() -> Iterator[None]:
    """上下文形式：块内 `CUBBY_NATIVE_KERNEL=off`，离开时恢复原值。"""
    previous = set_kernel_off()
    try:
        yield
    finally:
        restore_kernel_env(previous)


def fake_kernel_process(*args: str, **kwargs: Any) -> Any:
    """构造注入用的 `KernelProcess`：假内核只经绝对路径 argv 传入（S3 起可用）。

    `args` 是假内核的命令行参数（如 `'--mode', 'cancel_ok'`），`kwargs` 透传给
    `KernelProcess`（`handshake_timeout` 等测试级注入点）。
    """
    try:
        from shell.backend.native_kernel import KernelProcess
    except ImportError as exc:
        raise RuntimeError(
            'fake_kernel_process 需要 S3 的 shell.backend.native_kernel.KernelProcess；'
            'S1 的骨架用例直接用 fake_kernel_argv 起子进程') from exc
    return KernelProcess(argv=fake_kernel_argv(*args), **kwargs)
