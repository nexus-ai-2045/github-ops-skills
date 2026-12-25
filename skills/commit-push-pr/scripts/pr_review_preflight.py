#!/usr/bin/env python3
"""PR を作る前に、過去のレビュー指摘の型のうち機械で判定できるものを差分に当てる。

型の定義と出典は references/pr-review-recurrence-rules.md。各検査は、
実際に Codex が指摘したコードで落ちることを tests/test_pr_review_preflight.py が示す。

Usage:
    python scripts/pr_review_preflight.py --repo <path> --base origin/main
    python scripts/pr_review_preflight.py <file.py> ...

Exit codes:
    0  該当なし
    1  該当あり
    2  読めない・構文を解けない・git が失敗した (未確定を合格にしない、R1)
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import re
import subprocess
import sys
import tokenize
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath

PATH_CARRYING_EXCEPTIONS = frozenset(
    {
        "OSError",
        "IOError",
        "EnvironmentError",
        "FileNotFoundError",
        "FileExistsError",
        "PermissionError",
        "NotADirectoryError",
        "IsADirectoryError",
        "CalledProcessError",
        "Exception",
        "BaseException",
    }
)
SUBPROCESS_CALLS = frozenset({"run", "call", "check_call", "check_output", "Popen"})
ALWAYS_PRESENT_TOOLS = frozenset({"git", "python", "python3", "sh", "bash"})
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    check: str
    message: str


class ToolError(Exception):
    pass


def is_test_file(path: str) -> bool:
    pure = PurePosixPath(path)
    return (
        "tests" in pure.parts
        or pure.name.startswith("test_")
        or pure.name.endswith("_test.py")
        or pure.name == "conftest.py"
    )


def dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = dotted(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    if isinstance(node, ast.Call):
        return dotted(node.func) + "()"
    return ""


def caught_names(handler: ast.ExceptHandler) -> set[str]:
    if handler.type is None:
        return {"BaseException"}
    nodes = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return {dotted(node).rsplit(".", 1)[-1] for node in nodes}


def exception_text_uses(handler: ast.ExceptHandler) -> list[int]:
    name = handler.name
    if name is None or not caught_names(handler) & PATH_CARRYING_EXCEPTIONS:
        return []
    parents = {
        child: parent
        for statement in handler.body
        for parent in ast.walk(statement)
        for child in ast.iter_child_nodes(parent)
    }
    lines = []
    for statement in handler.body:
        for node in ast.walk(statement):
            formats_exception = (
                isinstance(node, ast.Call)
                and dotted(node.func) in {"str", "repr", "format"}
                and node.args
                and isinstance(node.args[0], ast.Name)
                and node.args[0].id == name
            ) or (
                isinstance(node, ast.FormattedValue)
                and isinstance(node.value, ast.Name)
                and node.value.id == name
            )
            if formats_exception and not only_classifies(node, parents):
                lines.append(node.lineno)
    return lines


TEXT_PREDICATES = frozenset({"startswith", "endswith"})


def only_classifies(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    text = parents.get(node) if isinstance(node, ast.FormattedValue) else node
    parent = parents.get(text)
    if isinstance(parent, ast.Compare):
        return True
    return (
        isinstance(parent, ast.Attribute)
        and parent.attr in TEXT_PREDICATES
        and isinstance(parents.get(parent), ast.Call)
    )


def check_exception_text(path: str, tree: ast.AST) -> list[Finding]:
    if is_test_file(path):
        return []
    return [
        Finding(
            path,
            line,
            "R8",
            "exception-text-in-output",
            "OSError 系の例外の文字列には絶対パスが入る。種類名や決まった理由コードを返す",
        )
        for node in ast.walk(tree)
        if isinstance(node, ast.ExceptHandler)
        for line in exception_text_uses(node)
    ]


def is_real_home(node: ast.AST) -> bool:
    if not isinstance(node, (ast.Call, ast.Subscript)):
        return False
    if isinstance(node, ast.Subscript):
        key = node.slice
        return (
            dotted(node.value) == "os.environ"
            and isinstance(key, ast.Constant)
            and key.value in {"HOME", "USERPROFILE"}
        )
    name = dotted(node.func)
    if name in {"Path.home", "pathlib.Path.home"}:
        return True
    if name in {"os.path.expanduser"}:
        return True
    if name in {"os.environ.get", "os.getenv"} and node.args:
        first = node.args[0]
        return isinstance(first, ast.Constant) and first.value in {
            "HOME",
            "USERPROFILE",
        }
    return False


HOME_VARIABLES = frozenset({"HOME", "USERPROFILE"})
HOME_RESOLVERS = frozenset({"Path.home", "pathlib.Path.home", "os.path.expanduser"})


def synthesizes_home(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
        return False
    first = node.args[0] if node.args else None
    if node.func.attr == "setenv":
        return isinstance(first, ast.Constant) and first.value in HOME_VARIABLES
    if node.func.attr == "setattr":
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            return first.value in HOME_RESOLVERS
        second = node.args[1] if len(node.args) > 1 else None
        target = (
            f"{dotted(first)}.{second.value}"
            if first is not None
            and isinstance(second, ast.Constant)
            and isinstance(second.value, str)
            else ""
        )
        return target in HOME_RESOLVERS or target.endswith(".Path.home")
    return False


def fixture_options(function: ast.AST) -> dict[str, bool] | None:
    for decorator in getattr(function, "decorator_list", []):
        call = decorator if isinstance(decorator, ast.Call) else None
        if dotted(call.func if call else decorator) in {"pytest.fixture", "fixture"}:
            return {
                k.arg: isinstance(k.value, ast.Constant) and k.value.value is True
                for k in (call.keywords if call else [])
                if k.arg
            }
    return None


def isolating_fixtures(scope: ast.AST) -> tuple[set[str], bool]:
    names, autouse = set(), False
    for function in getattr(scope, "body", []):
        options = fixture_options(function)
        if options is None or not any(synthesizes_home(n) for n in ast.walk(function)):
            continue
        names.add(function.name)
        autouse = autouse or options.get("autouse", False)
    return names, autouse


def home_synthesized_from(tree: ast.AST) -> dict[int, int]:
    visible: dict[int, tuple[set[str], bool]] = {}

    def visit(scope: ast.AST, inherited: tuple[set[str], bool]) -> None:
        names, autouse = isolating_fixtures(scope)
        here = (inherited[0] | names, inherited[1] or autouse)
        for child in getattr(scope, "body", []):
            if isinstance(child, ast.ClassDef):
                visit(child, here)
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                visible[id(child)] = here

    visit(tree, (set(), False))
    starts = {}
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        lines = [n.lineno for n in ast.walk(function) if synthesizes_home(n)]
        names, autouse = visible.get(id(function), (set(), False))
        parameters = {a.arg for a in function.args.args + function.args.kwonlyargs}
        if autouse or parameters & names:
            lines.append(0)
        if not lines:
            continue
        for node in ast.walk(function):
            if hasattr(node, "lineno"):
                starts[id(node)] = min(lines)
    return starts


def check_real_home(path: str, tree: ast.AST) -> list[Finding]:
    if not is_test_file(path):
        return []
    synthesized = home_synthesized_from(tree)
    return [
        Finding(
            path,
            node.lineno,
            "R6",
            "test-reads-real-home",
            "テストが実行者のホームに依存している。tmp_path と monkeypatch で合成したホームを使う",
        )
        for node in ast.walk(tree)
        if is_real_home(node) and node.lineno <= synthesized.get(id(node), node.lineno)
    ]


def external_tool(call: ast.Call) -> str | None:
    if not (
        isinstance(call.func, ast.Attribute)
        and call.func.attr in SUBPROCESS_CALLS
        and dotted(call.func.value) == "subprocess"
        and call.args
        and isinstance(call.args[0], (ast.List, ast.Tuple))
        and call.args[0].elts
    ):
        return None
    head = call.args[0].elts[0]
    if not isinstance(head, ast.Constant) or not isinstance(head.value, str):
        return None
    return None if head.value in ALWAYS_PRESENT_TOOLS else head.value


def guarded_tools(
    nodes: list[ast.AST], named: dict[str, set[str]] | None = None
) -> set[str]:
    tools = set()
    for root in nodes:
        for node in ast.walk(root):
            if (
                isinstance(node, ast.Call)
                and dotted(node.func) in {"shutil.which", "which"}
                and node.args
                and isinstance(node.args[0], ast.Constant)
            ):
                tools.add(node.args[0].value)
            elif isinstance(node, ast.Name) and named:
                tools |= named.get(node.id, set())
    return tools


def named_guards(tree: ast.Module) -> dict[str, set[str]]:
    named = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        tools = guarded_tools([value])
        for target in targets:
            if isinstance(target, ast.Name) and tools:
                named[target.id] = tools
    return named


def check_unguarded_tool(path: str, tree: ast.Module) -> list[Finding]:
    if not is_test_file(path):
        return []
    named = named_guards(tree)
    module_guards = guarded_tools(
        [
            node
            for node in tree.body
            if isinstance(node, (ast.Assign, ast.AnnAssign))
            and any(
                isinstance(target, ast.Name) and target.id == "pytestmark"
                for target in getattr(node, "targets", [getattr(node, "target", None)])
            )
        ],
        named,
    )
    findings = []
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not function.name.startswith("test"):
            continue
        guards = module_guards | guarded_tools(
            [*function.decorator_list, *function.body], named
        )
        for node in ast.walk(function):
            tool = external_tool(node) if isinstance(node, ast.Call) else None
            if tool and tool not in guards:
                findings.append(
                    Finding(
                        path,
                        node.lineno,
                        "R6",
                        "test-runs-unguarded-tool",
                        f"`{tool}` が無い環境で落ちる。shutil.which('{tool}') で skip する",
                    )
                )
    return findings


SCOPES = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)


def scope_nodes(scope: ast.AST) -> list[ast.AST]:
    nodes, pending = [], list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        nodes.append(node)
        if not isinstance(node, SCOPES):
            pending.extend(ast.iter_child_nodes(node))
    return nodes


def reconfigured_streams(tree: ast.AST) -> set[str]:
    streams = set()
    for scope in ast.walk(tree):
        if not isinstance(scope, SCOPES):
            continue
        nodes = scope_nodes(scope)
        for node in nodes:
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "reconfigure"
                and sets_utf8(node)
            ):
                streams |= std_streams_bound_to(node.func.value, nodes)
    return streams


def std_streams_bound_to(receiver: ast.AST, nodes: list[ast.AST]) -> set[str]:
    name = dotted(receiver)
    if name in STD_STREAMS:
        return {name}
    if not isinstance(receiver, ast.Name):
        return set(STD_STREAMS)
    values = [value for node in nodes for value in bound_values(node, name)]
    if values and all(opens_a_file(value) for value in values):
        return set()
    resolved = {dotted(value) for value in values}
    return resolved if values and resolved <= STD_STREAMS else set(STD_STREAMS)


def bound_values(node: ast.AST, name: str) -> list[ast.AST]:
    if isinstance(node, ast.For) and dotted(node.target) == name:
        if isinstance(node.iter, (ast.Tuple, ast.List)):
            return list(node.iter.elts)
        return [node.iter]
    if isinstance(node, ast.Assign) and any(dotted(t) == name for t in node.targets):
        return [node.value]
    if isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr)):
        if dotted(node.target) == name and node.value is not None:
            return [node.value]
    if isinstance(node, (ast.With, ast.AsyncWith)):
        return [
            item.context_expr
            for item in node.items
            if item.optional_vars is not None and dotted(item.optional_vars) == name
        ]
    return []


def opens_a_file(value: ast.AST) -> bool:
    return isinstance(value, ast.Call) and (
        dotted(value.func) in {"open", "io.open"}
        or (isinstance(value.func, ast.Attribute) and value.func.attr == "open")
    )


def sets_utf8(call: ast.Call) -> bool:
    return any(
        keyword.arg == "encoding"
        and isinstance(keyword.value, ast.Constant)
        and isinstance(keyword.value.value, str)
        and keyword.value.value.lower().replace("-", "").replace("_", "") == "utf8"
        for keyword in call.keywords
    )


def check_stdout_encoding(path: str, tree: ast.AST) -> list[Finding]:
    if is_test_file(path):
        return []
    has_main = any(
        isinstance(node, ast.FunctionDef) and node.name == "main"
        for node in ast.walk(tree)
    )
    if not has_main:
        return []
    safe = reconfigured_streams(tree)
    return [
        Finding(
            path,
            line,
            "R6",
            "non-ascii-output-without-utf8-stream",
            f"ensure_ascii=False の出力は UTF-8 以外の {stream} で落ちる。main の先頭で {stream}.reconfigure する",
        )
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        for line, stream in non_ascii_lines_to_std_stream(node)
        if stream not in safe
    ]


STD_STREAMS = frozenset({"sys.stdout", "sys.stderr"})


def keeps_non_ascii(call: ast.Call) -> int | None:
    for keyword in call.keywords:
        if (
            keyword.arg == "ensure_ascii"
            and isinstance(keyword.value, ast.Constant)
            and keyword.value.value is False
        ):
            return keyword.lineno
    return None


def output_stream(call: ast.Call) -> str | None:
    name = dotted(call.func)
    if name == "json.dump":
        target = call.args[1] if len(call.args) > 1 else None
        target = target or next((k.value for k in call.keywords if k.arg == "fp"), None)
        stream = dotted(target) if target is not None else None
    elif name == "print":
        file = next((k.value for k in call.keywords if k.arg == "file"), None)
        stream = "sys.stdout" if file is None else dotted(file)
    else:
        stream = name.removesuffix(".write") if name.endswith(".write") else None
    return stream if stream in STD_STREAMS else None


def non_ascii_lines_to_std_stream(call: ast.Call) -> list[tuple[int, str]]:
    stream = output_stream(call)
    if stream is None:
        return []
    if dotted(call.func) == "json.dump":
        line = keeps_non_ascii(call)
        return [(line, stream)] if line else []
    return [
        (line, stream)
        for argument in call.args
        for inner in ast.walk(argument)
        if isinstance(inner, ast.Call)
        and dotted(inner.func) == "json.dumps"
        and (line := keeps_non_ascii(inner))
    ]


CHECKS = (
    check_exception_text,
    check_real_home,
    check_unguarded_tool,
    check_stdout_encoding,
)


def scan_source(path: str, source: str) -> list[Finding]:
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as exc:
        raise ToolError(f"{path}: 構文を解けない ({exc.lineno} 行目)") from None
    acknowledged = acknowledged_lines(source)
    findings = [
        finding
        for check in CHECKS
        for finding in check(path, tree)
        if finding.line not in acknowledged
    ]
    return sorted(set(findings), key=lambda f: (f.path, f.line, f.check))


ACKNOWLEDGEMENT = re.compile(r"#\s*pr-review-preflight:\s*ok\s+\S")


def acknowledged_lines(source: str) -> set[int]:
    return {
        token.start[0]
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT and ACKNOWLEDGEMENT.match(token.string)
    }


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if result.returncode != 0:
        raise ToolError(f"git {args[0]} が終了コード {result.returncode} で失敗した")
    return result.stdout


def added_line_numbers(diff: str) -> set[int]:
    added: set[int] = set()
    line = None
    for row in diff.splitlines():
        match = HUNK.match(row)
        if match:
            line = int(match.group(1))
            continue
        if line is None:
            continue
        if row.startswith("+"):
            added.add(line)
            line += 1
        elif not row.startswith("-") and not row.startswith("\\"):
            line += 1
    return added


def changed_python_files(repo: Path, merge_base: str) -> list[tuple[str, ...]]:
    fields = git(
        repo, "diff", "--name-status", "-z", "-M", "--diff-filter=d", merge_base
    ).split("\0")
    changes = []
    index = 0
    while index < len(fields) and fields[index]:
        status = fields[index]
        width = 2 if status[0] in "RC" else 1
        paths = tuple(fields[index + 1 : index + 1 + width])
        index += 1 + width
        if paths[-1].endswith(".py"):
            changes.append(paths)
    return sorted(changes, key=lambda paths: paths[-1])


def scan_diff(repo: Path, base: str) -> list[Finding]:
    merge_base = git(repo, "merge-base", base, "HEAD").strip()
    findings = []
    for paths in changed_python_files(repo, merge_base):
        diff = git(
            repo,
            "diff",
            "--unified=0",
            "--no-color",
            "-M",
            merge_base,
            "--",
            *(f":(literal){path}" for path in paths),
        )
        path = paths[-1]
        lines = added_line_numbers(diff)
        try:
            source = read_python_source(repo / path)
        except (OSError, UnicodeError, SyntaxError):
            raise ToolError(f"{path}: Python のソースとして読めない") from None
        findings.extend(f for f in scan_source(path, source) if f.line in lines)
    return findings


def read_python_source(path: Path) -> str:
    with tokenize.open(path) as file:
        return file.read()


def scan_files(paths: list[str]) -> list[Finding]:
    findings = []
    for path in paths:
        try:
            source = read_python_source(Path(path))
        except (OSError, UnicodeError, SyntaxError):
            raise ToolError(f"{path}: Python のソースとして読めない") from None
        findings.extend(scan_source(path, source))
    return findings


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="*")
    parser.add_argument("--repo", type=Path)
    parser.add_argument("--base")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if bool(args.files) == bool(args.repo):
        parser.error("ファイルか --repo のどちらか一方を指定する")
    if args.repo and not args.base:
        parser.error("--repo には --base が要る")
    try:
        findings = (
            scan_diff(args.repo, args.base) if args.repo else scan_files(args.files)
        )
    except ToolError as error:
        print(f"tool_error: {error}", file=sys.stderr)
        return 2
    if args.json:
        status = "blocked" if findings else "pass"
        print(
            json.dumps(
                {"status": status, "findings": [asdict(f) for f in findings]},
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        for f in findings:
            print(f"{f.path}:{f.line}: {f.rule} {f.check}: {f.message}")
        if findings:
            print(
                "誤検知なら、その行に `# pr-review-preflight: ok <理由>` を書く",
                file=sys.stderr,
            )
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
