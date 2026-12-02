"""把 DSL 源码编译成带分段执行分析的产物。

编译产物回答发布员最关心的问题：

* 每个汇总是不是任意分组后都相同（``sum`` 类可合并幺半群）；
* 哪些比较项依赖全局对手汇总（``opponent_pts``）或外部表（``fair_play``）；
* 哪些 ``fold`` 带被反例证伪的代数声明，只能在有完备次序的端点执行。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

from .algebra import audit_algebra
from .dsl import (AggDecl, Program, PublishDecl, RankDecl, parse_source,
                   expr_to_text, free_variables, Call)
from .values import canonical_dumps, fingerprint


# 单场记录上下文里允许出现的名字（字段 + 主队视角谓词）
RECORD_CONTEXT_NAMES = {
    "id", "match_id", "home", "away", "home_team", "away_team",
    "home_score", "away_score", "hs", "as", "score", "goals",
    "goals_for", "goals_against", "opponent", "opponent_score",
    "team", "win", "draw", "loss",
}
OPPONENT_PTS = "opponent_pts"
EXTERNAL_TABLE_KEYS = {"fair_play", "fairplay"}


@dataclass
class AggregatePlan:
    name: str
    kind: str
    expression: str
    claims: list[str]
    line: int
    merge_kind: str          # sum | ordered_fold | count | unknown
    segment_safe: bool
    merge_op: str | None
    identity: Any
    reasons: list[str] = field(default_factory=list)
    algebra: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "expression": self.expression,
            "claims": self.claims,
            "line": self.line,
            "merge_kind": self.merge_kind,
            "segment_safe": self.segment_safe,
            "merge_op": self.merge_op,
            "identity": self.identity,
            "reasons": self.reasons,
            "algebra": self.algebra,
        }


@dataclass
class RankKeyPlan:
    name: str
    direction: str
    role: str               # aggregate | opponent_summary | external_table | unknown
    segment_safe: bool
    needs_global_endpoint: bool
    note: str

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "direction": self.direction, "role": self.role,
                "segment_safe": self.segment_safe,
                "needs_global_endpoint": self.needs_global_endpoint,
                "note": self.note}


@dataclass
class RankPlan:
    keys: list[RankKeyPlan]
    lexicographic: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {"lexicographic": self.lexicographic,
                "keys": [k.to_dict() for k in self.keys]}


@dataclass
class CompiledProgram:
    source: str
    program: Program
    aggregates: list[AggregatePlan]
    rank_plan: RankPlan | None
    publish: dict[str, Any]
    algebra_audit: list[dict[str, Any]]
    fingerprint: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "fingerprint": self.fingerprint,
            "source": self.source,
            "records": [r.to_dict() for r in self.program.records()],
            "aggregates": [a.to_dict() for a in self.aggregates],
            "rank": self.rank_plan.to_dict() if self.rank_plan else None,
            "publish": self.publish,
            "algebra_audit": self.algebra_audit,
        }

    def aggregate(self, name: str) -> AggregatePlan | None:
        for agg in self.aggregates:
            if agg.name == name:
                return agg
        return None

    def rank_key_names(self) -> list[str]:
        return [k.name for k in self.rank_plan.keys] if self.rank_plan else []

    def canonical(self) -> str:
        return canonical_dumps(self.to_dict())


def _classify_aggregate(agg: AggDecl, audit_by_name: dict[str, dict[str, Any]]
                        ) -> AggregatePlan:
    expr_text = expr_to_text(agg.expr)
    audit = audit_by_name.get(agg.name)
    reasons: list[str] = []

    # sum(...) 形态：逐记录表达式在每个分段内求值，局部和可用 + 合并。
    if isinstance(agg.expr, Call) and agg.expr.name.lower() == "sum" and len(agg.expr.args) == 1:
        inner = agg.expr.args[0]
        free = free_variables(inner)
        illegal = free - RECORD_CONTEXT_NAMES
        if illegal:
            reasons.append(f"sum 内部引用了记录上下文之外的名字 {sorted(illegal)}，"
                           "不能直接按场分段")
            return AggregatePlan(agg.name, agg.kind, expr_text, list(agg.claims),
                                 agg.line_no, "unknown", False, None, None, reasons, audit)
        return AggregatePlan(
            name=agg.name, kind=agg.kind, expression=expr_text,
            claims=list(agg.claims), line=agg.line_no, merge_kind="sum",
            segment_safe=True, merge_op="+", identity=0,
            reasons=["逐记录表达式只依赖单条记录与主队视角谓词；"
                     "局部求和满足结合/交换，任意分组后合并结果相同"],
            algebra=audit)

    if isinstance(agg.expr, Call) and agg.expr.name.lower() == "count":
        return AggregatePlan(agg.name, agg.kind, expr_text, list(agg.claims),
                             agg.line_no, "count", True, "+", 0,
                             ["计数可按分段相加合并"], audit)

    # 其余（含 fold 步进表达式）：默认是有序折叠，依赖记录次序。
    segment_safe = False
    merge_kind = "ordered_fold"
    blocking = None
    if audit:
        for claim in audit.get("claims", []):
            if claim.get("holds") is False:
                blocking = claim
                break
    if blocking is not None:
        cex = blocking.get("counterexample") or {}
        reasons.append(
            f"声明的 {blocking['law']} 定律被反例证伪：原语 "
            f"{blocking.get('primitive')}；反例组合 {cex.get('args')}，"
            f"两种次序结果 {cex.get('left')} ≠ {cex.get('right')}；"
            "该指标依赖固定次序，必须在具备完备次序的端点执行")
    else:
        reasons.append("fold/步进表达式按记录序列累积，合并分段需要额外的"
                       "折叠摘要协议；在未证明代数定律前不得任意分组")
    if agg.claims and blocking is None:
        reasons.append("声明的代数定律在有限枚举与供给检验中未发现反例，"
                       "但有限搜索不能替代证明；保守起见仍走完备次序端点")
    return AggregatePlan(agg.name, agg.kind, expr_text, list(agg.claims),
                         agg.line_no, merge_kind, segment_safe, None, None,
                         reasons, audit)


def _classify_rank_key(name: str, agg_by_name: dict[str, AggregatePlan]
                       ) -> RankKeyPlan:
    if name == OPPONENT_PTS:
        return RankKeyPlan(
            name=name, direction="desc", role="opponent_summary",
            segment_safe=False, needs_global_endpoint=True,
            note=("对手积分是对手球队当前有效总积分的汇总，依赖跨分段的"
                  "全队总分与比赛关系图；各记分机的局部值不能直接排名，"
                  "必须在合并后的全局端点计算"))
    if name in EXTERNAL_TABLE_KEYS:
        return RankKeyPlan(
            name=name, direction="desc", role="external_table",
            segment_safe=True, needs_global_endpoint=False,
            note="外部输入的静态比较表（按队取值），随项目装入，合并不改变值")
    if name in agg_by_name:
        plan = agg_by_name[name]
        if plan.segment_safe:
            return RankKeyPlan(name=name, direction="desc", role="aggregate",
                               segment_safe=True, needs_global_endpoint=False,
                               note=f"引用可合并汇总 {name}（{plan.merge_kind}）")
        return RankKeyPlan(name=name, direction="desc", role="aggregate",
                           segment_safe=False, needs_global_endpoint=True,
                           note=f"引用顺序敏感汇总 {name}，须在完备次序端点计算")
    return RankKeyPlan(name=name, direction="desc", role="unknown",
                       segment_safe=False, needs_global_endpoint=True,
                       note=f"未在源码中声明的比较项 {name}，运行时按外部表尝试")


def compile_source(source: str | bytes | Program,
                   algebra_checks: Sequence[Sequence[Any]] | None = None,
                   *, audit: bool = True) -> CompiledProgram:
    """编译源码并生成分段分析与代数审计。"""
    if isinstance(source, Program):
        program = source
        text = program.source
    elif isinstance(source, bytes):
        text = source.decode("utf-8")
        program = parse_source(text)
    else:
        text = source
        program = parse_source(text)

    algebra_audit = audit_algebra(program, algebra_checks) if audit else []
    audit_by_name = {item["aggregate"]: item for item in algebra_audit}

    agg_plans = [_classify_aggregate(agg, audit_by_name)
                 for agg in program.aggregates()]
    agg_by_name = {p.name: p for p in agg_plans}

    rank_decl = program.rank()
    rank_plan = None
    if rank_decl is not None:
        keys = []
        for key in rank_decl.keys:
            plan = _classify_rank_key(key.name, agg_by_name)
            # 源码显式方向覆盖默认
            if key.direction != "desc":
                plan = RankKeyPlan(name=plan.name, direction=key.direction,
                                   role=plan.role, segment_safe=plan.segment_safe,
                                   needs_global_endpoint=plan.needs_global_endpoint,
                                   note=plan.note)
            keys.append(plan)
        rank_plan = RankPlan(keys=keys)

    publish_decls = [s for s in program.statements
                     if isinstance(s, PublishDecl)]
    if publish_decls:
        # 多条发布/门槛声明合并：完赛过滤取最严格，场次门槛取最大值。
        complete_only = all(p.complete_only for p in publish_decls)
        thresholds = [p.min_matches for p in publish_decls if p.min_matches is not None]
        min_matches = max(thresholds) if thresholds else 1
        raw = "；".join(p.raw for p in publish_decls)
    else:
        complete_only, min_matches, raw = True, 1, "（未声明，默认只计完赛且至少 1 场）"
    publish = {
        "complete_only": complete_only,
        "min_matches": min_matches,
        "raw": raw,
    }

    compiled = CompiledProgram(
        source=text, program=program, aggregates=agg_plans,
        rank_plan=rank_plan, publish=publish,
        algebra_audit=algebra_audit, fingerprint="")
    # 编译产物指纹只依赖源码与语句结构（分析结论是其确定性派生），
    # 便于不同分段装载同一规则时核对“编译产物一致”。
    compiled.fingerprint = fingerprint({
        "source": text,
        "statements": [s.to_dict() for s in program.statements],
    })
    return compiled
