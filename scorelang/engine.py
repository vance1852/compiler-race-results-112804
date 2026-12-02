"""计分运行时：逐场求值、全局决胜、分段合并与一致性校验。

设计要点
--------
* ``pts`` 这类 ``sum`` 汇总在分段内按记录求值，分段结果是可加的局部
  汇总，合并时直接相加——任意分组、任意到达次序结果相同。
* ``opponent_pts`` 不是局部量：它需要所有对手的**有效总积分**与完整
  比赛关系图，因此只在合并后的全局端点计算。
* 排名是声明比较链的字典序：前一个键相等才看下一个键（“只在同分时
  使用的比较项”）。
* 未完赛记录不产生比分积分，但会给依赖它的比较键打上未定依赖；
  场次不足的球队名次为 ``undecided``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any, Mapping, Sequence

from .compiler import CompiledProgram
from .dsl import AggDecl, eval_expr
from .records import MatchRecord
from .values import as_fraction, fingerprint, jsonable


# --------------------------------------------------------------------------- #
# 记录上下文与单队汇总
# --------------------------------------------------------------------------- #

def record_team_env(rec: MatchRecord, team: str) -> dict[str, Any]:
    """构造某支球队观看一条比赛记录时的表达式环境。"""
    env: dict[str, Any] = {
        "id": rec.id, "match_id": rec.id,
        "home": rec.home, "away": rec.away,
        "home_team": rec.home, "away_team": rec.away,
        "home_score": rec.home_score, "away_score": rec.away_score,
        "hs": rec.home_score, "as": rec.away_score,
        "team": team,
        "win": False, "draw": False, "loss": False,
        "goals": 0, "score": 0, "goals_for": 0, "goals_against": 0,
        "opponent": None, "opponent_score": None,
    }
    side = rec.side_score(team)
    if side is not None:
        gf, ga = side
        opponent = rec.away if team == rec.home else rec.home
        env.update({
            "goals": gf, "score": gf, "goals_for": gf,
            "goals_against": ga, "opponent_score": ga,
            "opponent": opponent,
            "win": gf > ga, "draw": gf == ga, "loss": gf < ga,
        })
    return env


def _sum_aggregate_decl(compiled: CompiledProgram, name: str) -> AggDecl | None:
    from .dsl import Call
    for agg in compiled.program.aggregates():
        if agg.name == name and isinstance(agg.expr, Call) \
                and agg.expr.name.lower() == "sum":
            return agg
    return None


def evaluate_team_sum(agg: AggDecl, team: str,
                      records: Mapping[str, MatchRecord],
                      *, complete_only: bool = True) -> Fraction:
    """对一支球队的所有（完赛）记录求 ``sum(inner)`` 的精确值。"""
    from .dsl import Call
    assert isinstance(agg.expr, Call) and agg.expr.args
    inner = agg.expr.args[0]
    total = Fraction(0)
    for rec in records.values():
        if team not in rec.teams:
            continue
        if complete_only and not rec.is_complete:
            continue
        env = record_team_env(rec, team)
        total += as_fraction(eval_expr(inner, env))
    return total


def all_team_match_points(compiled: CompiledProgram,
                          records: Mapping[str, MatchRecord],
                          *, aggregate_name: str | None = None
                          ) -> dict[str, Fraction]:
    """计算所有参赛队在可合并 sum 汇总上的总分（默认取排名链第一个聚合键）。"""
    rank_names = compiled.rank_key_names()
    agg_name = aggregate_name or (rank_names[0] if rank_names else "pts")
    agg = _sum_aggregate_decl(compiled, agg_name)
    if agg is None:
        # 源码里没有同名 sum 时，退化为找任意 score sum。
        for candidate in compiled.program.aggregates():
            from .dsl import Call
            if candidate.kind == "score" and isinstance(candidate.expr, Call):
                agg = candidate
                agg_name = candidate.name
                break
    if agg is None:
        return {}
    teams = sorted({t for rec in records.values() for t in rec.teams})
    return {team: evaluate_team_sum(agg, team, records) for team in teams}


# --------------------------------------------------------------------------- #
# 排名结果结构
# --------------------------------------------------------------------------- #

@dataclass
class RankRow:
    rank: int | None
    team: str
    keys: dict[str, Fraction]
    key_text: dict[str, str]
    played: int
    status: str                      # announced | undecided
    reasons: list[str]
    tainted_keys: dict[str, list[str]] = field(default_factory=dict)
    tied_with: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return jsonable({
            "rank": self.rank,
            "team": self.team,
            "key_text": self.key_text,
            "key_values": {k: str(v) for k, v in self.keys.items()},
            "played": self.played,
            "status": self.status,
            "reasons": self.reasons,
            "tainted_keys": self.tainted_keys,
            "tied_with": self.tied_with,
        })


@dataclass
class Board:
    rows: list[RankRow]
    complete: bool
    provisional: bool
    pending_matches: list[str]
    missing_groups: list[str]
    key_order: list[str]
    stages: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return jsonable({
            "rows": [r.to_dict() for r in self.rows],
            "complete": self.complete,
            "provisional": self.provisional,
            "pending_matches": self.pending_matches,
            "missing_groups": self.missing_groups,
            "key_order": self.key_order,
            "stages": self.stages,
            "order": [r.team for r in self.rows if r.rank is not None],
            "undecided": [r.to_dict() for r in self.rows if r.rank is None],
        })

    def order(self) -> list[str]:
        return [r.team for r in self.rows if r.rank is not None]

    def rank_of(self, team: str) -> int | None:
        for row in self.rows:
            if row.team == team:
                return row.rank
        return None

    def fingerprint(self) -> str:
        return fingerprint([(r.rank, r.team, r.key_text) for r in self.rows])


# --------------------------------------------------------------------------- #
# 核心排名
# --------------------------------------------------------------------------- #

def _external_value(tables: Mapping[str, Mapping[str, Any]], key: str, team: str) -> Fraction:
    for table_name, table in tables.items():
        if table_name == key or table_name.replace("-", "_") == key.replace("-", "_"):
            if team in table:
                return as_fraction(table[team])
    return Fraction(0)


def compute_board(compiled: CompiledProgram,
                  records: Mapping[str, MatchRecord],
                  *,
                  tables: Mapping[str, Mapping[str, Any]] | None = None,
                  sanction_adjustments: Mapping[str, Any] | None = None,
                  points_override: Mapping[str, Any] | None = None,
                  min_matches: int | None = None,
                  missing_groups: Sequence[str] = (),
                  include_teams: Sequence[str] | None = None) -> Board:
    """按编译后的比较链计算榜单。

    ``points_override`` 用于分段合并后的局部汇总；不给定则从记录现场求值。
    """
    tables = tables or {}
    sanctions = {k: as_fraction(v) for k, v in (sanction_adjustments or {}).items()}
    rank_plan = compiled.rank_plan
    key_names = compiled.rank_key_names() or ["pts"]
    directions = {k.name: k.direction for k in rank_plan.keys} if rank_plan else {}

    policy_min = compiled.publish.get("min_matches") or 1
    required = int(min_matches if min_matches is not None else policy_min)

    all_teams = sorted({t for rec in records.values() for t in rec.teams}
                       | set(include_teams or ()))
    pending_ids = sorted(rid for rid, rec in records.items() if not rec.is_complete)

    # 1) 每队比赛积分（分段路径可直接给合并值）
    if points_override is not None:
        match_pts = {team: as_fraction(points_override.get(team, 0)) for team in all_teams}
    else:
        computed = all_team_match_points(compiled, records)
        match_pts = {team: computed.get(team, Fraction(0)) for team in all_teams}

    effective_pts = {team: match_pts[team] + sanctions.get(team, Fraction(0))
                     for team in all_teams}

    # 2) 每队各比较键的值与未定依赖
    team_data: dict[str, dict[str, Any]] = {}
    for team in all_teams:
        own_recs = [rec for rec in records.values() if team in rec.teams]
        complete_recs = [rec for rec in own_recs if rec.is_complete]
        played = len(complete_recs)

        key_values: dict[str, Fraction] = {}
        tainted: dict[str, list[str]] = {key: [] for key in key_names}

        for key in key_names:
            if key == "pts":
                key_values[key] = effective_pts[team]
                deps = sorted({rec.id for rec in own_recs if not rec.is_complete})
                tainted[key] = deps
            elif key == "opponent_pts":
                total = Fraction(0)
                deps: set[str] = set()
                for rec in complete_recs:
                    opp = rec.away if team == rec.home else rec.home
                    if opp is None:
                        continue
                    total += effective_pts.get(opp, Fraction(0))
                    # 对手当前有效总分依赖其全部比赛；未完成比赛保留未定范围
                    for other in records.values():
                        if opp in other.teams and not other.is_complete:
                            deps.add(other.id)
                # 自己的未完赛交锋同样影响该键的范围
                for rec in own_recs:
                    if not rec.is_complete:
                        deps.add(rec.id)
                key_values[key] = total
                tainted[key] = sorted(deps)
            else:
                key_values[key] = _external_value(tables, key, team)
                tainted[key] = []

        team_data[team] = {
            "played": played,
            "key_values": key_values,
            "tainted": tainted,
            "eligible": played >= required,
            "reasons": [] if played >= required else
                       [f"有效完赛场次 {played} 少于规则要求的 {required} 场，名次未定"],
        }

    # 3) 字典序排序（每个键按声明方向；asc 通过取反实现）
    def sort_tuple(team: str) -> tuple[Fraction, ...]:
        values = []
        for key in key_names:
            v = team_data[team]["key_values"][key]
            values.append(v if directions.get(key, "desc") == "desc" else -v)
        return tuple(values)

    eligible = [t for t in all_teams if team_data[t]["eligible"]]
    eligible.sort(key=sort_tuple, reverse=True)

    # 4) 竞赛排名（完全同键则并列，后续名次跳号）
    rows: list[RankRow] = []
    prev_tuple: tuple[Fraction, ...] | None = None
    prev_rank = 0
    for index, team in enumerate(eligible, start=1):
        kt = sort_tuple(team)
        if prev_tuple is not None and kt == prev_tuple:
            rank = prev_rank
        else:
            rank = index
            prev_rank = index
            prev_tuple = kt
        tied = [other for other in eligible
                if other != team and sort_tuple(other) == kt]
        td = team_data[team]
        rows.append(RankRow(
            rank=rank, team=team,
            keys=dict(td["key_values"]),
            key_text={k: (str(v.numerator) if v.denominator == 1 else f"{v.numerator}/{v.denominator}")
                      for k, v in td["key_values"].items()},
            played=td["played"], status="announced", reasons=[],
            tainted_keys={k: v for k, v in td["tainted"].items() if v},
            tied_with=tied))

    # 5) 场次不足 / 数据不全的球队：未定名次
    for team in all_teams:
        if not team_data[team]["eligible"]:
            td = team_data[team]
            rows.append(RankRow(
                rank=None, team=team, keys=dict(td["key_values"]),
                key_text={k: (str(v.numerator) if v.denominator == 1 else f"{v.numerator}/{v.denominator}")
                          for k, v in td["key_values"].items()},
                played=td["played"], status="undecided",
                reasons=td["reasons"],
                tainted_keys={k: v for k, v in td["tainted"].items() if v}))

    complete = not pending_ids and not missing_groups
    provisional = not complete
    board = Board(rows=rows, complete=complete, provisional=provisional,
                  pending_matches=pending_ids, missing_groups=list(missing_groups),
                  key_order=list(key_names))

    # 6) 每个比较前缀下的次序，供“由哪个决胜项引起”的归因使用
    board.stages = rank_prefix_stages(compiled, team_data, key_names)
    return board


def rank_prefix_stages(compiled: CompiledProgram,
                       team_data: Mapping[str, dict[str, Any]],
                       key_names: Sequence[str]) -> list[dict[str, Any]]:
    """返回只用前 k 个比较键时的次序与名次（k=1..n）。"""
    directions = {k.name: k.direction for k in (compiled.rank_plan.keys if compiled.rank_plan else [])}
    stages: list[dict[str, Any]] = []
    for cut in range(1, len(key_names) + 1):
        prefix = list(key_names[:cut])

        def tup(team: str) -> tuple[Fraction, ...]:
            return tuple(
                team_data[team]["key_values"][k]
                if directions.get(k, "desc") == "desc"
                else -team_data[team]["key_values"][k]
                for k in prefix)

        teams = [t for t, d in team_data.items() if d["eligible"]]
        teams.sort(key=tup, reverse=True)
        ranks: dict[str, int] = {}
        prev_t: tuple[Fraction, ...] | None = None
        prev_rank = 0
        for i, team in enumerate(teams, start=1):
            kt = tup(team)
            if prev_t is not None and kt == prev_t:
                ranks[team] = prev_rank
            else:
                ranks[team] = i
                prev_rank = i
                prev_t = kt
        stages.append({"keys": prefix, "order": teams, "ranks": ranks})
    return stages


def ranking_at_prefix(board: Board, key_count: int) -> dict[str, int]:
    if key_count < 1:
        return {}
    stage = board.stages[key_count - 1]
    return dict(stage["ranks"])


# --------------------------------------------------------------------------- #
# 分段执行与合并
# --------------------------------------------------------------------------- #

@dataclass
class SegmentResult:
    name: str
    match_ids: list[str]
    team_points: dict[str, Fraction]
    match_counts: dict[str, int]
    board: Board | None = None

    def to_dict(self) -> dict[str, Any]:
        return jsonable({
            "name": self.name, "match_ids": self.match_ids,
            "team_points": {k: str(v) for k, v in self.team_points.items()},
            "match_counts": self.match_counts,
            "local_order": self.board.order() if self.board else None,
            "local_board": self.board.to_dict() if self.board else None,
        })


def run_segment(compiled: CompiledProgram, name: str, match_ids: Sequence[str],
                records: Mapping[str, MatchRecord], *,
                tables: Mapping[str, Mapping[str, Any]] | None = None,
                include_local_board: bool = False) -> SegmentResult:
    """在一台记分机上处理一个分组：只产出局部可合并汇总与（可选）局部榜。"""
    sub = {mid: records[mid] for mid in match_ids if mid in records}
    points = all_team_match_points(compiled, sub)
    segment_teams = sorted({t for rec in sub.values() for t in rec.teams})
    counts = {team: sum(1 for rec in sub.values()
                        if rec.is_complete and team in rec.teams)
              for team in segment_teams}
    local_board = compute_board(compiled, sub, tables=tables) if include_local_board else None
    return SegmentResult(name=name, match_ids=list(match_ids),
                         team_points=points, match_counts=counts,
                         board=local_board)


def merge_segments(segments: Sequence[SegmentResult]) -> dict[str, Fraction]:
    """合并各分段的局部积分：可加汇总在任意分组下结果相同。"""
    merged: dict[str, Fraction] = {}
    for seg in segments:
        for team, pts in seg.team_points.items():
            merged[team] = merged.get(team, Fraction(0)) + pts
    return merged


def segmented_board(compiled: CompiledProgram,
                     records: Mapping[str, MatchRecord],
                     groups: Sequence[Sequence[str]],
                     *,
                     tables: Mapping[str, Mapping[str, Any]] | None = None,
                     sanction_adjustments: Mapping[str, Any] | None = None,
                     min_matches: int | None = None,
                     group_names: Sequence[str] | None = None) -> tuple[Board, list[SegmentResult]]:
    """按分组分段求值 → 合并局部汇总 → 全局端点计算对手汇总与名次。"""
    segments: list[SegmentResult] = []
    for i, ids in enumerate(groups):
        name = group_names[i] if group_names and i < len(group_names) else f"segment-{i + 1}"
        segments.append(run_segment(compiled, name, ids, records, tables=tables))
    merged_points = merge_segments(segments)
    grouped_ids = [mid for group in groups for mid in group]
    merged_records = {mid: records[mid] for mid in grouped_ids if mid in records}
    board = compute_board(
        compiled, merged_records, tables=tables,
        sanction_adjustments=sanction_adjustments,
        points_override=merged_points, min_matches=min_matches)
    return board, segments


def segment_consistency(compiled: CompiledProgram,
                        records: Mapping[str, MatchRecord],
                        strategies: Sequence[dict[str, Any]],
                        *,
                        tables: Mapping[str, Mapping[str, Any]] | None = None,
                        sanction_adjustments: Mapping[str, Any] | None = None
                        ) -> dict[str, Any]:
    """用多种分段方式编译/执行同一规则，核对榜单指纹一致。"""
    global_board = compute_board(compiled, records, tables=tables,
                                sanction_adjustments=sanction_adjustments)
    global_fp = global_board.fingerprint()
    results = []
    all_consistent = True
    for strat in strategies:
        name = strat["name"]
        groups = strat["groups"]
        board, segments = segmented_board(
            compiled, records, groups, tables=tables,
            sanction_adjustments=sanction_adjustments,
            group_names=[f"{name}:g{i + 1}" for i in range(len(groups))])
        fp = board.fingerprint()
        consistent = fp == global_fp and board.order() == global_board.order()
        all_consistent = all_consistent and consistent
        results.append({
            "name": name,
            "groups": groups,
            "order": board.order(),
            "fingerprint": fp,
            "consistent_with_global": consistent,
            "segment_points": [s.to_dict() for s in segments],
        })
    return {
        "program_fingerprint": compiled.fingerprint,
        "global_order": global_board.order(),
        "global_fingerprint": global_fp,
        "strategies": results,
        "all_consistent": all_consistent,
    }


def naive_local_ranking(compiled: CompiledProgram,
                        records: Mapping[str, MatchRecord],
                        groups: Sequence[Sequence[str]],
                        *, tables: Mapping[str, Mapping[str, Any]] | None = None
                        ) -> list[dict[str, Any]]:
    """复现“每台机器只给自己分组排名”的错误做法，用于对照。"""
    out = []
    for i, ids in enumerate(groups):
        seg = run_segment(compiled, f"local-{i + 1}", ids, records,
                          tables=tables, include_local_board=True)
        assert seg.board is not None
        out.append({
            "segment": f"local-{i + 1}",
            "match_ids": list(ids),
            "naive_order": seg.board.order(),
            "rows": [r.to_dict() for r in seg.board.rows],
        })
    return out


# --------------------------------------------------------------------------- #
# 未完赛情形的枚举分析（完全已知的待定比赛）
# --------------------------------------------------------------------------- #

def enumerate_pending_outcomes(compiled: CompiledProgram,
                               records: Mapping[str, MatchRecord],
                               *, tables: Mapping[str, Mapping[str, Any]] | None = None,
                               sanction_adjustments: Mapping[str, Any] | None = None
                               ) -> dict[str, Any]:
    """对所有参赛双方已知的未完赛比赛枚举胜/平/负，收集可能名次。

    用于 rigorously 回答“哪些名次只因缺少一组数据而待定”。
    """
    pending = [rec for rec in records.values() if not rec.is_complete and rec.home and rec.away]
    outcomes = [("home_win", 3, 0), ("draw", 1, 1), ("away_win", 0, 3)]
    possibilities: list[dict[str, Any]] = []

    def recurse(idx: int, current: dict[str, MatchRecord]) -> None:
        if idx == len(pending):
            board = compute_board(compiled, current, tables=tables,
                                  sanction_adjustments=sanction_adjustments)
            possibilities.append({"order": board.order(),
                                  "ranks": {r.team: r.rank for r in board.rows}})
            return
        rec = pending[idx]
        for label, hs, as_ in outcomes:
            clone = MatchRecord(
                id=rec.id, home=rec.home, away=rec.away,
                home_score=hs, away_score=as_, status="complete",
                revision=rec.revision, provenance=list(rec.provenance))
            current[rec.id] = clone
            recurse(idx + 1, current)
        current[rec.id] = rec

    working = dict(records)
    recurse(0, working)

    rank_sets: dict[str, set[int]] = {}
    for p in possibilities:
        for team, rank in p["ranks"].items():
            if rank is not None:
                rank_sets.setdefault(team, set()).add(rank)
    uncertain = {team: sorted(ranks) for team, ranks in rank_sets.items() if len(ranks) > 1}
    return {
        "pending_match_ids": [r.id for r in pending],
        "outcome_count": len(possibilities),
        "possible_orders": [p["order"] for p in possibilities],
        "possible_ranks": {team: sorted(ranks) for team, ranks in rank_sets.items()},
        "uncertain_teams": uncertain,
        "all_orders_invariant": not uncertain,
    }
