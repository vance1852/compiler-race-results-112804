"""把更正报告渲染成赛务可直接阅读的中文文本。"""

from __future__ import annotations

import unicodedata
from typing import Any


def _disp_width(text: str) -> int:
    """终端显示宽度：东亚宽字符占 2 列。"""
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in str(text))


def _pad(text: Any, width: int, align: str = "left") -> str:
    text = str(text)
    gap = max(0, width - _disp_width(text))
    if align == "right":
        return " " * gap + text
    return text + " " * gap


def _board_table(board: dict[str, Any], *, title: str) -> list[str]:
    keys = board["key_order"]
    widths = {k: max(_disp_width(k),
                     max((_disp_width(str(r["key_text"].get(k, ""))) for r in board["rows"]),
                         default=0))
              for k in keys}
    col_w = {k: max(widths[k], 10) for k in keys}
    lines = [title]
    header = "  名次  球队  " + "  ".join(_pad(k, col_w[k], "right") for k in keys)
    lines.append(header)
    for row in board["rows"]:
        rank = "待定" if row["rank"] is None else f"{row['rank']:>3}"
        if row["rank"] is None:
            lines.append(f"  {rank}  {_pad(row['team'], 4)}  "
                         + "；".join(row["reasons"]))
            continue
        vals = "  ".join(_pad(row["key_text"].get(k, ""), col_w[k], "right") for k in keys)
        flag = "（暂定）" if board.get("provisional") else ""
        lines.append(f"  {rank}   {_pad(row['team'], 4)}  {vals}{flag}")
    return lines


def render_text(report: dict[str, Any]) -> str:
    out: list[str] = []
    s = report["summary"]
    out.append("=" * 72)
    out.append("社区演练赛 · 计分语言编译与更正榜单报告")
    out.append("=" * 72)
    out.append(f"项目目录：{report['project']}    编译指纹：{report['program']['fingerprint']}")
    out.append("")

    # 代数审计
    av = report["algebra_verdict"]
    out.append("【1】代数声明核验（分段可交换性审计）")
    if av["false_claim_found"]:
        ce = av["counterexample"] or {}
        out.append(f"  ✗ 发现被反例证伪的声明：{av['primitive']}")
        out.append(f"    原语：{ce.get('primitive')}")
        out.append(f"    具体反例组合 {ce.get('args')}："
                   f"两种次序结果 {ce.get('left')} ≠ {ce.get('right')}"
                   f"（来源：{ce.get('source')}）")
        for audit in report["algebra_audit"]:
            for claim in audit["claims"]:
                if claim.get("holds") is False:
                    for w in claim.get("supplied_checks", []):
                        if not w["equal"]:
                            out.append(f"    场景供给检验 {w['args']}："
                                       f"{w['left']} ≠ {w['right']}")
        out.append("    处置：momentum 为顺序敏感指标，只在具备完备次序的端点执行，"
                   "不参与任意分组合并。")
    else:
        out.append("  ✓ 未发现被反例证伪的代数声明。")
    out.append("")

    # 编译分析
    out.append("【2】编译产物与分段适用性")
    for agg in report["program"]["aggregates"]:
        tag = "可任意分组合并" if agg["segment_safe"] else "依赖次序/全局端点"
        out.append(f"  · {agg['name']} ({agg['kind']}) = {agg['expression']}")
        out.append(f"      合并形态={agg['merge_kind']}，分段安全={agg['segment_safe']} → {tag}")
        for reason in agg["reasons"]:
            out.append(f"      - {reason}")
    rank = report["program"]["rank"]
    if rank:
        for key in rank["keys"]:
            out.append(f"  · 比较项 {key['name']}（{key['direction']}）："
                       f"角色={key['role']}；{key['note']}")
    out.append(f"  · 发布策略：complete_only={report['program']['publish']['complete_only']}，"
               f"min_matches={report['program']['publish']['min_matches']}")
    out.append("")

    # 原裁决复查
    ir = report["issued_review"]
    out.append("【3】已发结果按原裁决复查（rev=1）")
    out.append("  原裁决榜单：" + " > ".join(ir["recomputed_order"]))
    for check in ir["checks"]:
        out.append(f"  {'✓' if check['ok'] else '✗'} {check['name']} "
                   f"（重算={check['recomputed']}）")
    out.append(f"  复查结论：{'通过——K1/C 第 1 名的已发结果可按原始裁决复现' if ir['verified'] else '存在不一致'}")
    out.append("")

    # 事件处理
    out.append("【4】事件流处理（重送/取消/更正/完赛）")
    for ev in report["event_handling"]:
        mark = "✓" if ev["ok"] else "✗"
        out.append(f"  {mark} [{ev['index']}] {ev['kind']}: {ev['action']} —— {ev['detail']}")
    out.append("")

    # 三个阶段榜单
    out.append("【5】榜单阶段对照")
    out.extend(_board_table(report["stages"]["rev1_original"],
                            title="  rev=1 原裁决（事件前）："))
    out.append("")
    out.extend(_board_table(report["stages"]["after_m4_correction_m5_pending"],
                            title="  更正 m4 后、m5 完赛前（部分数据，暂定）："))
    out.append("")
    out.extend(_board_table(report["stages"]["final"],
                            title="  最终更正榜（全部完赛，可宣布）："))
    out.append("")

    # 归因
    out.append("【6】名次变化归因（哪一场 / 哪个决胜项）")
    for ch in report["correction_diff"]["change_rows"]:
        if ch["movement"] in ("unchanged",) and not ch["match_causes"] \
                and not ch["sanction_causes"]:
            continue
        frm = ch["issued_rank"] if ch["issued_rank"] is not None else "—"
        to = ch["final_rank"] if ch["final_rank"] is not None else "待定"
        out.append(f"  · {ch['team']}: rev1 第 {frm} 名 → 最终第 {to} 名"
                   f"（{ch['movement']}）")
        for mc in ch["match_causes"]:
            out.append(f"      比赛原因：{mc['match']} {mc['event']} —— {mc['detail']}")
        for sc in ch["sanction_causes"]:
            out.append(f"      判罚原因：{sc['fact_id']}（{sc['match']} delta={sc['delta']}）"
                       f"取消已核对生效；若不取消，{ch['team']} 最终名次将是 "
                       f"{sc['rank_if_sanction_kept']}")
        seen_keys = set()
        for tc in ch["tiebreak_causes"]:
            sig = (tc["stage"], tc["key"], tc["opponent"])
            if sig in seen_keys:
                continue
            seen_keys.add(sig)
            out.append(f"      决胜项：[{tc['stage']}] {tc['key']} —— {tc['decision']}")
    out.append("")

    # 待定区分
    ud = report["undecided_distinction"]
    out.append("【7】可宣布名次 vs 仍待定部分")
    out.append("  最终可宣布：" + "；".join(f"第{r['rank']}名 {r['team']}"
                                         f"（pts={r['keys'].get('pts')},"
                                         f"opp={r['keys'].get('opponent_pts')},"
                                         f"fp={r['keys'].get('fair_play')}）"
                                         for r in ud["final_announced"]))
    out.append(f"  更正当时暂定次序：{' > '.join(ud['correction_stage_provisional_order'])}")
    out.append(f"  待定依赖：{ud['correction_stage_tainted']}")
    out.append("  说明：" + ud["explanation"])
    out.append("")

    # 分段校验
    seg = report["segments"]
    out.append("【8】不同分段的编译产物一致性")
    iv = seg["initial_round"]["verification"]
    fv = seg["final_round"]["verification"]
    out.append(f"  初始轮全局次序：{' > '.join(iv['global_order'])}")
    for strat in iv["strategies"]:
        out.append(f"    {'✓' if strat['consistent_with_global'] else '✗'} "
                   f"{strat['name']}: {' > '.join(strat['order'])} fp={strat['fingerprint']}")
    out.append(f"  最终轮全局次序：{' > '.join(fv['global_order'])}")
    for strat in fv["strategies"]:
        out.append(f"    {'✓' if strat['consistent_with_global'] else '✗'} "
                   f"{strat['name']}: {' > '.join(strat['order'])} fp={strat['fingerprint']}")
    out.append(f"  分段一致性总判定：{'通过' if seg['all_consistent'] else '失败'}")
    out.append("  对照：不做全局合并、各机单独排名的错误结果：")
    for local in seg["initial_round"]["naive_local_rankings"]:
        out.append(f"    {local['segment']}（{', '.join(local['match_ids'])}）"
                   f"→ 局部次序 {' > '.join(local['naive_order'])}")
    oc = report.get("event_order_check")
    if oc:
        out.append(f"  事件到达顺序收敛：{'通过' if oc['all_consistent'] else '失败'}"
                   f"（{len(oc['orders'])} 种顺序最终指纹一致）")
    out.append("")

    # 领取
    red = report["redemption"]
    out.append("【9】纪念品领取与更正办理")
    guard = red["transfer_guard"]
    out.append(f"  转移防护：K1 仍绑定 {guard['k1_team']} 且状态 "
               f"{guard['k1_status']}（{guard['k1_still_bound_to_C']}）；"
               "旧领取不转给新冠军 D")
    for act in red["actions_performed"]:
        out.append(f"  实际办理：{act['token']} {act['action']} → 状态 {act['status_after']}（{act['team']}）")
    for item in red["after"]["tokens"]:
        out.append(f"  · {item['token']} / {item['team']} / {item['status']}：{item['note']}")
    out.append("")
    out.append("=" * 72)
    out.append(f"结论：rev=1 冠军 {s['rev1_champion']}（K1 已领取并保留）；"
               f"更正后最终冠军 {s['final_champion']}，"
               f"最终名次 {' > '.join(s['final_order'])}；"
               f"分段一致={s['segments_consistent']}，"
               f"事件顺序收敛={s['event_orders_consistent']}，"
               f"原裁决复查={s['issued_verified']}。")
    out.append("=" * 72)
    return "\n".join(out)
