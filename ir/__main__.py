"""``python -m ir`` 入口。

为什么不写成 ``python -m ir.flow_ir``：后者会让同一个文件以 ``__main__`` 和
``ir.flow_ir`` 两个模块身份各加载一次，``NodeKind`` 变成两个不同的类对象，
跨模块的枚举比较（哪怕用 ``is``）会静默失败。走本文件可避免这个经典陷阱。
"""

from __future__ import annotations

import sys

from ir.flow_ir import _main

if __name__ == "__main__":
    sys.exit(_main())
