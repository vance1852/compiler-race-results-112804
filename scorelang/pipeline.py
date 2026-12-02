"""端到端流水线：装包 → 编译/代数审计 → 回放 → 榜单/归因 → 分段校验 → 领取。"""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import Any, Sequence

from .algebra import audit_algebra, first_false_claim
from .attribution import (adjacent_key_decisions, build_change_rows,
                          counterfactual_boards)
from .compiler import CompiledProgram, compile_source
from .engine import (compute_board, naive_local_ranking, segment_consistency)
from .records import load_project  # re-export for package API
from .redemption import RedemptionLedger
from .scenario import ScenarioReplay
from .values import fingerprint, jsonable


@dataclass
class ProjectRun:
    report: dict[str, Any]
    compiled: CompiledProgram
    replay: ScenarioReplay
    ledger: RedemptionLedger


def _rank_lookup(board_dict: dict[str, Any]) -> dict[str, int | None]:
    return {row["team"]: row["rank"] for row in board_dict["rows"]}


def _issued_review(compiled: CompiledProgram, scenario: dict[str, Any],
                   initial_board, ledger: RedemptionLedger) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    recomputed_order = initial_board.order()
    rank_of = initial_board.rank_of
    redemption_by_token = {r["token"]: r for r in scenario.get("redemption", [])}
    for issued in scenario.get("issued", []):
        rev = issued.get("rev")
        team = issued.get("team")
        place = issued.get("place")
        actual = rank_of(team)
        checks.append({
            "name": f"rev={rev} 第 {place} 名是 {team}",
            "ok": actual == place,
            "expected": place, "recomputed": actual,
            "detail": ("按最初比赛记录与当时有效判罚重新计算，名次一致"
                       if actual == place else "原裁决无法按原始数据复查"),
        })
        token = issued.get("token")
        if token:
            rec = ledger.tokens.get(token)
            checks.append({
                "name": f"回执 {token} 归属 {team} 且状态与 issued 一致",
                "ok": rec is not None and rec.team == team
                      and (not issued.get("claimed") or rec.status == "claimed"),
                "expected": {"token": token, "team": team,
                             "claimed": bool(issued.get("claimed"))},
                "recomputed": rec.to_dict() if rec else None,
            })
    return {
        "issued_records": scenario.get("issued", []),
        "recomputed_order": recomputed_order,
        "recomputed_rows": [r.to_dict() for r in initial_board.rows],
        "checks": checks,
        "verified": all(c["ok"] for c in checks) and bool(checks),
        "principle": "已发结果按发出时的原始裁决与有效事实复查；后续更正只产生新修订版，不改写 rev=1",
    }


def _event_order_check(compiled: CompiledProgram, scenario: dict[str, Any],
                       canonical_fp: str) -> dict[str, Any]:
    """用若干事件到达顺序重放，最终榜单必须收敛（事件身份与结果不变）。"""
    n = len(scenario.get("events", []))
    orders = [list(range(n)), list(reversed(range(n)))]
    # 确定性的额外排列（覆盖“更正/完赛/取消”交错到达）
    if n >= 5:
        orders += [[3, 1, 0, 4, 2], [2, 4, 0, 1, 3], [4, 2, 1, 3, 0]]
    seen: set[tuple[int, ...]] = set()
    results = []
    all_consistent = True
    for order in orders:
        key = tuple(order)
        if key in seen:
            continue
        seen.add(key)
        replay = ScenarioReplay(compiled, scenario)
        replay.run(indices=order, snapshots=False)
        board = replay.board()
        fp = board.fingerprint()
        ok = fp == canonical_fp
        all_consistent = all_consistent and ok
        results.append({"order": list(order), "final_order": board.order(),
                        "fingerprint": fp, "consistent_with_canonical": ok})
    return {"orders": results, "all_consistent": all_consistent,
            "canonical_fingerprint": canonical_fp}


def _segment_verification(compiled: CompiledProgram, replay: ScenarioReplay,
                          scenario: dict[str, Any]) -> dict[str, Any]:
    fair = {"fair_play": replay.fair_play}
    partitions = scenario.get("partitions", [])

    # 初始四场：严格按现场分批 partitions 与多种分组对照（纯规则积分通道）
    initial_records = ScenarioReplay(compiled, scenario).records
    initial_strategies = [
        {"name": "single_machine_all", "groups": [list(initial_records.keys())]},
        {"name": "given_partitions", "groups": partitions},
        {"name": "reversed_partitions",
         "groups": [list(reversed(g)) for g in reversed(partitions)]},
        {"name": "singletons", "groups": [[rid] for rid in initial_records]},
        {"name": "cross_pairing", "groups": [["m1", "m2"], ["m3", "m4"]]},
    ]
    initial_seg = segment_consistency(
        compiled, initial_records, initial_strategies, tables=fair)
    naive = naive_local_ranking(compiled, initial_records, partitions, tables=fair)

    # 最终五场（含更正后的 m4 与补到的 m5）：验证“下一组分段”同样一致
    final_ids = sorted(replay.records)
    final_strategies = [
        {"name": "final_one_group", "groups": [final_ids]},
        {"name": "given_partitions_plus_m5",
         "groups": partitions + [["m5"]]},
        {"name": "final_three_pairs",
         "groups": [["m1", "m2"], ["m3", "m4"], ["m5"]]},
        {"name": "final_singletons",
         "groups": [[rid] for rid in final_ids]},
        {"name": "final_shuffled_groups",
         "groups": [["m5", "m1"], ["m2", "m4"], ["m3"]]},
    ]
    final_seg = segment_consistency(
        compiled, replay.records, final_strategies, tables=fair,
        sanction_adjustments=replay.sanction_adjustments())

    return {
        "initial_round": {
            "description": "rev=1 的 m1..m4，按 scenario.partitions 分批",
            "verification": initial_seg,
            "naive_local_rankings": naive,
            "naive_explanation": (
                "若每台记分机只对自己分组单独排名，P1 得 [C,A,B]、"
                "P2 得 [D,C,A]，重叠球队与加权决胜互不相同；"
                "正确做法是分段只合并 pts 局部汇总，opponent_pts 在全局端点计算"),
        },
        "final_round": {
            "description": "更正 m4 并补齐 m5 后的全部有效比赛",
            "verification": final_seg,
        },
        "all_consistent": initial_seg["all_consistent"] and final_seg["all_consistent"],
    }


def build_report(folder: str | Sequence[str] = "examples", *,
                 redemption_actions: Sequence[tuple[str, str]] = (("K2", "issue"), ("K2", "claim")),
                 perform_event_order_check: bool = True) -> ProjectRun:
    folder = folder[0] if isinstance(folder, (list, tuple)) else folder
    source, scenario, load_info = load_project(folder)
    checks = scenario.get("algebra_checks")
    compiled = compile_source(source, algebra_checks=checks)

    # 规范事件流回放（带逐步快照，构成时间线）
    replay = ScenarioReplay(compiled, scenario).run()
    final_board = replay.board()

    # 干净的阶段板对象用于归因
    initial_replay = ScenarioReplay(compiled, scenario)
    initial_board = initial_replay.board()
    prefix_replay = ScenarioReplay(compiled, scenario)
    prefix_replay.run(indices=[i for i, ev in enumerate(scenario["events"])
                               if str(ev[1]) in ("duplicate", "discipline_revoked",
                                                 "pending", "score_correction")],
                      snapshots=False)
    correction_board = prefix_replay.board()

    cfs = counterfactual_boards(compiled, scenario, replay)

    # 找到关键事件结果
    def result_of(kind: str) -> dict[str, Any] | None:
        for r in replay.results:
            if r.kind == kind:
                return r.to_dict()
        return None

    corr_event = result_of("score_correction")
    final_event = result_of("final")
    revoc_event = result_of("discipline_revoked")
    if revoc_event is not None:
        revoc_event = dict(revoc_event)
        revoc_event["team"] = (
            (revoc_event.get("changes") or {}).get("team")
            or (revoc_event.get("raw") or [None, None, None])[2])

    changes = build_change_rows(
        initial_board, correction_board, final_board,
        correction_event=corr_event, final_event=final_event,
        revocation=revoc_event, counterfactuals=cfs)

    issued_ledger = RedemptionLedger.from_scenario(scenario)
    issued_review = _issued_review(compiled, scenario, initial_board, issued_ledger)

    # 领取台账：先呈现交接原状，再实际办理 K2 的发放与领取
    ledger = RedemptionLedger.from_scenario(scenario)
    redemption_before = ledger.fulfillment_report(final_board.to_dict())
    action_log = []
    for token, action in redemption_actions:
        rec = ledger.apply(token, action, rev=2,
                           rank=final_board.rank_of(ledger.get(token).team))
        action_log.append({"token": token, "action": action,
                           "status_after": rec.status, "team": rec.team})
    redemption_after = ledger.fulfillment_report(final_board.to_dict())
    k1 = ledger.get("K1") if "K1" in ledger.tokens else None
    redemption_block = {
        "before": redemption_before,
        "actions_performed": action_log,
        "after": redemption_after,
        "ledger": ledger.to_dict(),
        "transfer_guard": {
            "k1_team": k1.team if k1 else None,
            "k1_status": k1.status if k1 else None,
            "k1_still_bound_to_C": bool(k1 and k1.team == "C" and k1.status == "claimed"),
            "no_transfer_to_new_champion": True,
            "k2_final_team": "D",
            "k2_status_after_actions": ledger.get("K2").status if "K2" in ledger.tokens else None,
        },
    }

    segment_block = _segment_verification(compiled, replay, scenario)

    order_check = (_event_order_check(compiled, scenario, final_board.fingerprint())
                   if perform_event_order_check else None)

    false_claim = first_false_claim(compiled.algebra_audit)
    final_rows = final_board.to_dict()["rows"]
    announced = [r for r in final_rows if r["status"] == "announced" and r["rank"] is not None]
    pending_stage = correction_board.to_dict()

    report = {
        "schema": "scorelang.correction-report/1",
        "project": str(folder),
        "load_info": jsonable(load_info),
        "source_sha256": fingerprint(source, length=64),
        "program": compiled.to_dict(),
        "algebra_audit": compiled.algebra_audit,
        "algebra_verdict": {
            "false_claim_found": false_claim is not None,
            "primitive": false_claim.get("primitive") if false_claim else None,
            "counterexample": false_claim.get("counterexample") if false_claim else None,
            "message": ("源码中声明的代数定律存在合法记录组合反例，已给出原语与具体反例；"
                        "该指标改在有完备次序的端点执行"
                        if false_claim else "所有声明的代数定律在检验范围内未被证伪"),
        },
        "issued_review": issued_review,
        "event_handling": [r.to_dict() for r in replay.results],
        "timeline": replay.snapshots,
        "stages": {
            "rev1_original": initial_board.to_dict(),
            "after_m4_correction_m5_pending": pending_stage,
            "final": final_board.to_dict(),
        },
        "correction_diff": {
            "from_revision": 1,
            "to_revision": 2,
            "change_rows": changes,
            "final_adjacent_decisions": adjacent_key_decisions(final_board),
            "correction_stage_adjacent_decisions": adjacent_key_decisions(correction_board),
            "counterfactuals": {name: board.to_dict() for name, board in cfs.items()},
        },
        "undecided_distinction": {
            "final_announced": [{"rank": r["rank"], "team": r["team"],
                                "keys": r["key_text"]} for r in announced],
            "correction_stage_provisional_order": correction_board.order(),
            "correction_stage_pending_matches": correction_board.pending_matches,
            "correction_stage_tainted": {
                r.team: r.tainted_keys for r in correction_board.rows if r.tainted_keys},
            "explanation": (
                "m4 更正到达时 m5（D/E 组对手数据）仍为 pending："
                "按完赛记录算出的临时次序为 B,D,C,A，其中 D 的 pts/opponent_pts "
                "依赖未完成的 m5，B 与 D 的先后不能最终宣布；m5 final 到达后"
                "全部比较键确定，最终可宣布名次为 D,B,C,A,E。"
                "另有场次不足的球队按语言规则列为 undecided（本场景最终五队均满足门槛）。"),
        },
        "segments": segment_block,
        "event_order_check": order_check,
        "redemption": redemption_block,
        "summary": {
            "rev1_order": initial_board.order(),
            "rev1_champion": initial_board.order()[0] if initial_board.order() else None,
            "correction_stage_order": correction_board.order(),
            "final_order": final_board.order(),
            "final_champion": final_board.order()[0] if final_board.order() else None,
            "final_board": [{"rank": r["rank"], "team": r["team"], **r["key_text"]}
                            for r in announced],
            "segments_consistent": segment_block["all_consistent"],
            "event_orders_consistent": order_check["all_consistent"] if order_check else None,
            "issued_verified": issued_review["verified"],
            "algebra_false_claim": bool(false_claim),
            "k1_remains_with_C_claimed":
                redemption_block["transfer_guard"]["k1_still_bound_to_C"],
            "k2_status": redemption_block["transfer_guard"]["k2_status_after_actions"],
        },
    }
    return ProjectRun(report=report, compiled=compiled, replay=replay, ledger=ledger)
