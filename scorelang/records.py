"""有类型的比赛记录、判罚事实与交换包装载。"""

from __future__ import annotations

import json
from fractions import Fraction
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .values import jsonable


# 约定的比赛行：[比赛号, 主队, 客队, 主得分, 客得分]
MATCH_ROW_FIELDS = ("id", "home", "away", "home_score", "away_score")
MATCH_SCHEMA = {
    "id": "str",
    "home": "team",
    "away": "team",
    "home_score": "int",
    "away_score": "int",
}


class ScenarioError(ValueError):
    """场景数据与交接约定不一致（指纹、引用、判罚核对等）。"""


def type_matches(value: Any, type_name: str) -> bool:
    """按 DSL 声明的类型名检查一个 JSON/Python 值。"""
    t = (type_name or "").strip().lower()
    if t in ("int", "integer", "整数"):
        return isinstance(value, int) and not isinstance(value, bool)
    if t in ("float", "real", "浮点", "实数"):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if t in ("rational", "frac", "分数"):
        return isinstance(value, (int, float, Fraction, str)) and not isinstance(value, bool)
    if t in ("str", "string", "text", "字符串"):
        return isinstance(value, str)
    if t in ("team", "球队"):
        return isinstance(value, str) and value
    if t in ("bool", "boolean", "布尔"):
        return isinstance(value, bool)
    # 未知类型不擅自拒绝（语言允许扩展类型名）。
    return True


def validate_row_against_decl(decl: Any, row: SequenceLike) -> list[str]:
    """按 ``record`` 声明校验一行记录，返回类型错误列表（空列表=通过）。"""
    fields = list(getattr(decl, "fields", ()))
    if not isinstance(row, (list, tuple)):
        raise ScenarioError(f"记录 {getattr(decl, 'name', '?')} 的行必须是数组: {row!r}")
    if len(row) != len(fields):
        raise ScenarioError(
            f"记录 {decl.name} 声明 {len(fields)} 个字段 {[f.name for f in fields]}，"
            f"但行有 {len(row)} 个值: {row!r}")
    errors: list[str] = []
    for field, value in zip(fields, row):
        if not type_matches(value, field.type_name):
            errors.append(
                f"字段 {field.name} 声明为 {field.type_name}，实际值 {value!r}（{type(value).__name__}）")
    return errors


@dataclass
class MatchRecord:
    """一场比赛的当前有效记录（事件溯源后的最新状态）。"""

    id: str
    home: str | None = None
    away: str | None = None
    home_score: int | None = None
    away_score: int | None = None
    status: str = "complete"  # complete | pending
    revision: int = 0
    provenance: list[dict[str, Any]] = field(default_factory=list)

    @property
    def teams(self) -> tuple[str, ...]:
        return tuple(t for t in (self.home, self.away) if t)

    @property
    def is_complete(self) -> bool:
        return (self.status == "complete" and self.home is not None
                and self.away is not None and self.home_score is not None
                and self.away_score is not None)

    def side_score(self, team: str) -> tuple[int, int] | None:
        """返回 (该队得分, 对手得分)；非参赛队或未完赛返回 None。"""
        if not self.is_complete:
            return None
        assert self.home_score is not None and self.away_score is not None
        if team == self.home:
            return int(self.home_score), int(self.away_score)
        if team == self.away:
            return int(self.away_score), int(self.home_score)
        return None

    def row(self) -> list[Any]:
        return [self.id, self.home, self.away, self.home_score, self.away_score]

    def result_for(self, team: str) -> str | None:
        scores = self.side_score(team)
        if scores is None:
            return None
        goals_for, goals_against = scores
        if goals_for > goals_against:
            return "win"
        if goals_for == goals_against:
            return "draw"
        return "loss"

    def to_dict(self) -> dict[str, Any]:
        return jsonable({
            "id": self.id,
            "home": self.home,
            "away": self.away,
            "home_score": self.home_score,
            "away_score": self.away_score,
            "status": self.status,
            "complete": self.is_complete,
            "revision": self.revision,
            "provenance": self.provenance,
        })


@dataclass
class DisciplineFact:
    id: str
    match: str
    team: str
    delta: int
    revoked: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "match": self.match, "team": self.team,
                "delta": self.delta, "revoked": self.revoked,
                "effective": not self.revoked}


def match_from_row(row: SequenceLike) -> MatchRecord:
    if not isinstance(row, (list, tuple)) or len(row) != 5:
        raise ScenarioError(f"比赛行必须是 [id, 主队, 客队, 主得分, 客得分]，得到 {row!r}")
    mid, home, away, hs, as_ = row
    return MatchRecord(id=str(mid), home=str(home), away=str(away),
                      home_score=int(hs), away_score=int(as_), status="complete",
                      provenance=[{"kind": "original_row"}])


# 仅用于类型注解的别名
SequenceLike = Any


def load_matches(rows: list[list[Any]]) -> dict[str, MatchRecord]:
    records: dict[str, MatchRecord] = {}
    for row in rows or []:
        rec = match_from_row(row)
        if rec.id in records:
            raise ScenarioError(f"比赛号重复: {rec.id}")
        records[rec.id] = rec
    return records


def load_discipline(items: list[dict[str, Any]]) -> dict[str, DisciplineFact]:
    facts: dict[str, DisciplineFact] = {}
    for item in items or []:
        fact = DisciplineFact(
            id=str(item["id"]), match=str(item["match"]), team=str(item["team"]),
            delta=int(item["delta"]), revoked=bool(item.get("revoked", False)))
        if fact.id in facts:
            raise ScenarioError(f"判罚事实号重复: {fact.id}")
        facts[fact.id] = fact
    return facts


def load_project(folder: str | Path) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """装载一个交接项目目录。

    若存在 manifest.json，则复用 ``bundle.read_package`` 做字节指纹校验；
    否则按同结构直接读取 ``source.txt`` / ``scenario.json``。

    返回 ``(source_text, scenario, load_info)``。
    """
    root = Path(folder)
    if not root.is_dir():
        raise ScenarioError(f"项目目录不存在: {folder}")
    manifest_path = root / "manifest.json"
    info: dict[str, Any] = {"folder": str(root), "fingerprint_verified": False}
    if manifest_path.exists():
        try:
            from bundle import read_package  # 根目录下的交接读取器
        except ImportError:  # 以包方式安装/从其他目录调用时的兜底
            import sys
            root_str = str(root.resolve().parent)
            if root_str not in sys.path:
                sys.path.insert(0, root_str)
            from bundle import read_package  # type: ignore
        source_bytes, scenario = read_package(root)
        info["fingerprint_verified"] = True
        info["manifest"] = json.loads((root / "manifest.json").read_bytes())
        return source_bytes.decode("utf-8"), scenario, info
    source_path = root / "source.txt"
    scenario_path = root / "scenario.json"
    if not source_path.exists() or not scenario_path.exists():
        raise ScenarioError(
            f"项目目录需要 source.txt 与 scenario.json: {root}")
    source = source_path.read_text(encoding="utf-8")
    scenario = json.loads(scenario_path.read_text(encoding="utf-8"))
    return source, scenario, info
