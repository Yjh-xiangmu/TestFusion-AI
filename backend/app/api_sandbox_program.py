"""Evaluate the workbench's bounded Python syntax. This module runs in a child process."""

import ast
import base64
import datetime
import hashlib
import json
import math
import operator
import random
import re
import string
import sys
import time
import uuid


MAX_LENGTH = 4096
IDENTIFIER = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,31}')
SCALARS = (str, int, float, bool, type(None))
MODULES = {
    'random': {'randint': random.randint, 'choice': random.choice, 'randrange': random.randrange,
               'random': random.random, 'uniform': random.uniform},
    'time': {'time': time.time},
    'datetime': {'now': lambda: datetime.datetime.now(datetime.timezone.utc).isoformat(),
                 'strftime': lambda fmt: datetime.datetime.now(datetime.timezone.utc).strftime(fmt)},
    'hashlib': {'md5': lambda value: hashlib.md5(as_bytes(value), usedforsecurity=False),
                'sha256': lambda value: hashlib.sha256(as_bytes(value))},
    'uuid': {'uuid4': lambda: str(uuid.uuid4())},
    'json': {'dumps': lambda value: json.dumps(value, ensure_ascii=False, allow_nan=False), 'loads': json.loads},
    're': {'fullmatch': lambda pattern, text: bool(re.fullmatch(pattern, text)),
           'sub': lambda pattern, replacement, text: re.sub(pattern, replacement, text)},
    'math': {'floor': math.floor, 'ceil': math.ceil, 'sqrt': math.sqrt},
    'base64': {'b64encode': lambda value: base64.b64encode(as_bytes(value))},
    'string': {'ascii_letters': string.ascii_letters, 'digits': string.digits},
}
HASH_TYPE = type(hashlib.sha256())
OPERATORS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.FloorDiv: operator.floordiv, ast.Div: operator.truediv, ast.Mod: operator.mod,
}
COMPARISONS = {
    ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt, ast.LtE: operator.le,
    ast.Gt: operator.gt, ast.GtE: operator.ge, ast.In: lambda left, right: left in right,
}
STATEMENTS = (ast.Assign, ast.AugAssign, ast.Expr, ast.If, ast.For, ast.Import, ast.Pass)
EXPRESSIONS = (
    ast.Constant, ast.Name, ast.List, ast.Tuple, ast.Dict, ast.Subscript, ast.Attribute, ast.Call,
    ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp, ast.JoinedStr, ast.FormattedValue,
)


def parse_script(script):
    if len(script.encode('utf-8')) > MAX_LENGTH * 3:
        raise ValueError
    program = ast.parse(script, mode='exec')
    nodes = list(ast.walk(program))
    if len(nodes) > 360:
        raise ValueError
    for node in nodes:
        if isinstance(node, ast.stmt) and not isinstance(node, STATEMENTS):
            raise ValueError
        if isinstance(node, ast.expr) and not isinstance(node, EXPRESSIONS):
            raise ValueError
        if isinstance(node, ast.Name) and (node.id.startswith('__') or not IDENTIFIER.fullmatch(node.id)):
            raise ValueError
        if isinstance(node, ast.Attribute) and node.attr.startswith('_'):
            raise ValueError
        if isinstance(node, ast.Import) and any(
            name.name not in MODULES or name.asname is not None for name in node.names
        ):
            raise ValueError
    return program


def as_bytes(value):
    return value.encode('utf-8') if isinstance(value, str) else value


def bounded_range(*args):
    result = range(*args)
    if len(result) > 1000:
        raise ValueError
    return list(result)


BUILTINS = {'str': str, 'int': int, 'float': float, 'bool': bool, 'len': len, 'abs': abs,
            'min': min, 'max': max, 'round': round, 'range': bounded_range}


def checked(value):
    if isinstance(value, (str, bytes)) and len(value) > MAX_LENGTH:
        raise ValueError
    if isinstance(value, (list, tuple, dict)) and len(value) > 1000:
        raise ValueError
    if isinstance(value, int) and value.bit_length() > 128:
        raise ValueError
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError
    return value


class Interpreter:
    def __init__(self, values):
        self.values = dict(values)
        self.locals = {}
        self.writes = {}
        self.last = None
        self.operations = 0

    def tick(self):
        self.operations += 1
        if self.operations > 14_000:
            raise ValueError

    def assign(self, target, value):
        checked(value)
        if isinstance(target, ast.Name) and target.id not in {'vars', *MODULES, *BUILTINS}:
            self.locals[target.id] = value
        elif isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name) and target.value.id == 'vars':
            name = self.expression(target.slice)
            if not isinstance(name, str) or not IDENTIFIER.fullmatch(name) or not isinstance(value, SCALARS):
                raise ValueError
            self.values[name] = self.writes[name] = value
            if len(self.writes) > 24:
                raise ValueError
        else:
            raise ValueError

    def execute(self, statements):
        for node in statements:
            self.tick()
            if isinstance(node, ast.Assign):
                value = self.expression(node.value)
                for target in node.targets:
                    self.assign(target, value)
            elif isinstance(node, ast.AugAssign):
                value = self.binary(node.op, self.expression(node.target), self.expression(node.value))
                self.assign(node.target, value)
            elif isinstance(node, ast.Expr):
                self.last = self.expression(node.value)
            elif isinstance(node, ast.If):
                self.execute(node.body if self.expression(node.test) else node.orelse)
            elif isinstance(node, ast.For):
                items = self.expression(node.iter)
                if not isinstance(items, (list, tuple, str)) or len(items) > 1000:
                    raise ValueError
                for item in items:
                    self.tick()
                    self.assign(node.target, item)
                    self.execute(node.body)
                self.execute(node.orelse)

    def binary(self, node, left, right):
        action = OPERATORS.get(type(node))
        if action is None:
            raise ValueError
        if isinstance(node, ast.Mod) and not isinstance(left, (int, float)):
            raise ValueError
        if isinstance(node, ast.Mult):
            for seq, count in ((left, right), (right, left)):
                if isinstance(seq, (str, bytes, list, tuple)) and isinstance(count, int):
                    if abs(count) > MAX_LENGTH or len(seq) * count > MAX_LENGTH:
                        raise ValueError
        return checked(action(left, right))

    def attribute(self, node):
        if isinstance(node.value, ast.Name) and node.value.id in MODULES:
            return MODULES[node.value.id][node.attr]
        value = self.expression(node.value)
        if isinstance(value, str) and node.attr in {'encode', 'lower', 'upper', 'strip', 'join', 'replace', 'zfill'}:
            return getattr(value, node.attr)
        if isinstance(value, bytes) and node.attr in {'decode', 'hex'}:
            return getattr(value, node.attr)
        if isinstance(value, dict) and node.attr == 'get':
            return value.get
        if isinstance(value, HASH_TYPE) and node.attr == 'hexdigest':
            return value.hexdigest
        raise ValueError

    def expression(self, node):
        self.tick()
        if isinstance(node, ast.Constant) and isinstance(node.value, SCALARS):
            return checked(node.value)
        if isinstance(node, ast.Name):
            return self.values if node.id == 'vars' else self.locals[node.id]
        if isinstance(node, (ast.List, ast.Tuple)):
            return [self.expression(item) for item in node.elts]
        if isinstance(node, ast.Dict):
            return {self.expression(key): self.expression(value) for key, value in zip(node.keys, node.values)}
        if isinstance(node, ast.Subscript):
            obj = self.expression(node.value)
            if not isinstance(obj, (list, tuple, str, dict)):
                raise ValueError
            return obj[self.expression(node.slice)]
        if isinstance(node, ast.Attribute):
            value = self.attribute(node)
            if callable(value):
                raise ValueError
            return value
        if isinstance(node, ast.Call):
            if node.keywords:
                raise ValueError
            args = [self.expression(item) for item in node.args]
            if isinstance(node.func, ast.Attribute):
                action = self.attribute(node.func)
                if node.func.attr == 'zfill' and (not args or not isinstance(args[0], int) or args[0] > MAX_LENGTH):
                    raise ValueError
            elif isinstance(node.func, ast.Name):
                action = BUILTINS[node.func.id]
            else:
                raise ValueError
            return checked(action(*args))
        if isinstance(node, ast.BinOp):
            return self.binary(node.op, self.expression(node.left), self.expression(node.right))
        if isinstance(node, ast.UnaryOp):
            value = self.expression(node.operand)
            if isinstance(node.op, ast.Not):
                return not value
            if isinstance(node.op, (ast.USub, ast.UAdd)) and isinstance(value, (int, float)):
                return checked(-value if isinstance(node.op, ast.USub) else +value)
        if isinstance(node, ast.BoolOp):
            value = None
            for item in node.values:
                value = self.expression(item)
                if bool(value) == isinstance(node.op, ast.Or):
                    break
            return value
        if isinstance(node, ast.Compare):
            left = self.expression(node.left)
            for op, right_node in zip(node.ops, node.comparators):
                right = self.expression(right_node)
                if not COMPARISONS[type(op)](left, right):
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):
            return self.expression(node.body if self.expression(node.test) else node.orelse)
        if isinstance(node, ast.JoinedStr):
            return checked(''.join(str(self.expression(item)) for item in node.values))
        if isinstance(node, ast.FormattedValue) and node.conversion == -1 and node.format_spec is None:
            value = self.expression(node.value)
            if isinstance(value, SCALARS):
                return value
        raise ValueError


def main():
    payload = json.loads(sys.stdin.buffer.read(256 * 1024))
    mode = payload['mode']
    if mode == 'regex':
        match = re.search(payload['pattern'], payload['body'])
        return {'result': match.group(payload['group']) if match else None}
    program = parse_script(payload['script'])
    if mode == 'validate':
        return {}
    interpreter = Interpreter(payload.get('values', {}))
    interpreter.execute(program.body)
    value = interpreter.locals.get('result', interpreter.last)
    if not isinstance(value, SCALARS):
        raise ValueError
    return {'result': value, 'writes': interpreter.writes}


if __name__ == '__main__':
    try:
        encoded = json.dumps(main(), ensure_ascii=False, allow_nan=False).encode('utf-8')
        if len(encoded) > 32_768:
            raise ValueError
        sys.stdout.buffer.write(encoded)
    except (ValueError, TypeError, KeyError, IndexError, SyntaxError, OverflowError, RecursionError,
            ZeroDivisionError, AttributeError, re.error):
        sys.stdout.buffer.write(b'{"invalid":true}')
