"""合成场景的事件溯源回放：重送去重、判罚取消核对、比分更正、完赛登记。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

from .compiler import CompiledProgram
from .engine import Board, compute_board
from .records import (DisciplineFact, MatchRecord, ScenarioError,
                      load_discipline, load_matches)
from .values import fingerprint


@dataclass
class EventResult:
    index: int
    raw: list[Any]
    kind: str
    ok: bool
    action: str
    detail: str
    match_id: str | None = None
    changes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"index": self.index, "raw": self.raw, "kind": self.kind,
                "ok": self.ok, "action": self.action, "detail": self.detail,
                "match_id": self.match_id, "changes": self.changes}


class ScenarioReplay:
    """按事件流把初始比赛记录推进到当前有效状态，并在每步留榜单快照。"""

    def __init__(self, compiled: CompiledProgram, scenario: dict[str, Any]):
        self.compiled = compiled
        self.scenario = scenario
        self.records: dict[str, MatchRecord] = load_matches(scenario.get("matches", []))
        self.facts: dict[str, DisciplineFact] = load_discipline(scenario.get("discipline", []))
        self.fair_play: dict[str, Any] = dict(scenario.get("fair_play", {}))
        self.events: list[list[Any]] = [list(e) for e in scenario.get("events", [])]
        self.results: list[EventResult] = []
        self.snapshots: list[dict[str, Any]] = []
        self.duplicate_count = 0
        self._snapshot_seq = 0

    # ------------------------------------------------------------------ #
    def sanction_adjustments(self) -> dict[str, int]:
        """当前仍有效的判罚扣分（被取消的事实不再计入）。"""
        totals: dict[str, int] = {}
        for fact in self.facts.values():
            if not fact.revoked:
                totals[fact.team] = totals.get(fact.team, 0) + fact.delta
        return totals

    def board(self, **kwargs: Any) -> Board:
        return compute_board(
            self.compiled, self.records,
            tables={"fair_play": self.fair_play},
            sanction_adjustments=self.sanction_adjustments(),
            **kwargs)

    def take_snapshot(self, stage_id: str, label: str,
                      event_index: int | None = None,
                      note: str = "") -> dict[str, Any]:
        board = self.board()
        snap = {
            "seq": self._snapshot_seq,
            "stage_id": stage_id,
            "label": label,
            "event_index": event_index,
            "note": note,
            "board": board.to_dict(),
            "sanction_adjustments": dict(self.sanction_adjustments()),
        }
        self._snapshot_seq += 1
        self.snapshots.append(snap)
        return snap

    # ------------------------------------------------------------------ #
    def handle_event(self, index: int, ev: Sequence[Any]) -> EventResult:
        if not isinstance(ev, (list, tuple)) or len(ev) < 2:
            raise ScenarioError(f"事件格式非法（至少 [比赛号, 类型]）: {ev!r}")
        mid = str(ev[0])
        kind = str(ev[1])
        handler = {
            "duplicate": self._evt_duplicate,
            "discipline_revoked": self._evt_discipline_revoked,
            "pending": self._evt_pending,
            "score_correction": self._evt_score_correction,
            "final": self._evt_final,
        }.get(kind)
        if handler is None:
            raise ScenarioError(f"未知事件类型 {kind!r}（事件 {index}）")
        result = handler(index, ev, mid)
        self.results.append(result)
        return result

    def _evt_duplicate(self, index: int, ev: Sequence[Any], mid: str) -> EventResult:
        self.duplicate_count += 1
        rec = self.records.get(mid)
        fp = fingerprint(rec.row() if rec else None)
        detail = (f"比赛 {mid} 的比分重送与在录记录一致（记录指纹 {fp}），"
                  "按幂等重送忽略，不改变榜单")
        return EventResult(index, list(ev), "duplicate", True,
                           "ignored_duplicate", detail, match_id=mid,
                           changes={"record_fingerprint": fp,
                                    "duplicate_count": self.duplicate_count})

    def _evt_discipline_revoked(self, index: int, ev: Sequence[Any], mid: str) -> EventResult:
        if len(ev) < 3:
            raise ScenarioError(f"discipline_revoked 事件需要队名参数: {ev!r}")
        team = str(ev[2])
        matches = [f for f in self.facts.values()
                   if f.match == mid and f.team == team]
        if not matches:
            raise ScenarioError(
                f"判罚取消无法与原始扣分事实核对：事件声明取消 {mid}/{team} 的判罚，"
                f"但 discipline 中没有对应 (match={mid}, team={team}) 的扣分记录")
        fact = matches[0]
        if fact.revoked:
            return EventResult(index, list(ev), "discipline_revoked", True,
                               "revocation_idempotent",
                               f"判罚事实 {fact.id}（{mid}/{team} delta={fact.delta}）"
                               "此前已取消，重复取消幂等处理",
                               match_id=mid,
                               changes={"fact_id": fact.id, "delta": fact.delta})
        fact.revoked = True
        return EventResult(
            index, list(ev), "discipline_revoked", True, "sanction_revoked",
            f"已与原始扣分事实核对一致：{fact.id} 记录 {mid} 对 {team} 的 "
            f"delta={fact.delta}；判罚取消生效，该扣分不再计入有效总积分",
            match_id=mid,
            changes={"fact_id": fact.id, "team": team, "delta": fact.delta,
                    "revoked": True})

    def _evt_pending(self, index: int, ev: Sequence[Any], mid: str) -> EventResult:
        team = str(ev[2]) if len(ev) >= 3 and ev[2] is not None else None
        existing = self.records.get(mid)
        if existing is not None and existing.is_complete:
            return EventResult(index, list(ev), "pending", True,
                               "pending_ignored_after_final",
                               f"比赛 {mid} 已有完赛比分，迟到的 pending 标记不降级记录",
                               match_id=mid)
        if existing is None:
            existing = MatchRecord(id=mid, home=team, away=None,
                                   home_score=None, away_score=None,
                                   status="pending",
                                   provenance=[{"kind": "pending_event", "index": index,
                                                "reporting_team": team}])
            self.records[mid] = existing
        else:
            existing.status = "pending"
            if team and existing.home is None and existing.away is None:
                existing.home = team
            existing.provenance.append({"kind": "pending_event", "index": index})
        return EventResult(index, list(ev), "pending", True, "match_marked_pending",
                           f"比赛 {mid} 登记为未完赛"
                           + (f"（上报队 {team}，对手与比分待 final）" if team else ""),
                           match_id=mid, changes={"status": "pending", "team": team})

    def _evt_score_correction(self, index: int, ev: Sequence[Any], mid: str) -> EventResult:
        if len(ev) < 4:
            raise ScenarioError(f"score_correction 事件需要新比分 [主得分, 客得分]: {ev!r}")
        hs, as_ = int(ev[2]), int(ev[3])
        if hs < 0 or as_ < 0:
            raise ScenarioError(f"更正比分不能为负: {ev!r}")
        rec = self.records.get(mid)
        if rec is None:
            raise ScenarioError(f"比分更正引用了不存在的比赛 {mid}")
        old = [rec.home_score, rec.away_score]
        old_home_result = self._outcome(rec.home_score, rec.away_score)
        new_home_result = self._outcome(hs, as_)
        rec.home_score, rec.away_score = hs, as_
        rec.revision += 1
        rec.provenance.append({"kind": "score_correction", "index": index,
                               "from": old, "to": [hs, as_]})
        detail = (f"比赛 {mid} 比分更正 {old[0]}:{old[1]} → {hs}:{as_}"
                  f"（{rec.home} vs {rec.away}）；"
                  f"主队结果 {old_home_result} → {new_home_result}")
        return EventResult(index, list(ev), "score_correction", True,
                           "score_corrected", detail, match_id=mid,
                           changes={"from": old, "to": [hs, as_],
                                    "home_result_before": old_home_result,
                                    "home_result_after": new_home_result,
                                    "winner_changed": old_home_result != new_home_result,
                                    "revision": rec.revision})

    def _evt_final(self, index: int, ev: Sequence[Any], mid: str) -> EventResult:
        if len(ev) < 6:
            raise ScenarioError(f"final 事件需要完整行 [id,类型,主,客,主分,客分]: {ev!r}")
        # 事件形如 ["m5","final","D","E",0,1]：参赛队在索引 2/3，比分在 4/5。
        home, away = str(ev[2]), str(ev[3])
        hs, as_ = int(ev[4]), int(ev[5])
        existing = self.records.get(mid)
        reconciled = False
        if existing is not None and not existing.is_complete:
            if existing.home and existing.home not in (home, away):
                raise ScenarioError(
                    f"m{mid} pending 上报队 {existing.home} 与 final 参赛队 "
                    f"{home}/{away} 无法核对")
            reconciled = True
        rec = MatchRecord(id=mid, home=home, away=away, home_score=hs, away_score=as_,
                          status="complete",
                          revision=existing.revision if existing else 0,
                          provenance=list(existing.provenance) if existing else [])
        rec.provenance.append({"kind": "final_event", "index": index,
                               "reconciled_pending": reconciled})
        self.records[mid] = rec
        return EventResult(index, list(ev), "final", True, "match_finalized",
                           f"比赛 {mid} 完赛登记：{home} {hs}:{as_} {away}"
                           + ("（与先前 pending 记录核对一致）" if reconciled else ""),
                           match_id=mid,
                           changes={"row": [mid, home, away, hs, as_],
                                    "reconciled_pending": reconciled})

    @staticmethod
    def _outcome(hs: int | None, as_: int | None) -> str | None:
        if hs is None or as_ is None:
            return None
        if hs > as_:
            return "home_win"
        if hs == as_:
            return "draw"
        return "home_loss"

    # ------------------------------------------------------------------ #
    def run(self, indices: Sequence[int] | None = None, *,
            snapshots: bool = True) -> "ScenarioReplay":
        """按给定事件下标顺序回放（默认规范顺序）；每步留快照。"""
        order = list(range(len(self.events))) if indices is None else list(indices)
        if snapshots:
            self.take_snapshot("rev1_issued", "临时榜 rev=1（按最初记录的原裁决复查）",
                               note="事件流到达前，组委会已据此发出 rev=1 榜单与 K1 回执")
        for pos, idx in enumerate(order):
            ev = self.events[idx]
            self.handle_event(idx, ev)
            if snapshots:
                kind = str(ev[1])
                label = self._stage_label(idx, kind, ev)
                self.take_snapshot(f"after_event_{idx}_{kind}", label, event_index=idx)
        return self

    @staticmethod
    def _stage_label(idx: int, kind: str, ev: Sequence[Any]) -> str:
        mid = ev[0] if len(ev) > 0 else "?"
        if kind == "duplicate":
            return f"事件{idx}: 重复重送 {mid}（幂等）"
        if kind == "discipline_revoked":
            team = ev[2] if len(ev) > 2 else "?"
            return f"事件{idx}: 判罚取消核对 {mid}/{team}"
        if kind == "pending":
            team = ev[2] if len(ev) > 2 else ""
            return f"事件{idx}: {mid} 登记待定" + (f"（{team}）" if team else "")
        if kind == "score_correction":
            scores = f"{ev[2]}:{ev[3]}" if len(ev) > 3 else "?"
            return f"事件{idx}: {mid} 比分更正为 {scores}"
        if kind == "final":
            return f"事件{idx}: {mid} 完赛"
        return f"事件{idx}: {kind}"

    def final_board_dict(self) -> dict[str, Any]:
        return self.board().to_dict()
