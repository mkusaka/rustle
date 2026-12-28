"""Lower Rustle's scalar CFG to a small, generated Rattle translation unit."""
import json
import re

OPS = {"xor": "^", "and": "&", "or": "|", "lt": "<", "le": "<=",
       "gt": ">", "ge": ">=", "eq": "==", "ne": "!="}
TERMS = {"jump", "return", "call", "branch"}


def index(i, limit):
    if type(i) is not int or not 0 <= i < limit:
        raise ValueError("invalid index")
    return i


def name_of(name):
    if not re.fullmatch("[a-zA-Z_][a-zA-Z_0-9]*", name):
        raise ValueError("invalid function name")
    return "rs_" + name


def lower(name, body):
    fn = json.loads(body)
    types, blocks = fn["locals"], fn["blocks"]
    argc = index(fn["args"], len(types))
    if not blocks or any(t not in ("bool", "u8") for t in types):
        raise ValueError("unsupported function")
    args = ", ".join(f"a{i}: {types[i]}" for i in range(1, argc + 1))
    lines = [f"fn {name_of(name)}({args}) -> {types[0]} {{"]
    for i, ty in enumerate(types):
        value = f"a{i}" if 1 <= i <= argc else "false" if ty == "bool" else "0"
        lines.append(f"let mut v{i}: {ty} = {value};")
    lines.append("let mut pc: u32 = 0; loop { match pc {")

    def local(i):
        return f"v{index(i, len(types))}"

    def jump(i):
        return f"pc = {index(i, len(blocks))};"

    for i, block in enumerate(blocks):
        if not block:
            raise ValueError("empty block")
        lines.append(f"{i} => {{")
        for j, inst in enumerate(block):
            op, *args = inst
            if (op in TERMS) != (j == len(block) - 1):
                raise ValueError("invalid terminator")
            if op == "return":
                src, = args
                line = f"return {local(src)};"
            elif op == "jump":
                dest, = args
                line = jump(dest)
            elif op == "branch":
                cond, yes, no = args
                line = f"if {local(cond)} {{ {jump(yes)} }} else {{ {jump(no)} }}"
            elif op == "call":
                dst, callee, argv, target = args
                actual = ", ".join(map(local, argv))
                line = f"{local(dst)} = {name_of(callee)}({actual}); {jump(target)}"
            else:
                dst, *src = args
                lhs = local(dst)
                if op == "const":
                    value, = src
                    if types[dst] == "bool":
                        expr = ("false", "true")[index(value, 2)]
                    else:
                        expr = str(index(value, 256))
                elif op in ("copy", "not"):
                    value, = src
                    expr = ("!" if op == "not" else "") + local(value)
                elif op in OPS:
                    a, b = src
                    expr = f"{local(a)} {OPS[op]} {local(b)}"
                elif op in ("add", "sub"):
                    a, b = src
                    # Keep all intermediates in range without casts requiring core.
                    x, y = local(a), local(b)
                    if op == "add":
                        expr = (f"if {x} > (255 - {y}) {{ ({x} - (255 - {y})) - 1 }} "
                                f"else {{ {x} + {y} }}")
                    else:
                        expr = (f"if {x} < {y} {{ (255 - ({y} - {x})) + 1 }} "
                                f"else {{ {x} - {y} }}")
                else:
                    raise ValueError(f"unsupported operation {op}")
                line = f"{lhs} = {expr};"
            lines.append(line)
        lines.append("},")
    lines.append("_ => { pc = 0; } } } }")
    return "\n".join(lines)


def source(objects, entry):
    return "\n".join(objects[k] for k in sorted(objects)) + f"\nfn main() -> u8 {{ {name_of(entry)}() }}\n"


def validate_calls(data):
    """Check cross-crate signatures before contacting a compiler worker."""
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("unsupported Rustle IR version")
    functions = data["functions"]
    entry = functions[data["entry"]]
    if entry["args"] != 0 or entry["locals"][0] != "u8":
        raise ValueError("expected fn entry() -> u8")
    for name, body in functions.items():
        types = body["locals"]
        for block in body["blocks"]:
            term = block[-1]
            if term[0] != "call":
                continue
            _, dst, target, args, _ = term
            if target not in functions:
                raise ValueError(f"{name}: unresolved call to {target}")
            callee = functions[target]
            actual = [types[index(i, len(types))] for i in [dst, *args]]
            if actual != callee["locals"][:1 + callee["args"]]:
                raise ValueError(f"{name}: incompatible call to {target}")
