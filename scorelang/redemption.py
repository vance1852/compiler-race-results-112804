"""纪念品领取回执台账。

核心业务规则（来自交接约定）：

* 发放员只依据**已领取回执**办理更正后的领取；
* 已领取的旧名次纪念品是对**当时发布修订版**裁决的兑现，更正榜单
  不会把这笔旧领取“凭空转给”新名次的球队——K1 始终属于 C；
* 不受更正影响的独立名次（以及新冠军尚未领取的令牌）仍可正常兑现。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from .values import jsonable


class RedemptionError(ValueError):
    """令牌状态机或回执核对失败。"""


# 状态流转：unissued -> issued -> claimed；claimed 为终态。
_ALLOWED = {
    "unissued": {"issue": "issued", "claim": "claimed"},
    "issued": {"claim": "claimed"},
    "claimed": set(),
}


@dataclass
class TokenReceipt:
    token: str
    team: str
    status: str = "unissued"
    source_rev: int | None = None
    rank_at_issue: int | None = None
    history: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"token": self.token, "team": self.team, "status": self.status,
                "source_rev": self.source_rev, "rank_at_issue": self.rank_at_issue,
                "history": self.history}


class RedemptionLedger:
    def __init__(self, receipts: list[TokenReceipt] | None = None,
                 issued_revisions: list[dict[str, Any]] | None = None):
        self.tokens: dict[str, TokenReceipt] = {}
        for receipt in receipts or []:
            self.tokens[receipt.token] = receipt
        # 已发布榜单里的领取记录（如 issued[0] 的 K1/claimed）并入台账核对。
        self.issued_revisions = list(issued_revisions or [])
        self._reconcile_issued()

    @classmethod
    def from_scenario(cls, scenario: Mapping[str, Any]) -> "RedemptionLedger":
        receipts = [TokenReceipt(token=str(r["token"]), team=str(r["team"]),
                                 status=str(r.get("status", "unissued")))
                    for r in scenario.get("redemption", [])]
        return cls(receipts=receipts,
                   issued_revisions=list(scenario.get("issued", [])))

    def _reconcile_issued(self) -> None:
        """把 issued 中带 token 的已领取记录与 redemption 台账核对。"""
        for rev in self.issued_revisions:
            token = rev.get("token")
            if not token:
                continue
            team = str(rev["team"])
            claimed = bool(rev.get("claimed", False))
            if token in self.tokens:
                rec = self.tokens[token]
                if rec.team != team:
                    raise RedemptionError(
                        f"回执 {token} 的球队不一致：领取台账为 {rec.team}，"
                        f"发布记录为 {team}")
                if claimed and rec.status != "claimed":
                    rec.status = "claimed"
                    rec.history.append({"action": "claim", "via": "issued_rev",
                                        "rev": rev.get("rev"),
                                        "place": rev.get("place")})
            else:
                self.tokens[token] = TokenReceipt(
                    token=token, team=team,
                    status="claimed" if claimed else "unissued",
                    source_rev=rev.get("rev"), rank_at_issue=rev.get("place"),
                    history=[{"action": "claim" if claimed else "register",
                              "via": "issued_rev", "rev": rev.get("rev"),
                              "place": rev.get("place")}])
            rec = self.tokens[token]
            rec.source_rev = rec.source_rev or rev.get("rev")
            rec.rank_at_issue = rec.rank_at_issue or rev.get("place")

    def get(self, token: str) -> TokenReceipt:
        if token not in self.tokens:
            raise RedemptionError(f"未知回执令牌 {token!r}")
        return self.tokens[token]

    def issue(self, token: str, *, team: str | None = None,
              rev: int | None = None, rank: int | None = None) -> TokenReceipt:
        rec = self.get(token)
        if team is not None and rec.team != team:
            raise RedemptionError(f"令牌 {token} 属于 {rec.team}，不能发放给 {team}")
        if rec.status == "claimed":
            raise RedemptionError(f"令牌 {token} 已领取，不能重复发放")
        if rec.status == "issued":
            return rec
        rec.status = "issued"
        rec.source_rev = rev or rec.source_rev
        rec.rank_at_issue = rank if rank is not None else rec.rank_at_issue
        rec.history.append({"action": "issue", "rev": rev, "rank": rank})
        return rec

    def claim(self, token: str, *, rev: int | None = None,
              rank: int | None = None) -> TokenReceipt:
        rec = self.get(token)
        if rec.status == "claimed":
            # 重复领取是幂等的现场重送，不产生第二份纪念品。
            rec.history.append({"action": "claim_resend", "rev": rev, "rank": rank})
            return rec
        allowed = _ALLOWED.get(rec.status, set())
        if "claim" not in allowed:
            raise RedemptionError(f"令牌 {token} 当前状态 {rec.status}，不能领取")
        rec.status = "claimed"
        if rev is not None:
            rec.source_rev = rev
        if rank is not None:
            rec.rank_at_issue = rank
        rec.history.append({"action": "claim", "rev": rev, "rank": rank})
        return rec

    def apply(self, token: str, action: str, **kwargs: Any) -> TokenReceipt:
        action = action.lower()
        if action == "issue":
            return self.issue(token, **kwargs)
        if action == "claim":
            return self.claim(token, **kwargs)
        if action in ("list", "status"):
            return self.get(token)
        raise RedemptionError(f"未知领取操作 {action!r}（支持 issue/claim/list）")

    def fulfillment_report(self, final_board: Mapping[str, Any] | None = None
                           ) -> dict[str, Any]:
        """对照最终榜单生成办理报告，显式表达“不转移旧领取”规则。"""
        rank_by_team: dict[str, int | None] = {}
        if final_board:
            for row in final_board.get("rows", final_board if isinstance(final_board, list) else []):
                rank_by_team[row["team"]] = row.get("rank")
        items = []
        for token, rec in sorted(self.tokens.items()):
            current_rank = rank_by_team.get(rec.team)
            if rec.status == "claimed":
                disposition = "honored_historical_claim"
                note = (f"已凭回执 {token} 向 {rec.team} 兑现纪念品"
                        f"（对应修订版 rev={rec.source_rev} 第 {rec.rank_at_issue} 名）；"
                        "更正改变名次也不追回、不把该领取转给其他球队")
            elif rec.status == "issued":
                disposition = "awaiting_claim"
                note = f"令牌 {token} 已发放给 {rec.team}，等待领取"
            else:
                disposition = "redeemable_independent_rank"
                note = (f"令牌 {token} 尚未发放，归属 {rec.team}；"
                        f"该队当前名次 {current_rank if current_rank is not None else '未定'}，"
                        "属于可独立兑现的名次，可办理发放/领取")
            items.append({"token": token, "team": rec.team, "status": rec.status,
                          "source_rev": rec.source_rev,
                          "rank_at_issue": rec.rank_at_issue,
                          "current_rank": current_rank,
                          "disposition": disposition, "note": note,
                          "history": rec.history})
        return {
            "policy": [
                "领取以已登记回执为准，更正榜不重写历史领取记录",
                "受更正影响的旧名次领取保留在原球队（如 K1/C），不凭空转给新名次球队",
                "未领取且名次独立可宣布的令牌（如 K2/D）继续兑现",
                "重复领取请求幂等处理，不重复发放纪念品",
            ],
            "tokens": items,
        }

    def to_dict(self) -> dict[str, Any]:
        return {"tokens": [r.to_dict() for r in sorted(self.tokens.values(), key=lambda r: r.token)],
                "issued_revisions": self.issued_revisions}
