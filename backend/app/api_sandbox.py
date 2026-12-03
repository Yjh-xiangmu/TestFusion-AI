import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from .api_sandbox_program import IDENTIFIER, parse_script


WORKER = Path(__file__).with_name('api_sandbox_program.py')


class SandboxError(ValueError):
    pass


def script_variables(script: str) -> set[str]:
    import ast

    try:
        root = parse_script(script)
        return {
            node.slice.value for node in ast.walk(root)
            if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store)
            and isinstance(node.value, ast.Name) and node.value.id == 'vars'
            and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str)
            and IDENTIFIER.fullmatch(node.slice.value)
        }
    except (ValueError, SyntaxError, RecursionError):
        raise SandboxError('脚本包含不支持的语法或赋值。') from None


def sandbox_call(mode: str, *, timeout: float = 3.0, **payload: Any) -> dict:
    if timeout <= 0:
        raise SandboxError('沙箱已到执行时限。')
    encoded = json.dumps({'mode': mode, **payload}, ensure_ascii=False, allow_nan=False).encode('utf-8')
    if len(encoded) > 256 * 1024:
        raise SandboxError('沙箱输入超出大小限制。')
    env = {name: os.environ[name] for name in ('SystemRoot', 'WINDIR') if name in os.environ}
    try:
        response = subprocess.run(
            [sys.executable, '-I', '-S', str(WORKER)],
            input=encoded, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=min(timeout, 3.0), check=True, env=env,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        result = json.loads(response.stdout)
    except subprocess.TimeoutExpired:
        raise SandboxError('沙箱执行超过时限。') from None
    except (OSError, subprocess.CalledProcessError, ValueError):
        raise SandboxError('沙箱无法执行，请检查脚本语法与允许的操作。') from None
    if not isinstance(result, dict) or result.get('invalid'):
        raise SandboxError('脚本包含不支持的语法、操作或变量值。')
    return result
