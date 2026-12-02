"""更正榜归因：把名次变化分解到具体比赛事件与具体决胜项。

方法：

1. 按事件流的两个关键跃迁切分——m4 比分更正（S0→S4）与 m5 完赛
   （S4→S5），判罚取消单独做反事实对照；
2. 对每个榜单计算“只用前 k 个比较键”的前缀名次，定位相邻名次
   首次被哪个键分开；
3. 用反事实榜单（回退 m4、去掉 m5 组、恢复 P4 扣分）验证因果。
"""

from __future__ import annotations

from typing import Any

from .engine import Board


def rank_map(board: Board) -> dict[str, int | None]:
    return {row.team: row.rank for row in board.rows}


def order_list(board: Board) -> list[str]:
    return board.order()


def adjacent_key_decisions(board: Board) -> list[dict[str, Any]]:
    """对最终次序中每对相邻球队，找到首次分开它们的比较键。"""
    decisions: list[dict[str, Any]] = []
    order = board.order()
    key_names = board.key_order
    rows_by_team = {row.team: row for row in board.rows}
    for higher, lower in zip(order, order[1:]):
        hr = rows_by_team[higher]
        lr = rows_by_team[lower]
        deciding_key = None
        for stage in board.stages:
            ranks = stage["ranks"]
            if ranks.get(higher) != ranks.get(lower):
                deciding_key = stage["keys"][-1]
                break
        if deciding_key is None:
            deciding_key = key_names[-1]
        decisions.append({
            "higher": higher,
            "lower": lower,
            "deciding_key": deciding_key,
            "higher_value": hr.key_text.get(deciding_key),
            "lower_value": lr.key_text.get(deciding_key),
            "key_chain": key_names,
            "higher_rank": hr.rank,
            "lower_rank": lr.rank,
            "note": (f"{higher} 与 {lower} 在前面的比较项上同值，"
                     f"由 {deciding_key}：{hr.key_text.get(deciding_key)} "
                     f"对 {lr.key_text.get(deciding_key)} 分出先后"),
        })
    return decisions


def team_key_history(board: Board, team: str) -> list[dict[str, Any]]:
    """一支球队在各比较前缀下的名次变化（定位决胜项作用层级）。"""
    history = []
    for stage in board.stages:
        history.append({"keys": stage["keys"], "rank": stage["ranks"].get(team)})
    return history


def build_change_rows(initial: Board,
                      after_correction: Board,
                      final: Board,
                      *,
                      correction_event: dict[str, Any] | None = None,
                      final_event: dict[str, Any] | None = None,
                      revocation: dict[str, Any] | None = None,
                      counterfactuals: dict[str, Board] | None = None
                      ) -> list[dict[str, Any]]:
    """生成每支球队的名次变化与归因条目。"""
    r0, r4, r5 = rank_map(initial), rank_map(after_correction), rank_map(final)
    all_teams = sorted(set(r0) | set(r4) | set(r5))
    final_decisions = adjacent_key_decisions(final)
    stage4_decisions = adjacent_key_decisions(after_correction)
    cf = counterfactuals or {}

    rows: list[dict[str, Any]] = []
    for team in all_teams:
        from_rank = r0.get(team)
        mid_rank = r4.get(team)
        to_rank = r5.get(team)
        movement = ("new" if from_rank is None and to_rank is not None
                    else "removed" if to_rank is None
                    else "up" if (from_rank or 99) > (to_rank or 99)
                    else "down" if (from_rank or 99) < (to_rank or 99)
                    else "unchanged")
        causes: list[dict[str, Any]] = []

        # 跃迁一：m4 比分更正
        m4_changed = from_rank != mid_rank
        if m4_changed or team in ("C", "B", "A"):
            ch = (correction_event or {}).get("changes", {})
            causes.append({
                "stage": "m4_score_correction",
                "match": "m4",
                "event": "score_correction",
                "rank_before": from_rank,
                "rank_after": mid_rank,
                "changed": bool(m4_changed),
                "detail": (correction_event or {}).get(
                    "detail",
                    "m4 比分更正改变该队积分与同组格局"),
                "score_change": ch.get("from") and {"from": ch.get("from"), "to": ch.get("to")},
            })

        # 跃迁二：m5 完赛（补齐一组对手数据）
        m5_changed = mid_rank != to_rank
        if m5_changed or team == "E" or (final_event and team in final_event.get("raw", [])):
            causes.append({
                "stage": "m5_final",
                "match": "m5",
                "event": "final",
                "rank_before": mid_rank,
                "rank_after": to_rank,
                "changed": bool(m5_changed),
                "detail": (final_event or {}).get(
                    "detail", "m5 完赛补齐 D/E 这一组对手数据"),
            })

        # 判罚取消的反事实影响
        if revocation and team == revocation.get("team"):
            without = cf.get("keep_p4_sanction")
            cf_rank = without.rank_of(team) if without is not None else None
            causes.append({
                "stage": "discipline_revoked",
                "match": revocation.get("match_id"),
                "event": "discipline_revoked",
                "fact_id": (revocation.get("changes") or {}).get("fact_id"),
                "delta": (revocation.get("changes") or {}).get("delta"),
                "rank_after_revocation": to_rank,
                "rank_if_sanction_kept": cf_rank,
                "changed": cf_rank != to_rank if cf_rank is not None else False,
                "detail": revocation.get("detail"),
            })

        # 决胜项归因：收集最终榜与更正中间榜中涉及该队的相邻决策
        tiebreak_causes: list[dict[str, Any]] = []
        for stage_label, decisions, board in (
                ("after_m4_correction", stage4_decisions, after_correction),
                ("final", final_decisions, final)):
            for dec in decisions:
                if team in (dec["higher"], dec["lower"]):
                    tiebreak_causes.append({
                        "stage": stage_label,
                        "key": dec["deciding_key"],
                        "role": "higher" if team == dec["higher"] else "lower",
                        "opponent": dec["lower"] if team == dec["higher"] else dec["higher"],
                        "team_value": _row_value(board, team, dec["deciding_key"]),
                        "decision": dec["note"],
                    })

        rows.append({
            "team": team,
            "issued_rank": from_rank,
            "correction_stage_rank": mid_rank,
            "final_rank": to_rank,
            "movement": movement,
            "position_delta": (from_rank - to_rank) if (from_rank is not None and to_rank is not None) else None,
            "match_causes": [c for c in causes if c["stage"] in
                             ("m4_score_correction", "m5_final")],
            "sanction_causes": [c for c in causes if c["stage"] == "discipline_revoked"],
            "tiebreak_causes": tiebreak_causes,
            "key_history_final": team_key_history(final, team),
        })
    # 按最终名次排序（未定在最后）
    rows.sort(key=lambda r: (r["final_rank"] is None, r["final_rank"] or 999, r["team"]))
    return rows


def _row_value(board: Board, team: str, key: str) -> str | None:
    for row in board.rows:
        if row.team == team:
            return row.key_text.get(key)
    return None


def counterfactual_boards(compiled, scenario, replay) -> dict[str, Board]:
    """构造三条反事实榜单，供因果归因与报告对照。"""
    import copy
    from .engine import compute_board
    from .records import MatchRecord

    final_records = replay.records
    tables = {"fair_play": replay.fair_play}
    out: dict[str, Board] = {}

    # 1) 回退 m4 更正：m4 恢复原始比分 0:1（B 0-C 1），其余事件结果保留
    recs = copy.deepcopy(final_records)
    m4 = recs["m4"]
    original = next(row for row in scenario["matches"] if row[0] == "m4")
    m4.home_score, m4.away_score = int(original[3]), int(original[4])
    out["revert_m4_to_original"] = compute_board(
        compiled, recs, tables=tables,
        sanction_adjustments=replay.sanction_adjustments())

    # 2) 去掉 m5 组：只保留 m1..m4（更正后），即“少一组对手数据”的封闭视图
    recs2 = copy.deepcopy(final_records)
    recs2.pop("m5", None)
    out["missing_m5_group"] = compute_board(
        compiled, recs2, tables=tables,
        sanction_adjustments=replay.sanction_adjustments())

    # 3) 判罚不取消：P4 继续有效（C -1）
    recs3 = copy.deepcopy(final_records)
    sanctions_kept = dict(replay.sanction_adjustments())
    for fact in replay.facts.values():
        if fact.revoked:
            sanctions_kept[fact.team] = sanctions_kept.get(fact.team, 0) + fact.delta
    out["keep_p4_sanction"] = compute_board(
        compiled, recs3, tables=tables, sanction_adjustments=sanctions_kept)

    return out
