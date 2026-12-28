"""Todo sinal emitido em ui/graphics_view*.py precisa estar declarado na GraphicsView (bug scale_calibrated)."""
import ast, glob, os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _declared():
    tree = ast.parse(open(os.path.join(HERE, "ui", "graphics_view.py"), encoding="utf-8").read())
    out = set()
    for c in ast.walk(tree):
        if isinstance(c, ast.ClassDef):
            for st in c.body:
                if isinstance(st, ast.Assign) and isinstance(st.value, ast.Call) and getattr(st.value.func, "id", "") == "Signal":
                    out.add(st.targets[0].id)
    return out


def test_all_emitted_signals_are_declared():
    declared = _declared()
    missing = []
    for path in glob.glob(os.path.join(HERE, "ui", "graphics_view*.py")):
        tree = ast.parse(open(path, encoding="utf-8").read())
        for n in ast.walk(tree):
            if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "emit"
                    and isinstance(n.func.value, ast.Attribute) and isinstance(n.func.value.value, ast.Name)
                    and n.func.value.value.id == "self"):
                if n.func.value.attr not in declared:
                    missing.append((os.path.basename(path), n.lineno, n.func.value.attr))
    assert not missing, missing


def test_scale_calibrated_declared():
    assert "scale_calibrated" in _declared()
