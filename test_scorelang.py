"""scorelang 端到端与单元测试。

运行：``python3 -m unittest -v``（会同时运行 test_bundle.py 的交接指纹测试）。
所有断言围绕 examples/ 合成场景的确定数值，以及语言本身的代数/分段语义。
"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from scorelang import (RedemptionError, compile_source, parse_source)
from scorelang.algebra import (associativity_witness,
                                 evaluate_ordered_fold,
                                 find_commutativity_counterexample,
                                 find_associativity_counterexample)
from scorelang.attribution import adjacent_key_decisions
from scorelang.cli import main as cli_main
from scorelang.engine import (compute_board, enumerate_pending_outcomes,
                               naive_local_ranking, segment_consistency,
                               segmented_board)
from scorelang.records import (MatchRecord, ScenarioError, load_project,
                                validate_row_against_decl)
from scorelang.redemption import RedemptionLedger
from scorelang.scenario import ScenarioReplay
from scorelang.values import jsonable

ROOT = Path(__file__).resolve().parent
EXAMPLES = ROOT / "examples"
SOURCE = (EXAMPLES / "source.txt").read_text(encoding="utf-8")
SCENARIO = json.loads((EXAMPLES / "scenario.json").read_text(encoding="utf-8"))
CHECKS = SCENARIO["algebra_checks"]


def compiled_example(checks=CHECKS):
    return compile_source(SOURCE, algebra_checks=checks)


def initial_replay(compiled=None):
    return ScenarioReplay(compiled or compiled_example(), SCENARIO)


def final_replay(compiled=None):
    return initial_replay(compiled).run()


class DSLParserTests(unittest.TestCase):
    def test_parse_example_source_statements(self):
        program = parse_source(SOURCE)
        kinds = [type(s).__name__ for s in program.statements]
        # source.txt 行序：score pts / rank / fold momentum / publish
        self.assertEqual(kinds, ["AggDecl", "RankDecl", "AggDecl", "PublishDecl"])
        agg_decls = program.aggregates()
        pts, momentum = agg_decls[0], agg_decls[1]
        self.assertEqual(pts.name, "pts")
        self.assertEqual(pts.kind, "score")
        self.assertEqual(momentum.name, "momentum")
        self.assertEqual(momentum.kind, "fold")
        self.assertEqual(momentum.claims, ("associative",))
        self.assertEqual([k.name for k in program.rank().keys],
                         ["pts", "opponent_pts", "fair_play"])
        self.assertTrue(program.publish().complete_only)

    def test_typed_record_declarations(self):
        text = """
record Match(id: str, home: team, away: team, home_score: int, away_score: int)
record Book { token: str, team: team, claimed: bool }
score pts = sum(win ? 3 : draw ? 1 : 0)
rank by pts
publish only complete matches
"""
        program = parse_source(text)
        records = program.records()
        self.assertEqual([r.name for r in records], ["Match", "Book"])
        self.assertEqual([f.type_name for f in records[0].fields],
                         ["str", "team", "team", "int", "int"])
        self.assertEqual(records[1].fields[2].name, "claimed")
        self.assertEqual(records[1].fields[2].type_name, "bool")

    def test_parse_error_has_coordinates(self):
        with self.assertRaises(Exception) as ctx:
            parse_source("rank by pts then !!!\n")
        self.assertIn("第 1 行", str(ctx.exception))

    def test_score_expression_vectors_from_team_view(self):
        from scorelang.dsl import eval_expr
        from scorelang.engine import record_team_env
        program = parse_source(SOURCE)
        pts_decl = program.aggregates()[0]
        inner = pts_decl.expr.args[0]

        def points(home, away, team):
            rec = MatchRecord("t", "H", "A", home, away, status="complete")
            return eval_expr(inner, record_team_env(rec, team))

        self.assertEqual(points(1, 0, "H"), 3)   # 主队胜
        self.assertEqual(points(0, 1, "A"), 3)   # 客队胜
        self.assertEqual(points(1, 1, "H"), 1)   # 平
        self.assertEqual(points(0, 0, "A"), 1)
        self.assertEqual(points(0, 1, "H"), 0)   # 主队负


class AlgebraAuditTests(unittest.TestCase):
    def test_supplied_checks_disprove_associative_claim(self):
        compiled = compiled_example()
        audit = compiled.algebra_audit[0]
        claim = audit["claims"][0]
        self.assertEqual(claim["law"], "associative")
        self.assertFalse(claim["holds"])
        ce = claim["counterexample"]
        self.assertEqual(ce["args"], ["1", "0", "3"])
        self.assertEqual(ce["left"], "7/4")
        self.assertEqual(ce["right"], "5/4")
        self.assertIn("(prior + result) / 2", ce["primitive"])
        # 两条场景供给三元组都是反例
        self.assertTrue(all(not w["equal"] for w in claim["supplied_checks"]))

    def test_search_finds_minimal_counterexample(self):
        program = parse_source("fold m = (prior + result) / 2 associative")
        agg = program.aggregates()[0]
        wit = find_associativity_counterexample(agg.expr)
        self.assertIsNotNone(wit)
        self.assertFalse(wit.equal)
        self.assertEqual(wit.args, ["0", "0", "1"])
        self.assertEqual(wit.left, "1/2")
        self.assertEqual(wit.right, "1/4")

    def test_averaging_is_commutative(self):
        program = parse_source("fold m = (prior + result) / 2 commutative")
        agg = program.aggregates()[0]
        w = associativity_witness(agg.expr, 3, 5, 2)  # 仅复用求值器
        self.assertIsNotNone(w)
        cw = find_commutativity_counterexample(agg.expr)
        self.assertIsNone(cw)  # 平均原语确实满足交换律

    def test_false_commutative_claim_gets_primitive_and_counterexample(self):
        # 任务要求：声称可交换但存在合法组合证伪时，给出原语与具体反例。
        program = parse_source("fold diff = prior - result commutative")
        agg = program.aggregates()[0]
        audit = compile_source(
            "fold diff = prior - result commutative").algebra_audit[0]
        claim = audit["claims"][0]
        self.assertFalse(claim["holds"])
        ce = claim["counterexample"]
        self.assertEqual(claim["primitive"], "diff.step = (prior - result)")
        self.assertEqual(ce["primitive"], "(prior - result)")
        self.assertNotEqual(ce["left"], ce["right"])
        # 具体反例 f(0,1) = -1 而 f(1,0) = 1
        self.assertEqual(ce["args"], ["0", "1"])
        self.assertEqual(ce["left"], "-1")
        self.assertEqual(ce["right"], "1")


class CompilerClassificationTests(unittest.TestCase):
    def test_segment_safety_classification(self):
        compiled = compiled_example()
        pts = compiled.aggregate("pts")
        momentum = compiled.aggregate("momentum")
        self.assertTrue(pts.segment_safe)
        self.assertEqual(pts.merge_kind, "sum")
        self.assertEqual(pts.merge_op, "+")
        self.assertFalse(momentum.segment_safe)
        self.assertEqual(momentum.merge_kind, "ordered_fold")
        self.assertTrue(momentum.algebra["claims"][0]["holds"] is False)

        roles = {k.name: k.role for k in compiled.rank_plan.keys}
        self.assertEqual(roles["pts"], "aggregate")
        self.assertEqual(roles["opponent_pts"], "opponent_summary")
        self.assertEqual(roles["fair_play"], "external_table")
        opp = next(k for k in compiled.rank_plan.keys if k.name == "opponent_pts")
        self.assertTrue(opp.needs_global_endpoint)

    def test_fingerprint_stable(self):
        self.assertEqual(compiled_example().fingerprint,
                         compiled_example().fingerprint)


class BoardSemanticsTests(unittest.TestCase):
    def test_rev1_board_reproduces_issued_first_place(self):
        replay = initial_replay()
        board = replay.board()
        self.assertEqual(board.order(), ["C", "D", "A", "B"])
        self.assertEqual(board.rank_of("C"), 1)
        c_row = next(r for r in board.rows if r.team == "C")
        # 当时 P4(-1) 仍有效：C 比赛积分 6，含判罚后有效 pts=5
        self.assertEqual(c_row.key_text["pts"], "5")
        self.assertEqual(c_row.key_text["opponent_pts"], "3")

    def test_final_board_exact_values(self):
        replay = final_replay()
        board = replay.board()
        self.assertEqual(board.order(), ["D", "B", "C", "A", "E"])
        expected = {
            "D": (1, "3", "9", "2"),
            "B": (2, "3", "6", "3"),
            "C": (3, "3", "6", "1"),
            "A": (4, "3", "6", "0"),
            "E": (5, "3", "3", "0"),
        }
        for row in board.rows:
            rank, pts, opp, fp = expected[row.team]
            self.assertEqual(row.rank, rank, row.team)
            self.assertEqual(row.key_text["pts"], pts, row.team)
            self.assertEqual(row.key_text["opponent_pts"], opp, row.team)
            self.assertEqual(row.key_text["fair_play"], fp, row.team)
        self.assertTrue(board.complete)
        self.assertFalse(board.provisional)

    def test_correction_stage_is_provisional_with_taint(self):
        replay = initial_replay()
        replay.run(indices=[0, 1, 2, 3], snapshots=False)  # 到 m4 更正为止
        board = replay.board()
        self.assertEqual(board.order(), ["B", "D", "C", "A"])
        self.assertTrue(board.provisional)
        self.assertEqual(board.pending_matches, ["m5"])
        tainted = {r.team: r.tainted_keys for r in board.rows if r.tainted_keys}
        self.assertIn("m5", tainted["D"]["pts"])
        self.assertIn("m5", tainted["D"]["opponent_pts"])
        self.assertIn("m5", tainted["C"]["opponent_pts"])
        self.assertIn("m5", tainted["A"]["opponent_pts"])
        # B 的两条比较链都不依赖 m5
        b = next(r for r in board.rows if r.team == "B")
        self.assertEqual(b.tainted_keys, {})

    def test_min_matches_declaration_makes_late_team_undecided(self):
        source = SOURCE + "\nrequire matches >= 2\n"
        compiled = compile_source(source, algebra_checks=CHECKS)
        self.assertEqual(compiled.publish["min_matches"], 2)
        replay = final_replay(compiled)
        board = replay.board()
        ranks = {r.team: r.rank for r in board.rows}
        self.assertIsNone(ranks["E"])  # E 只有 m5 一场
        e_row = next(r for r in board.rows if r.team == "E")
        self.assertEqual(e_row.status, "undecided")
        self.assertIn("少于规则要求", e_row.reasons[0])
        self.assertEqual(board.order(), ["D", "B", "C", "A"])

    def test_pending_outcome_enumeration_detects_uncertain_ranks(self):
        compiled = compiled_example()
        records = {
            "m1": MatchRecord("m1", "A", "B", 1, 0, status="complete"),
            "m2": MatchRecord("m2", "A", "C", None, None, status="pending"),
        }
        result = enumerate_pending_outcomes(compiled, records)
        self.assertEqual(result["outcome_count"], 3)
        self.assertIn("B", result["uncertain_teams"])
        self.assertIn("C", result["uncertain_teams"])
        self.assertFalse(result["all_orders_invariant"])


class SegmentationTests(unittest.TestCase):
    def test_given_partitions_match_global_initial(self):
        compiled = compiled_example()
        replay = initial_replay(compiled)
        strategies = [
            {"name": "global", "groups": [list(replay.records)]},
            {"name": "given", "groups": SCENARIO["partitions"]},
            {"name": "singletons", "groups": [[m] for m in replay.records]},
        ]
        result = segment_consistency(compiled, replay.records, strategies,
                                    tables={"fair_play": SCENARIO["fair_play"]})
        self.assertTrue(result["all_consistent"])
        self.assertEqual(result["global_order"], ["C", "D", "A", "B"])
        for strat in result["strategies"]:
            self.assertTrue(strat["consistent_with_global"], strat["name"])

    def test_final_round_all_segmentations_agree(self):
        compiled = compiled_example()
        replay = final_replay(compiled)
        ids = sorted(replay.records)
        strategies = [
            {"name": "one", "groups": [ids]},
            {"name": "given_plus_m5", "groups": SCENARIO["partitions"] + [["m5"]]},
            {"name": "pairs", "groups": [["m1", "m2"], ["m3", "m4"], ["m5"]]},
            {"name": "singletons", "groups": [[m] for m in ids]},
            {"name": "weird", "groups": [["m5", "m1"], ["m2", "m4"], ["m3"]]},
        ]
        result = segment_consistency(
            compiled, replay.records, strategies,
            tables={"fair_play": SCENARIO["fair_play"]},
            sanction_adjustments=replay.sanction_adjustments())
        self.assertTrue(result["all_consistent"])
        self.assertEqual(result["global_order"], ["D", "B", "C", "A", "E"])

    def test_naive_local_rankings_disagree(self):
        compiled = compiled_example()
        replay = initial_replay(compiled)
        naive = naive_local_ranking(
            compiled, replay.records, SCENARIO["partitions"],
            tables={"fair_play": SCENARIO["fair_play"]})
        self.assertEqual(naive[0]["naive_order"], ["C", "A", "B"])
        self.assertEqual(naive[1]["naive_order"], ["D", "C", "A"])

    def test_segment_merge_is_additive(self):
        compiled = compiled_example()
        replay = initial_replay(compiled)
        board, segments = segmented_board(
            compiled, replay.records, SCENARIO["partitions"],
            tables={"fair_play": SCENARIO["fair_play"]})
        from scorelang.engine import merge_segments, all_team_match_points
        merged = merge_segments(segments)
        global_pts = all_team_match_points(compiled, replay.records)
        self.assertEqual(merged, global_pts)
        self.assertEqual(board.order(), ["C", "D", "A", "B"])


class EventReplayTests(unittest.TestCase):
    def test_duplicate_is_idempotent(self):
        replay = final_replay()
        dup = replay.results[0]
        self.assertEqual(dup.kind, "duplicate")
        self.assertEqual(dup.action, "ignored_duplicate")
        self.assertEqual(replay.records["m2"].home_score, 1)
        self.assertEqual(replay.duplicate_count, 1)

    def test_revocation_must_match_original_fact(self):
        replay = final_replay()
        rev = next(r for r in replay.results if r.kind == "discipline_revoked")
        self.assertTrue(rev.ok)
        self.assertEqual(rev.changes["fact_id"], "P4")
        self.assertTrue(replay.facts["P4"].revoked)

        bad = json.loads(json.dumps(SCENARIO))
        bad["discipline"] = []  # 原始扣分事实缺失
        with self.assertRaisesRegex(ScenarioError, "核对"):
            ScenarioReplay(compiled_example(), bad).run(snapshots=False)

    def test_correction_and_final_reconcile(self):
        replay = final_replay()
        m4 = replay.records["m4"]
        self.assertEqual((m4.home_score, m4.away_score), (1, 0))
        self.assertEqual(m4.revision, 1)
        self.assertTrue(any(p["kind"] == "score_correction" for p in m4.provenance))
        m5 = replay.records["m5"]
        self.assertTrue(m5.is_complete)
        self.assertEqual((m5.home, m5.away, m5.home_score, m5.away_score),
                         ("D", "E", 0, 1))
        self.assertTrue(any(p.get("reconciled_pending") for p in m5.provenance))

    def test_event_order_permutation_converges(self):
        from scorelang.pipeline import _event_order_check
        replay = final_replay()
        check = _event_order_check(compiled_example(), SCENARIO,
                                   replay.board().fingerprint())
        self.assertTrue(check["all_consistent"])
        self.assertGreaterEqual(len(check["orders"]), 4)


class AttributionTests(unittest.TestCase):
    def test_change_rows_and_decisions(self):
        run = build_report_safe()
        report = run.report
        changes = {c["team"]: c for c in report["correction_diff"]["change_rows"]}
        self.assertEqual((changes["C"]["issued_rank"], changes["C"]["final_rank"]), (1, 3))
        self.assertEqual((changes["D"]["issued_rank"], changes["D"]["final_rank"]), (2, 1))
        self.assertEqual((changes["B"]["issued_rank"], changes["B"]["final_rank"]), (4, 2))
        self.assertEqual((changes["A"]["issued_rank"], changes["A"]["final_rank"]), (3, 4))
        self.assertIsNone(changes["E"]["issued_rank"])
        self.assertEqual(changes["E"]["final_rank"], 5)

        c_matches = {(c["match"], c["event"]) for c in changes["C"]["match_causes"]}
        self.assertIn(("m4", "score_correction"), c_matches)
        d_matches = {(c["match"], c["event"]) for c in changes["D"]["match_causes"]}
        self.assertIn(("m5", "final"), d_matches)

        # 最终榜相邻名次的决胜项：D>B 由 opponent_pts；B>C、C>A 由 fair_play
        decisions = {(d["higher"], d["lower"]): d["deciding_key"]
                     for d in report["correction_diff"]["final_adjacent_decisions"]}
        self.assertEqual(decisions[("D", "B")], "opponent_pts")
        self.assertEqual(decisions[("B", "C")], "fair_play")
        self.assertEqual(decisions[("C", "A")], "fair_play")
        self.assertEqual(decisions[("A", "E")], "opponent_pts")

        # 判罚取消的反事实：若 P4 不取消，C 最终第 5
        c_sanction = changes["C"]["sanction_causes"][0]
        self.assertTrue(c_sanction["changed"])
        self.assertEqual(c_sanction["rank_if_sanction_kept"], 5)

        # 反事实榜单
        cfs = report["correction_diff"]["counterfactuals"]
        self.assertEqual(cfs["missing_m5_group"]["order"], ["B", "D", "C", "A"])
        self.assertEqual(cfs["keep_p4_sanction"]["order"], ["D", "A", "B", "E", "C"])

    def test_adjacent_decisions_helper(self):
        replay = final_replay()
        decisions = adjacent_key_decisions(replay.board())
        self.assertEqual(decisions[0]["deciding_key"], "opponent_pts")


class RedemptionTests(unittest.TestCase):
    def test_ledger_reconciles_issued_and_rules(self):
        ledger = RedemptionLedger.from_scenario(SCENARIO)
        k1 = ledger.get("K1")
        self.assertEqual((k1.team, k1.status), ("C", "claimed"))
        self.assertEqual(ledger.get("K2").status, "unissued")

        # 重复领取幂等
        ledger.claim("K1")
        self.assertEqual(ledger.get("K1").status, "claimed")
        self.assertTrue(any(h["action"] == "claim_resend" for h in ledger.get("K1").history))

        # K2 正常发放领取（独立名次 D 是最终冠军）
        ledger.issue("K2", team="D", rev=2, rank=1)
        ledger.claim("K2", rev=2, rank=1)
        self.assertEqual(ledger.get("K2").status, "claimed")

        # 不能把 K2 发给别的队
        with self.assertRaises(RedemptionError):
            RedemptionLedger.from_scenario(SCENARIO).issue("K2", team="C")
        # 未知令牌
        with self.assertRaises(RedemptionError):
            ledger.claim("K9")
        # 已领取令牌不能再发放
        with self.assertRaises(RedemptionError):
            ledger.issue("K1")

        report = ledger.fulfillment_report(
            {"rows": [{"team": "D", "rank": 1}, {"team": "C", "rank": 3}]})
        k1_item = next(t for t in report["tokens"] if t["token"] == "K1")
        self.assertEqual(k1_item["disposition"], "honored_historical_claim")
        self.assertIn("不把该领取转给其他球队", k1_item["note"])
        self.assertTrue(any("不重写历史领取记录" in p for p in report["policy"]))


class PipelineAndCLITests(unittest.TestCase):
    def test_build_report_end_to_end_and_jsonable(self):
        run = build_report_safe()
        report = run.report
        s = report["summary"]
        self.assertEqual(s["rev1_order"], ["C", "D", "A", "B"])
        self.assertEqual(s["final_order"], ["D", "B", "C", "A", "E"])
        self.assertEqual(s["final_champion"], "D")
        self.assertTrue(s["issued_verified"])
        self.assertTrue(s["segments_consistent"])
        self.assertTrue(s["event_orders_consistent"])
        self.assertTrue(s["algebra_false_claim"])
        self.assertTrue(s["k1_remains_with_C_claimed"])
        self.assertEqual(s["k2_status"], "claimed")  # 默认演示办理了 K2
        # 整个报告必须可严格 JSON 序列化
        json.dumps(jsonable(report), ensure_ascii=False)

    def test_build_report_without_redemption_actions(self):
        from scorelang.pipeline import build_report
        run = build_report(str(EXAMPLES), redemption_actions=())
        self.assertEqual(run.ledger.get("K2").status, "unissued")
        self.assertEqual(run.ledger.get("K1").status, "claimed")
        guard = run.report["redemption"]["transfer_guard"]
        self.assertTrue(guard["k1_still_bound_to_C"])
        self.assertEqual(guard["k2_status_after_actions"], "unissued")

    def test_load_project_verifies_fingerprint(self):
        source, scenario, info = load_project(EXAMPLES)
        self.assertTrue(info["fingerprint_verified"])
        self.assertIn("score pts", source)
        self.assertEqual(len(scenario["matches"]), 4)

    def test_cli_audit_and_run_json(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli_main(["audit", str(EXAMPLES / "source.txt")])
        self.assertEqual(code, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["false_claim_found"])
        self.assertEqual(data["counterexample"]["args"], ["1", "0", "3"])

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli_main(["run", str(EXAMPLES), "--json",
                             "--no-redemption-actions"])
        self.assertEqual(code, 0)
        report = json.loads(buf.getvalue())
        self.assertEqual(report["summary"]["final_order"],
                         ["D", "B", "C", "A", "E"])

    def test_cli_redeem_and_unknown_token(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli_main(["redeem", str(EXAMPLES), "--token", "K2",
                             "--action", "claim"])
        self.assertEqual(code, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["ok"])
        self.assertEqual(data["receipt"]["status"], "claimed")

        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = cli_main(["redeem", str(EXAMPLES), "--token", "KX",
                             "--action", "claim"])
        self.assertEqual(code, 2)
        self.assertIn("未知回执", err.getvalue())

    def test_cli_demo_writes_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            report_path = Path(tmp) / "report.json"
            ledger_path = Path(tmp) / "ledger.json"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli_main(["demo", str(EXAMPLES),
                                 "--output", str(report_path),
                                 "--ledger-output", str(ledger_path)])
            self.assertEqual(code, 0)
            self.assertTrue(report_path.exists())
            self.assertTrue(ledger_path.exists())
            data = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(data["summary"]["final_champion"], "D")
            self.assertIn("社区演练赛", buf.getvalue())

    def test_cli_segments_command(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli_main(["segments", str(EXAMPLES)])
        self.assertEqual(code, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["all_consistent"])


class OrderedEndpointAndRecordTypeTests(unittest.TestCase):
    def test_ordered_fold_executes_only_on_complete_order(self):
        from fractions import Fraction
        program = parse_source(SOURCE)
        momentum = program.aggregates()[1]
        # 同一组记录值按不同固定次序折叠，平均步进给出不同动量：
        # 这正是它不能任意分段合并、必须在完备次序端点执行的原因。
        forward = evaluate_ordered_fold(momentum.expr, [1, 0, 3], initial=0)
        backward = evaluate_ordered_fold(momentum.expr, [3, 0, 1], initial=0)
        self.assertEqual(forward, Fraction(13, 8))
        self.assertEqual(backward, Fraction(7, 8))
        self.assertNotEqual(forward, backward)

    def test_declared_record_types_validate_rows(self):
        program = parse_source(
            "record Match(id: str, home: team, away: team, "
            "home_score: int, away_score: int)\n"
            "score pts = sum(win ? 3 : draw ? 1 : 0)\n"
            "rank by pts\npublish only complete matches\n")
        decl = program.records()[0]
        self.assertEqual(validate_row_against_decl(
            decl, ["m1", "A", "B", 1, 0]), [])
        errors = validate_row_against_decl(
            decl, ["m1", "A", "B", "x", 0])
        self.assertTrue(any("home_score" in e for e in errors))
        with self.assertRaisesRegex(ScenarioError, "声明 5 个字段"):
            validate_row_against_decl(decl, ["m1", "A", "B", 1])


def build_report_safe():
    from scorelang.pipeline import build_report
    return build_report(str(EXAMPLES))


if __name__ == "__main__":
    unittest.main(verbosity=2)
