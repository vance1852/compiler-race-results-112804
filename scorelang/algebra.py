"""代数声明核验：把 ``associative`` / ``commutative`` 声明当成可证伪命题。

有限搜索只能**反证**而不能证明普遍定律；因此本模块的职责是：

1. 用场景给出的 ``algebra_checks`` 具体三元组/二元组直接检验；
2. 在合法记录取值域（非负整数比分及其汇总值）内枚举，寻找最小反例；
3. 一旦找到反例，返回**原语**（声明的步进表达式文本）与具体组合及
   两种括号/交换次序下的精确结果。

对 examples/source.txt 中植入的
``fold momentum = (prior + result) / 2 associative``，
平均步进原语既不满足结合律：``((0+0)/2+2)/2 = 1`` 而
``(0+(0+2)/2)/2 = 1/2``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Iterable, Sequence

from .dsl import AggDecl, Node, eval_expr, expr_to_text
from .values import as_fraction, fraction_text, jsonable


@dataclass
class Witness:
    law: str
    primitive: str
    args: list[Any]
    left: str
    right: str
    equal: bool
    source: str = "search"  # scenario_check | search
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return jsonable({
            "law": self.law,
            "primitive": self.primitive,
            "args": self.args,
            "left": self.left,
            "right": self.right,
            "equal": self.equal,
            "source": self.source,
            "note": self.note,
        })


def apply_step(expr: Node, prior: Fraction, result: Fraction) -> Fraction:
    """求值二元步进原语 f(prior, result)。"""
    value = eval_expr(expr, {"prior": prior, "result": result})
    return as_fraction(value)


def evaluate_ordered_fold(expr: Node, values: Iterable[Any],
                          initial: Any = 0) -> Fraction:
    """在**有完备次序的端点**上按固定序列执行折叠。

    分段场景下没有结合律保证时，各分段的部分折叠不能任意合并；
    这类指标（如被反例证伪的平均折叠）必须把全部记录按确定次序
    送到本函数求值。
    """
    prior = as_fraction(initial)
    for value in values:
        prior = apply_step(expr, prior, as_fraction(value))
    return prior


def associativity_witness(expr: Node, a: Any, b: Any, c: Any,
                          source: str = "scenario_check") -> Witness | None:
    """检验三元组 (a,b,c)：f(f(a,b),c) 是否等于 f(a,f(b,c))。"""
    a, b, c = as_fraction(a), as_fraction(b), as_fraction(c)
    inner_ab = apply_step(expr, a, b)
    inner_bc = apply_step(expr, b, c)
    left = apply_step(expr, inner_ab, c)
    right = apply_step(expr, a, inner_bc)
    equal = left == right
    return Witness(
        law="associative",
        primitive=expr_to_text(expr),
        args=[fraction_text(a), fraction_text(b), fraction_text(c)],
        left=fraction_text(left),
        right=fraction_text(right),
        equal=equal,
        source=source,
        note=("两种括号结果一致" if equal else
              "f(f(a,b),c) ≠ f(a,f(b,c))，结合律声明被该记录组合证伪"),
    )


def commutativity_witness(expr: Node, a: Any, b: Any,
                          source: str = "scenario_check") -> Witness | None:
    """检验二元组 (a,b)：f(a,b) 是否等于 f(b,a)。"""
    a, b = as_fraction(a), as_fraction(b)
    left = apply_step(expr, a, b)
    right = apply_step(expr, b, a)
    equal = left == right
    return Witness(
        law="commutative",
        primitive=expr_to_text(expr),
        args=[fraction_text(a), fraction_text(b)],
        left=fraction_text(left),
        right=fraction_text(right),
        equal=equal,
        source=source,
        note=("交换后结果一致" if equal else
              "f(a,b) ≠ f(b,a)，可交换声明被该记录组合证伪"),
    )


def _domain_values(lo: int = 0, hi: int = 4) -> list[Fraction]:
    return [Fraction(i) for i in range(lo, hi + 1)]


def find_associativity_counterexample(expr: Node,
                                      domain: Sequence[Fraction] | None = None
                                      ) -> Witness | None:
    """枚举合法取值组合，返回第一个（按参数和最小）结合律反例。"""
    values = domain or _domain_values(0, 4)
    candidates: list[tuple[int, Witness]] = []
    for a in values:
        for b in values:
            for c in values:
                w = associativity_witness(expr, a, b, c, source="search")
                assert w is not None
                if not w.equal:
                    score = int(a + b + c)
                    candidates.append((score, w))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1].args))
    return candidates[0][1]


def find_commutativity_counterexample(expr: Node,
                                      domain: Sequence[Fraction] | None = None
                                      ) -> Witness | None:
    values = domain or _domain_values(0, 6)
    candidates: list[tuple[int, Witness]] = []
    for a in values:
        for b in values:
            w = commutativity_witness(expr, a, b, source="search")
            assert w is not None
            if not w.equal:
                candidates.append((int(a + b), w))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1].args))
    return candidates[0][1]


def _supplied_triples(checks: Sequence[Sequence[Any]] | None) -> list[list[Any]]:
    return [list(c) for c in (checks or [])]


def audit_aggregate(agg: AggDecl, algebra_checks: Sequence[Sequence[Any]] | None = None,
                    *, search: bool = True) -> dict[str, Any]:
    """核验一个汇总/折叠声明上的全部代数定律。

    返回可 JSON 化的审计结果；``claims`` 中每项给出 law/holds/
    counterexample（若被证伪）以及全部供给检验的结果。
    """
    claims_out: list[dict[str, Any]] = []
    supplied = _supplied_triples(algebra_checks)

    for law in agg.claims:
        if law == "associative":
            supplied_witnesses: list[Witness] = []
            for triple in supplied:
                if len(triple) >= 3:
                    w = associativity_witness(agg.expr, triple[0], triple[1], triple[2],
                                             source="scenario_check")
                    if w is not None:
                        supplied_witnesses.append(w)
            counterexample = next((w for w in supplied_witnesses if not w.equal), None)
            search_witness = find_associativity_counterexample(agg.expr) if search else None
            if counterexample is None:
                counterexample = search_witness
            holds = counterexample is None and all(w.equal for w in supplied_witnesses)
            claims_out.append({
                "law": law,
                "claimed": True,
                "holds": holds,
                "primitive": f"{agg.name}.step = {expr_to_text(agg.expr)}",
                "expression": expr_to_text(agg.expr),
                "supplied_checks": [w.to_dict() for w in supplied_witnesses],
                "counterexample": counterexample.to_dict() if counterexample else None,
                "search_counterexample": search_witness.to_dict() if search_witness else None,
                "verdict": ("声明成立（在枚举域与供给检验内未发现反例）"
                            if holds else
                            "声明不成立：存在合法记录组合使该原语不满足"
                            + ("结合律" if law == "associative" else "交换律")),
            })
        elif law == "commutative":
            supplied_witnesses = []
            for pair in supplied:
                if len(pair) >= 2:
                    w = commutativity_witness(agg.expr, pair[0], pair[1],
                                              source="scenario_check")
                    if w is not None:
                        supplied_witnesses.append(w)
            counterexample = next((w for w in supplied_witnesses if not w.equal), None)
            search_witness = find_commutativity_counterexample(agg.expr) if search else None
            if counterexample is None:
                counterexample = search_witness
            holds = counterexample is None and all(w.equal for w in supplied_witnesses)
            claims_out.append({
                "law": law,
                "claimed": True,
                "holds": holds,
                "primitive": f"{agg.name}.step = {expr_to_text(agg.expr)}",
                "expression": expr_to_text(agg.expr),
                "supplied_checks": [w.to_dict() for w in supplied_witnesses],
                "counterexample": counterexample.to_dict() if counterexample else None,
                "search_counterexample": search_witness.to_dict() if search_witness else None,
                "verdict": ("声明成立（在枚举域与供给检验内未发现反例）"
                            if holds else
                            "声明不成立：存在合法记录组合使该原语不满足交换律"),
            })
        elif law in ("mergeable", "monoid"):
            # mergeable/monoid 是对合并协议的要求，由编译器按聚合形态分类，
            # 这里不做二元律搜索。
            claims_out.append({
                "law": law, "claimed": True, "holds": None,
                "primitive": f"{agg.name}",
                "expression": expr_to_text(agg.expr),
                "counterexample": None, "supplied_checks": [],
                "verdict": "合并协议标记，由编译器按 sum/fold 形态判定",
            })
    return {
        "aggregate": agg.name,
        "kind": agg.kind,
        "line": agg.line_no,
        "expression": expr_to_text(agg.expr),
        "claims": claims_out,
    }


def audit_algebra(program: Any, algebra_checks: Sequence[Sequence[Any]] | None = None,
                  *, search: bool = True) -> list[dict[str, Any]]:
    """审计程序中所有带定律声明的汇总。"""
    return [audit_aggregate(agg, algebra_checks, search=search)
            for agg in program.aggregates() if agg.claims]


def first_false_claim(audit: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """返回第一个被反例证伪的声明审计项（含原语与反例）。"""
    for agg_audit in audit:
        for claim in agg_audit["claims"]:
            if claim.get("holds") is False and claim.get("counterexample"):
                return claim
    return None
