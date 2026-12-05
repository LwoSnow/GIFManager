"""Launcher for the QML interface.

This is the only front-end launcher left: the retired Qt Widgets shell and its
`gifmanager_qt.py` entry point were removed. It enables development imports when run
from a checkout, then hands control to the QML shell.

QML 界面的启动器。

这是剩下的唯一前端启动器：已退役的 Qt Widgets 外壳及其 `gifmanager_qt.py` 入口都已移除。
它从源码目录运行时启用开发导入，随后把控制权交给 QML 外壳。
"""
import os
import sys


def _enable_checkout_imports():
    # When run as `python apps/gifmanager_qml.py` from a checkout, the package
    # directory is the script's parent's parent. Installing it on `sys.path` here
    # is what makes a source run work without an editable install.
    # 在源码目录以 `python apps/gifmanager_qml.py` 运行时，包目录是脚本父目录的父目录。
    # 在此把它加入 `sys.path`，使源码运行无需可编辑安装即可工作。
    if __package__:
        return
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if root not in sys.path:
        sys.path.insert(0, root)


def main(argv=None):
    _enable_checkout_imports()
    from gifmanager.frontend.qml.app import run

    return run(argv)


if __name__ == "__main__":
    sys.exit(main())
