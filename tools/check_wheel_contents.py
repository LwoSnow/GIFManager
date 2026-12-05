"""Verify a built wheel actually contains the interface and its resources.

A wheel is a second distribution channel beside the PyInstaller bundle, and it is the
one that carries no compiled Python: everything the application needs at runtime is
DATA. `pip install .` used to produce a package with zero `.qml` files and zero language
tables, because `[tool.setuptools.package-data]` point at `../../resources`, which
escapes the package directory and is silently collected as nothing. The result was an
installed application whose window could not load and whose every label was a raw
translation key - and no check noticed, because every other check runs from the source
tree.

This check runs against the wheel itself, so it fails in CI rather than for a user.

验证构建出的 wheel 确实包含界面与它的资源。

wheel 是 PyInstaller 包之外的第二条分发渠道，也是不含任何编译产物 Python 的那一条：
应用运行时需要的一切都是"数据"。`pip install .` 过去产出一个零个 `.qml`、零张语言表的包，
因为 `[tool.setuptools.package-data]` 指向 `../../resources`——那会逃出包目录，并被静默地
收集为空。结果是一个装出来窗口加载不起来、每个标签都是原始翻译键的应用——而没有任何检查
注意到，因为其它所有检查都从源码目录运行。

本检查直接针对 wheel 本身，因此它会在 CI 里失败，而不是在用户那里失败。
"""
import sys
import zipfile

# Files that must be inside the wheel for the application to run after `pip install`.
# Paths are wheel-relative (the archive root is the site-packages tree).
# wheel 内必须存在的文件，缺少任何一个，`pip install` 出来的应用就跑不起来。路径相对于
# wheel（归档根就是 site-packages 树）。
REQUIRED = (
    "gifmanager/__main__.py",
    "gifmanager/frontend/qml/app.py",
    "gifmanager/frontend/qml/qtquickcontrols2.conf",
    "gifmanager/frontend/qml/shell/Main.qml",
    "gifmanager/frontend/qml/views/LibraryPage.qml",
    "gifmanager/frontend/qml/components/StickerCard.qml",
    # The resources are installed as DATA under `share/gifmanager` (see
    # `[tool.setuptools.data-files]` and `core.paths.resources_dir`).
    # 资源作为"数据"安装到 `share/gifmanager`（见 `[tool.setuptools.data-files]` 与
    # `core.paths.resources_dir`）。
    "share/gifmanager/language/en_US.json",
    "share/gifmanager/language/zh_CN.json",
    "share/gifmanager/fonts/HarmonyOS_Sans_SC_Regular.ttf",
    "share/gifmanager/icons/gifmanager.ico",
    "share/gifmanager/update_signing_key.pem",
)

# Directories whose contents are only counted, so a wheel that ships the entry point but
# loses the rest of a directory is still caught.
# 只统计文件数量的目录，使"入口在、但目录其余文件丢失"的 wheel 也能被发现。
MINIMUM_COUNTS = (
    ("gifmanager/frontend/qml/shell/", ".qml", 1),
    ("gifmanager/frontend/qml/views/", ".qml", 2),
    ("gifmanager/frontend/qml/components/", ".qml", 5),
    ("share/gifmanager/language/", ".json", 2),
    ("share/gifmanager/fonts/", ".ttf", 3),
)


def installed_paths(names):
    # Map raw wheel entries to the paths a `pip install` produces.
    #
    # `data_files` are stored under `<dist>-<version>.data/data/<path>` inside a wheel and
    # MOVED to `<sys.prefix>/<path>` at install time, so a plain membership test against
    # the archive names reports "missing" for every resource even though the install is
    # correct. Unwrapping that prefix is what keeps the check honest.
    # 把 wheel 原始条目映射到 `pip install` 之后的路径。
    #
    # `data_files` 在 wheel 内存储为 `<dist>-<version>.data/data/<path>`，安装时被"移动"到
    # `<sys.prefix>/<path>`，因此直接对归档名做成员判断会把每个资源都报成"缺失"，即使安装是
    # 正确的。剥掉这层前缀才让检查保持诚实。
    mapping = {}
    for name in names:
        marker = ".data/data/"
        if marker in name:
            mapping[name.split(marker, 1)[1]] = name
        else:
            mapping[name] = name
    return mapping


def check(wheel_path):
    problems = []
    try:
        archive = zipfile.ZipFile(wheel_path)
    except (OSError, zipfile.BadZipFile) as exc:
        return [f"cannot open {wheel_path}: {exc}"]
    names = archive.namelist()
    installed = installed_paths(names)
    for required in REQUIRED:
        if required not in installed:
            problems.append(f"missing from the wheel: {required}")
    for prefix, suffix, minimum in MINIMUM_COUNTS:
        count = sum(1 for name in installed
                    if name.startswith(prefix) and name.endswith(suffix))
        if count < minimum:
            problems.append(f"{prefix}: {count} '{suffix}' file(s), expected"
                            f" at least {minimum}")
    # Reference files present in one wheel would mean the package-data patterns are
    # anchored wrongly; listing the count keeps the output useful without being noisy.
    # 参考文件出现在 wheel 里说明 package-data 模式写错了位置；打印计数让输出有用而不啰嗦。
    qml_count = sum(1 for name in installed if name.endswith(".qml"))
    print(f"wheel           : {wheel_path}")
    print(f"entries         : {len(names)}")
    print(f"qml files       : {qml_count}")
    print(f"language tables : {sum(1 for n in installed if n.endswith('.json'))}")
    return problems


def main(argv):
    if len(argv) < 1:
        print("usage: check_wheel_contents.py <wheel> [<wheel> ...]")
        return 2
    problems = []
    for wheel_path in argv:
        problems.extend(check(wheel_path))
    print()
    if problems:
        print("WHEEL CHECK FAILED / wheel 检查未通过")
        for problem in problems:
            print("  " + problem)
        return 1
    print("WHEEL CHECK OK / wheel 检查通过")
    print("  the interface, the translations and the bundled resources are inside")
    print("  界面、翻译与随包资源都在其中")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
