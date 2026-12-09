"""从磁盘加载仓库命令，并分别捕获正常输出和诊断；替身只放在外部 I/O 边界。"""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def load_cli(name):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / "scripts" / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    with patch.object(sys, "path", [str(ROOT / "scripts"), *sys.path]):
        spec.loader.exec_module(mod)
    return mod


def invoke(mod, *args):
    out, err = io.StringIO(), io.StringIO()
    with patch.object(sys, "argv", [mod.__file__, *map(str, args)]), redirect_stdout(out), redirect_stderr(err):
        try:
            code = mod.main()
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()
