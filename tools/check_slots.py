"""Check that every `@Slot` decorator declares the arguments its method takes.

# The failure this prevents

A `@Slot(int, result=int)` on a method that takes no argument compiles, imports and looks right.
QML then
calls it with no arguments and Qt refuses:

    ImportDialog.qml:210: Error: Insufficient arguments

Nothing crashes, the log grows one warning per open, and the feature (preselecting the import
target group)
silently does nothing. Two such defects were found by hand in `bridge.py`; this tool finds them
by rule
instead of by noticing a warning.

The reverse is checked too: a slot that declares FEWER arguments than the method takes cannot be
called from
QML at all with its optional arguments, which is almost always a typo in the decorator.

# 检查每个 `@Slot` 装饰器声明的参数是否与方法实际接受的参数一致。

# 它防止的失败

在一个不接受任何参数的方法上写 `@Slot(int, result=int)` 可以编译、可以导入、看起来也对。随后 QML 用零个
参数调用它，Qt 就会拒绝：

    ImportDialog.qml:210: Error: Insufficient arguments

没有崩溃，只是每次打开都多一条警告，而功能（预选导入目标分组）静默失效。`bridge.py` 里曾手工发现两处；
本工具用规则发现它们，而不是靠注意到警告。

反向同样检查：声明参数少于方法实际参数时，QML 无法带着那些参数调用它，这几乎总是装饰器的笔误。
"""
import ast
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
# The bridge is where the QML boundary lives; other packages have no Slot decorators at all.
# 桥层是 QML 边界所在；其它包里根本没有 Slot 装饰器。
TARGETS = ("gifmanager/frontend/qml/bridge.py",)


def _slot_arity(node):
    # Declared argument count of the first `@Slot(...)` on this definition, or None when it has
    # none.
    # 该定义上第一个 `@Slot(...)` 声明的参数个数，没有则为 None。
    for decorator in node.decorator_list:
        if not isinstance(decorator, ast.Call):
            continue
        name = getattr(decorator.func, "id", "") or getattr(decorator.func, "attr", "")
        if name != "Slot":
            continue
        # The positional arguments ARE the declared types (`result=` is a keyword, not a parameter).
        # 位置参数"就是"声明的类型（`result=` 是关键字参数，不是形参）。
        return len(decorator.args)
    return None


def _method_arity(node):
    params = [argument for argument in node.args.args if argument.arg != "self"]
    return len(params) + len(node.args.kwonlyargs)


def main():
    findings = []
    checked = 0
    for target in TARGETS:
        path = ROOT / target
        if not path.is_file():
            print(f"missing: {target}")
            return 1
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            declared = _slot_arity(node)
            if declared is None:
                continue
            checked += 1
            actual = _method_arity(node)
            if declared != actual:
                findings.append((target, node.lineno, node.name, declared, actual))

    print(f"slot check / Slot 检查: {checked} slot(s) inspected")
    if findings:
        print(f"SLOT CHECK FAILED / Slot 检查未通过 ({len(findings)} finding(s))")
        for target, lineno, name, declared, actual in findings:
            print(f"  {target}:{lineno}: {name} declares {declared} argument(s), takes {actual}")
        print("  A QML call will fail with \"Insufficient arguments\" when these disagree.")
        print("  两者不一致时，QML 调用会以 Insufficient arguments 失败。")
        return 1
    print("  every @Slot matches its method's parameter count / 每个 @Slot 都与其方法参数个数一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
