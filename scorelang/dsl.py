"""计分语言的词法、语法与精确求值。

支持的语句（每行一条，``#`` 之后为注释）：

* 类型记录声明::

    record Match(id: str, home: team, away: team, home_score: int, away_score: int)

  花括号形式 ``record Match { id: str, ... }`` 同样接受。
* 汇总/折叠声明（行首关键字可选）::

    score pts = sum(win ? 3 : draw ? 1 : 0)
    fold momentum = (prior + result) / 2 associative

  尾部可挂声明的代数定律：``associative`` / ``commutative`` / ``mergeable``。
* 同分比较链（只在前面的键相等时才继续比较）::

    rank by pts then opponent_pts then fair_play

  每个键可带 ``asc`` / ``desc``，默认数值降序。
* 发布范围与场次门槛::

    publish only complete matches
    require matches >= 2

表达式支持：数字（整数/小数，按 Fraction 精确解析）、标识符、
``+ - * /``（除法为精确分数）、比较与 ``and/or/not``、三元 ``? :``、
以及 ``sum(...)`` / ``count()`` / ``max(...)`` / ``min(...)`` 调用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Mapping

from .values import as_fraction


class ParseError(ValueError):
    """源码语法错误，带行号与源码片段坐标。"""

    def __init__(self, message: str, line_no: int | None = None, line: str | None = None,
                 column: int | None = None):
        super().__init__(message)
        self.message = message
        self.line_no = line_no
        self.line = line
        self.column = column

    def __str__(self) -> str:
        where = []
        if self.line_no is not None:
            where.append(f"第 {self.line_no} 行")
        if self.column is not None:
            where.append(f"第 {self.column} 列")
        head = "（" + "，".join(where) + "）" if where else ""
        text = f"DSL 解析失败{head}: {self.message}"
        if self.line is not None:
            text += f"\n  | {self.line}"
            if self.column is not None:
                text += "\n  | " + " " * (self.column - 1) + "^"
        return text


# 向后兼容的别名
DSLParseError = ParseError


# --------------------------------------------------------------------------- #
# AST
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Node:
    def to_dict(self) -> dict[str, Any]:
        raise NotImplementedError


@dataclass(frozen=True)
class Num(Node):
    value: Fraction

    def to_dict(self) -> dict[str, Any]:
        return {"kind": "num", "value": str(self.value)}


@dataclass(frozen=True)
class Var(Node):
    name: str

    def to_dict(self) -> dict[str, Any]:
        return {"kind": "var", "name": self.name}


@dataclass(frozen=True)
class Unary(Node):
    op: str
    operand: Node

    def to_dict(self) -> dict[str, Any]:
        return {"kind": "unary", "op": self.op, "operand": self.operand.to_dict()}


@dataclass(frozen=True)
class Bin(Node):
    op: str
    left: Node
    right: Node

    def to_dict(self) -> dict[str, Any]:
        return {"kind": "bin", "op": self.op, "left": self.left.to_dict(),
                "right": self.right.to_dict()}


@dataclass(frozen=True)
class Tern(Node):
    cond: Node
    then: Node
    otherwise: Node

    def to_dict(self) -> dict[str, Any]:
        return {"kind": "tern", "cond": self.cond.to_dict(), "then": self.then.to_dict(),
                "else": self.otherwise.to_dict()}


@dataclass(frozen=True)
class Call(Node):
    name: str
    args: tuple[Node, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {"kind": "call", "name": self.name,
                "args": [a.to_dict() for a in self.args]}


@dataclass(frozen=True)
class FieldDecl:
    name: str
    type_name: str

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "type": self.type_name}


@dataclass(frozen=True)
class RecordDecl:
    name: str
    fields: tuple[FieldDecl, ...]
    line_no: int

    def to_dict(self) -> dict[str, Any]:
        return {"statement": "record", "name": self.name,
                "fields": [f.to_dict() for f in self.fields], "line": self.line_no}


@dataclass(frozen=True)
class AggDecl:
    name: str
    expr: Node
    kind: str  # score | aggregate | fold
    claims: tuple[str, ...]
    line_no: int
    raw: str

    def to_dict(self) -> dict[str, Any]:
        return {"statement": "aggregate", "kind": self.kind, "name": self.name,
                "expression": expr_to_text(self.expr), "ast": self.expr.to_dict(),
                "claims": list(self.claims), "line": self.line_no}


@dataclass(frozen=True)
class RankKey:
    name: str
    direction: str  # desc | asc

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "direction": self.direction}


@dataclass(frozen=True)
class RankDecl:
    keys: tuple[RankKey, ...]
    line_no: int

    def to_dict(self) -> dict[str, Any]:
        return {"statement": "rank", "keys": [k.to_dict() for k in self.keys],
                "line": self.line_no}


@dataclass(frozen=True)
class PublishDecl:
    complete_only: bool
    min_matches: int | None
    line_no: int
    raw: str

    def to_dict(self) -> dict[str, Any]:
        return {"statement": "publish", "complete_only": self.complete_only,
                "min_matches": self.min_matches, "line": self.line_no, "raw": self.raw}


@dataclass
class Program:
    source: str
    statements: list[Any] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"source": self.source,
                "statements": [s.to_dict() for s in self.statements]}

    def records(self) -> list[RecordDecl]:
        return [s for s in self.statements if isinstance(s, RecordDecl)]

    def aggregates(self) -> list[AggDecl]:
        return [s for s in self.statements if isinstance(s, AggDecl)]

    def rank(self) -> RankDecl | None:
        for s in self.statements:
            if isinstance(s, RankDecl):
                return s
        return None

    def publish(self) -> PublishDecl | None:
        for s in self.statements:
            if isinstance(s, PublishDecl):
                return s
        return None


# --------------------------------------------------------------------------- #
# 表达式文本回填（用于报告/原语展示）
# --------------------------------------------------------------------------- #

def expr_to_text(node: Node) -> str:
    if isinstance(node, Num):
        return str(node.value)
    if isinstance(node, Var):
        return node.name
    if isinstance(node, Unary):
        return f"{node.op}{expr_to_text(node.operand)}"
    if isinstance(node, Bin):
        return f"({expr_to_text(node.left)} {node.op} {expr_to_text(node.right)})"
    if isinstance(node, Tern):
        return (f"({expr_to_text(node.cond)} ? {expr_to_text(node.then)} "
                f": {expr_to_text(node.otherwise)})")
    if isinstance(node, Call):
        args = ", ".join(expr_to_text(a) for a in node.args)
        return f"{node.name}({args})"
    return "<expr>"


# --------------------------------------------------------------------------- #
# 词法
# --------------------------------------------------------------------------- #

_TOKEN_RE = None


@dataclass(frozen=True)
class Token:
    kind: str
    text: str
    pos: int


def tokenize_expr(text: str, line_no: int | None = None, line: str | None = None) -> list[Token]:
    tokens: list[Token] = []
    i = 0
    n = len(text)
    two_char = {"==": "eq", "!=": "ne", "<=": "le", ">=": "ge", "&&": "and", "||": "or",
                "//": "divfloor"}
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if ch.isdigit() or (ch == "." and i + 1 < n and text[i + 1].isdigit()):
            j = i
            seen_dot = False
            while j < n and (text[j].isdigit() or text[j] == "."):
                if text[j] == ".":
                    if seen_dot:
                        raise ParseError("数字中出现多个小数点", line_no, line, i + 1)
                    seen_dot = True
                j += 1
            tokens.append(Token("number", text[i:j], i))
            i = j
            continue
        if ch.isalpha() or ch == "_":
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            tokens.append(Token("ident", text[i:j], i))
            i = j
            continue
        pair = text[i:i + 2]
        if pair in two_char:
            tokens.append(Token(two_char[pair], pair, i))
            i += 2
            continue
        if ch in "+-*/<>?:(),{}":
            kind = {"+": "plus", "-": "minus", "*": "star", "/": "slash", "<": "lt",
                    ">": "gt", "?": "question", ":": "colon", "(": "lparen",
                    ")": "rparen", ",": "comma", "{": "lbrace", "}": "rbrace"}[ch]
            tokens.append(Token(kind, ch, i))
            i += 1
            continue
        raise ParseError(f"无法识别的字符 {ch!r}", line_no, line, i + 1)
    tokens.append(Token("eof", "", n))
    return tokens


# --------------------------------------------------------------------------- #
# 表达式递归下降
# --------------------------------------------------------------------------- #

class ExprParser:
    def __init__(self, tokens: list[Token], line_no: int | None = None,
                 line: str | None = None):
        self.tokens = tokens
        self.idx = 0
        self.line_no = line_no
        self.line = line

    def peek(self) -> Token:
        return self.tokens[self.idx]

    def next(self) -> Token:
        tok = self.tokens[self.idx]
        if tok.kind != "eof":
            self.idx += 1
        return tok

    def expect(self, kind: str) -> Token:
        tok = self.peek()
        if tok.kind != kind:
            raise ParseError(f"期望 {kind}，实际遇到 {tok.text or '行尾'}",
                             self.line_no, self.line, tok.pos + 1)
        return self.next()

    def parse(self) -> Node:
        node = self.parse_ternary()
        if self.peek().kind != "eof":
            tok = self.peek()
            raise ParseError(f"表达式解析后仍有多余记号 {tok.text!r}",
                             self.line_no, self.line, tok.pos + 1)
        return node

    def parse_ternary(self) -> Node:
        cond = self.parse_or()
        if self.peek().kind == "question":
            self.next()
            then = self.parse_ternary()
            self.expect("colon")
            otherwise = self.parse_ternary()
            return Tern(cond, then, otherwise)
        return cond

    def parse_or(self) -> Node:
        node = self.parse_and()
        while self.peek().kind == "or":
            op = self.next()
            right = self.parse_and()
            node = Bin("or", node, right)
        return node

    def parse_and(self) -> Node:
        node = self.parse_cmp()
        while self.peek().kind == "and":
            self.next()
            right = self.parse_cmp()
            node = Bin("and", node, right)
        return node

    def parse_cmp(self) -> Node:
        node = self.parse_add()
        kind_map = {"eq": "==", "ne": "!=", "lt": "<", "gt": ">", "le": "<=", "ge": ">="}
        if self.peek().kind in kind_map:
            tok = self.next()
            right = self.parse_add()
            node = Bin(kind_map[tok.kind], node, right)
        return node

    def parse_add(self) -> Node:
        node = self.parse_mul()
        while self.peek().kind in ("plus", "minus"):
            tok = self.next()
            right = self.parse_mul()
            node = Bin("+" if tok.kind == "plus" else "-", node, right)
        return node

    def parse_mul(self) -> Node:
        node = self.parse_unary()
        while self.peek().kind in ("star", "slash", "divfloor"):
            tok = self.next()
            right = self.parse_unary()
            op = {"star": "*", "slash": "/", "divfloor": "//"}[tok.kind]
            node = Bin(op, node, right)
        return node

    def parse_unary(self) -> Node:
        if self.peek().kind == "minus":
            self.next()
            return Unary("-", self.parse_unary())
        if self.peek().kind == "plus":
            self.next()
            return Unary("+", self.parse_unary())
        return self.parse_primary()

    def parse_primary(self) -> Node:
        tok = self.peek()
        if tok.kind == "number":
            self.next()
            try:
                return Num(as_fraction(tok.text))
            except ValueError as exc:
                raise ParseError(f"非法数字 {tok.text!r}: {exc}",
                                 self.line_no, self.line, tok.pos + 1)
        if tok.kind == "lparen":
            self.next()
            node = self.parse_ternary()
            self.expect("rparen")
            return node
        if tok.kind == "ident":
            self.next()
            if self.peek().kind == "lparen":
                self.next()
                args: list[Node] = []
                if self.peek().kind != "rparen":
                    args.append(self.parse_ternary())
                    while self.peek().kind == "comma":
                        self.next()
                        args.append(self.parse_ternary())
                self.expect("rparen")
                return Call(tok.text, tuple(args))
            return Var(tok.text)
        raise ParseError(f"表达式意外记号 {tok.text or '行尾'}",
                         self.line_no, self.line, tok.pos + 1)


def parse_expression(text: str, line_no: int | None = None,
                     line: str | None = None) -> Node:
    tokens = tokenize_expr(text, line_no, line)
    return ExprParser(tokens, line_no, line).parse()


# --------------------------------------------------------------------------- #
# 语句解析
# --------------------------------------------------------------------------- #

_CLAIM_WORDS = {"associative": "associative", "commutative": "commutative",
                "mergeable": "mergeable", "monoid": "monoid",
                "可结合": "associative", "可交换": "commutative"}
_TYPE_WORDS = {"int", "integer", "float", "real", "rational", "frac", "str",
               "string", "text", "team", "bool", "boolean", "整数", "字符串",
               "球队", "布尔", "分数"}


def _strip_comment(line: str) -> str:
    # 语言里没有字符串字面量，# 一律是注释起点。
    return line.split("#", 1)[0].strip()


def _parse_field_list(content: str, line_no: int, raw: str) -> tuple[FieldDecl, ...]:
    fields: list[FieldDecl] = []
    for part in content.split(","):
        part = part.strip()
        if not part:
            continue
        if ":" not in part:
            raise ParseError(f"字段声明需要 '名字: 类型'，得到 {part!r}", line_no, raw)
        name, type_name = (p.strip() for p in part.split(":", 1))
        if not name.replace("_", "").isalnum():
            raise ParseError(f"非法字段名 {name!r}", line_no, raw)
        fields.append(FieldDecl(name=name, type_name=type_name))
    if not fields:
        raise ParseError("记录声明至少需要一个字段", line_no, raw)
    return tuple(fields)


def _parse_rank_keys(rest: str, line_no: int, raw: str) -> tuple[RankKey, ...]:
    # 按 then / 逗号 切分；保留每个键尾部的 asc/desc。
    chunks = []
    buf = ""
    tokens = tokenize_expr(rest, line_no, raw)
    # 直接用正则级别的切分更稳妥：先把 then 当分隔符。
    import re
    pieces = re.split(r"\bthen\b|,", rest)
    for piece in pieces:
        words = piece.strip().split()
        if not words:
            continue
        name = words[0]
        direction = "desc"
        if len(words) >= 2:
            tail = words[1].lower()
            if tail in ("asc", "ascending", "升序"):
                direction = "asc"
            elif tail in ("desc", "descending", "降序"):
                direction = "desc"
            else:
                raise ParseError(f"比较方向只能是 asc/desc，得到 {words[1]!r}",
                                 line_no, raw)
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            raise ParseError(f"非法比较项 {name!r}", line_no, raw)
        chunks.append(RankKey(name=name, direction=direction))
    if not chunks:
        raise ParseError("rank 声明至少需要一个比较项", line_no, raw)
    return tuple(chunks)


def parse_source(source: str) -> Program:
    if isinstance(source, bytes):
        source = source.decode("utf-8")
    program = Program(source=source)
    for line_no, raw_line in enumerate(source.splitlines(), start=1):
        line = _strip_comment(raw_line)
        if not line:
            continue
        low = line.lower()
        try:
            if low.startswith("record ") or low.startswith("record\t"):
                body = line[len("record"):].strip()
                m = _match_record_header(body, line_no, line)
                program.statements.append(
                    RecordDecl(name=m[0], fields=m[1], line_no=line_no))
                continue

            if low.startswith("rank by"):
                rest = line[len("rank by"):].strip()
                keys = _parse_rank_keys(rest, line_no, line)
                program.statements.append(RankDecl(keys=keys, line_no=line_no))
                continue

            if low.startswith("publish"):
                program.statements.append(_parse_publish(line, line_no))
                continue

            if low.startswith("require"):
                program.statements.append(_parse_require(line, line_no))
                continue

            program.statements.append(_parse_aggregate_line(line, line_no))
        except ParseError:
            raise
        except Exception as exc:  # 解析器内部错误也要带上坐标
            raise ParseError(f"无法解析语句: {exc}", line_no, line) from exc
    return program


def _match_record_header(body: str, line_no: int, raw: str) -> tuple[str, tuple[FieldDecl, ...]]:
    import re
    m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*([({])(.*)([)}])\s*$", body)
    if not m:
        raise ParseError("记录声明形如 record Name(a: int, b: str)", line_no, raw)
    name, open_ch, content, close_ch = m.groups()
    if (open_ch == "(" and close_ch != ")") or (open_ch == "{" and close_ch != "}"):
        raise ParseError("记录声明括号不匹配", line_no, raw)
    return name, _parse_field_list(content, line_no, raw)


def _parse_publish(line: str, line_no: int) -> PublishDecl:
    import re
    low = line.lower()
    complete_only = "complete" in low
    if "all matches" in low or low.strip() == "publish all":
        complete_only = False
    min_matches = None
    m = re.search(r"minimum\s+matches\s*(?:>=|=)?\s*(\d+)", low)
    if not m:
        m = re.search(r"min(?:imum)?\s+(\d+)\s*matches", low)
    if m:
        min_matches = int(m.group(1))
    if "only complete matches" not in low and complete_only and "complete" not in low:
        raise ParseError("publish 声明应为 'publish only complete matches' 或 'publish all matches'",
                         line_no, line)
    return PublishDecl(complete_only=complete_only, min_matches=min_matches,
                      line_no=line_no, raw=line)


def _parse_require(line: str, line_no: int) -> PublishDecl:
    import re
    m = re.match(r"^require\s+matches\s*(>=|>|=|==)?\s*(\d+)\s*$", line.strip(), re.I)
    if not m:
        raise ParseError("require 声明形如 'require matches >= 2'", line_no, line)
    min_matches = int(m.group(2))
    return PublishDecl(complete_only=True, min_matches=min_matches,
                       line_no=line_no, raw=line)


def _parse_aggregate_line(line: str, line_no: int) -> AggDecl:
    # 找到顶层等号（不在括号内）。
    depth = 0
    eq_pos = -1
    for i, ch in enumerate(line):
        if ch in "({":
            depth += 1
        elif ch in ")}":
            depth -= 1
        elif ch == "=" and depth == 0:
            if i + 1 < len(line) and line[i + 1] == "=":
                continue
            eq_pos = i
            break
    if eq_pos < 0:
        raise ParseError("汇总声明需要 '名字 = 表达式'", line_no, line)
    left = line[:eq_pos].strip()
    right = line[eq_pos + 1:].strip()
    left_tokens = left.split()
    kind = "aggregate"
    if len(left_tokens) == 2 and left_tokens[0].lower() in ("score", "aggregate", "fold"):
        kind = left_tokens[0].lower()
        name = left_tokens[1]
    elif len(left_tokens) == 1:
        name = left_tokens[0]
    else:
        raise ParseError(f"无法识别的声明头部 {left!r}，应为 '[score|aggregate|fold] 名字'",
                         line_no, line)
    import re
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise ParseError(f"非法汇总名 {name!r}", line_no, line)

    tokens = tokenize_expr(right, line_no, line)
    parser = ExprParser(tokens, line_no, line)
    expr = parser.parse_ternary()
    # 表达式之后的残留 ident 即定律声明。
    claims: list[str] = []
    while parser.peek().kind != "eof":
        tok = parser.next()
        if tok.kind == "ident" and tok.text.lower() in _CLAIM_WORDS:
            claims.append(_CLAIM_WORDS[tok.text.lower()])
        elif tok.kind == "ident":
            # 允许 "associative=true" 之类？这里把未知尾部记为多余记号。
            raise ParseError(f"未知声明修饰 {tok.text!r}", line_no, line, tok.pos + 1)
        else:
            raise ParseError(f"表达式尾部出现意外记号 {tok.text!r}",
                             line_no, line, tok.pos + 1)
    return AggDecl(name=name, expr=expr, kind=kind, claims=tuple(claims),
                   line_no=line_no, raw=line)


# --------------------------------------------------------------------------- #
# 求值
# --------------------------------------------------------------------------- #

def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, Fraction)):
        return value != 0
    if value is None:
        return False
    return bool(value)


def eval_expr(node: Node, env: Mapping[str, Any] | None = None) -> Any:
    """在给定环境下求值 AST。数值为 Fraction，比较/逻辑返回 bool。"""
    env = env or {}
    if isinstance(node, Num):
        return node.value
    if isinstance(node, Var):
        if node.name in env:
            return env[node.name]
        # 允许布尔谓词以 False 缺省？不——未绑定名字是编译/运行错误，
        # 但 win/draw/loss 由引擎显式绑定，这里给出清晰错误。
        raise NameError(f"未绑定的标识符 {node.name!r}")
    if isinstance(node, Unary):
        value = eval_expr(node.operand, env)
        if node.op == "-":
            return -as_fraction(value)
        return as_fraction(value)
    if isinstance(node, Bin):
        if node.op == "and":
            left = eval_expr(node.left, env)
            return _truthy(left) and _truthy(eval_expr(node.right, env))
        if node.op == "or":
            left = eval_expr(node.left, env)
            return _truthy(left) or _truthy(eval_expr(node.right, env))
        left = eval_expr(node.left, env)
        right = eval_expr(node.right, env)
        if node.op in ("==", "!=", "<", ">", "<=", ">="):
            lf, rf = _compare_pair(left, right)
            result = {"==": lf == rf, "!=": lf != rf, "<": lf < rf,
                      ">": lf > rf, "<=": lf <= rf, ">=": lf >= rf}[node.op]
            return result
        lf, rf = as_fraction(left), as_fraction(right)
        if node.op == "+":
            return lf + rf
        if node.op == "-":
            return lf - rf
        if node.op == "*":
            return lf * rf
        if node.op == "/":
            if rf == 0:
                raise ZeroDivisionError("计分表达式出现除以零")
            return lf / rf
        if node.op == "//":
            return lf.numerator // lf.denominator // (rf.numerator // rf.denominator) \
                if rf.denominator == 1 else Fraction(int(lf / rf))
        raise ValueError(f"未知运算符 {node.op}")
    if isinstance(node, Tern):
        cond = eval_expr(node.cond, env)
        return eval_expr(node.then if _truthy(cond) else node.otherwise, env)
    if isinstance(node, Call):
        return _eval_call(node, env)
    raise TypeError(f"无法求值的节点 {type(node)!r}")


def _compare_pair(left: Any, right: Any) -> tuple[Any, Any]:
    if isinstance(left, str) or isinstance(right, str):
        return left, right
    return as_fraction(left), as_fraction(right)


def _eval_call(node: Call, env: Mapping[str, Any]) -> Any:
    name = node.name.lower()
    if name == "sum":
        if len(node.args) != 1:
            raise ValueError("sum(...) 恰好接受一个表达式参数")
        # 逐记录聚合由引擎在记录上下文里反复求值；这里若环境带 __records__
        # 则在所有记录上求和，否则按单值环境求值（代数原语场景）。
        records = env.get("__records__")
        if records is not None:
            total = Fraction(0)
            for record_env in records:
                total += as_fraction(eval_expr(node.args[0], record_env))
            return total
        return as_fraction(eval_expr(node.args[0], env))
    if name == "count":
        records = env.get("__records__")
        if records is not None:
            return Fraction(len(records))
        return Fraction(len(node.args))
    if name in ("max", "min"):
        values = [as_fraction(eval_expr(a, env)) for a in node.args]
        if not values:
            return Fraction(0)
        return max(values) if name == "max" else min(values)
    raise NameError(f"未知内建函数 {node.name!r}")


def free_variables(node: Node) -> set[str]:
    """收集表达式中引用的全部标识符（不含内建函数名）。"""
    found: set[str] = set()
    if isinstance(node, Num):
        return found
    if isinstance(node, Var):
        found.add(node.name)
    elif isinstance(node, Unary):
        found |= free_variables(node.operand)
    elif isinstance(node, Bin):
        found |= free_variables(node.left) | free_variables(node.right)
    elif isinstance(node, Tern):
        found |= free_variables(node.cond) | free_variables(node.then) | free_variables(node.otherwise)
    elif isinstance(node, Call):
        if node.name.lower() not in ("sum", "count", "max", "min"):
            found.add(node.name)
        for arg in node.args:
            found |= free_variables(arg)
    return found
