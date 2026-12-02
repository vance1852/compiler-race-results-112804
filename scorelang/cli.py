"""``python3 -m scorelang`` 命令行：编译、代数审计、分段校验、跑榜与领取。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

from .algebra import first_false_claim
from .compiler import compile_source
from .pipeline import build_report
from .redemption import RedemptionError, RedemptionLedger
from .records import load_project
from .render import render_text
from .values import jsonable


def _dump_json(path: str | Path, obj: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(jsonable(obj), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")


def _print_json(obj: Any) -> None:
    print(json.dumps(jsonable(obj), ensure_ascii=False, indent=2, sort_keys=True))


def _load_checks(project: str | None) -> list[list[Any]] | None:
    if not project:
        return None
    scenario_path = Path(project) / "scenario.json"
    if scenario_path.exists():
        return json.loads(scenario_path.read_text(encoding="utf-8")).get("algebra_checks")
    return None


def cmd_audit(args: argparse.Namespace) -> int:
    source_path = Path(args.source)
    source = source_path.read_text(encoding="utf-8")
    checks = None
    if args.checks:
        checks = json.loads(Path(args.checks).read_text(encoding="utf-8"))
        if isinstance(checks, dict):
            checks = checks.get("algebra_checks")
    elif source_path.parent.name:
        sibling = source_path.parent / "scenario.json"
        if sibling.exists():
            checks = json.loads(sibling.read_text(encoding="utf-8")).get("algebra_checks")
    compiled = compile_source(source, algebra_checks=checks)
    false_claim = first_false_claim(compiled.algebra_audit)
    result = {
        "source": str(source_path),
        "fingerprint": compiled.fingerprint,
        "algebra_audit": compiled.algebra_audit,
        "false_claim_found": false_claim is not None,
        "counterexample": false_claim.get("counterexample") if false_claim else None,
        "primitive": false_claim.get("primitive") if false_claim else None,
    }
    if args.output:
        _dump_json(args.output, result)
        print(f"代数审计已写入 {args.output}", file=sys.stderr)
    else:
        _print_json(result)
    if args.strict and false_claim is not None:
        print("strict: 存在被反例证伪的代数声明", file=sys.stderr)
        return 3
    return 0


def cmd_compile(args: argparse.Namespace) -> int:
    source = Path(args.source).read_text(encoding="utf-8")
    checks = _load_checks(args.project) if args.project else None
    compiled = compile_source(source, algebra_checks=checks)
    data = compiled.to_dict()
    if args.output:
        _dump_json(args.output, data)
        print(f"编译产物已写入 {args.output}（指纹 {compiled.fingerprint}）", file=sys.stderr)
    else:
        _print_json(data)
    return 0


def cmd_segments(args: argparse.Namespace) -> int:
    run = build_report(args.project, redemption_actions=(),
                       perform_event_order_check=False)
    _print_json(run.report["segments"])
    return 0 if run.report["segments"]["all_consistent"] else 4


def cmd_run(args: argparse.Namespace) -> int:
    actions: Sequence[tuple[str, str]] = () if args.no_redemption_actions else (
        (args.claim_token, "issue"), (args.claim_token, "claim"))
    run = build_report(args.project, redemption_actions=actions)
    report = run.report
    if args.output:
        _dump_json(args.output, report)
        print(f"完整更正报告已写入 {args.output}", file=sys.stderr)
        if not args.quiet:
            print(render_text(report))
    elif args.json:
        _print_json(report)
    else:
        print(render_text(report))
    if args.write_ledger:
        _dump_json(args.write_ledger, run.ledger.to_dict())
        print(f"领取台账已写入 {args.write_ledger}", file=sys.stderr)
    if not report["summary"]["segments_consistent"]:
        return 4
    if not report["summary"]["issued_verified"]:
        return 5
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    project = args.project or "examples"
    out = Path(args.output or "out/report.json")
    ledger_out = Path(args.ledger_output or "out/redemption-ledger.json")
    run = build_report(project)
    _dump_json(out, run.report)
    _dump_json(ledger_out, run.ledger.to_dict())
    print(render_text(run.report))
    print(f"\n[demo] 报告工件：{out}")
    print(f"[demo] 领取台账：{ledger_out}")
    return 0 if run.report["summary"]["segments_consistent"] else 4


def cmd_redeem(args: argparse.Namespace) -> int:
    source, scenario, _info = load_project(args.project)
    ledger = RedemptionLedger.from_scenario(scenario)
    try:
        rec = ledger.apply(args.token, args.action, rev=args.rev)
    except RedemptionError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False),
              file=sys.stderr)
        return 2
    result = {"ok": True, "receipt": rec.to_dict(),
              "fulfillment": ledger.fulfillment_report()}
    if args.write_state:
        _dump_json(args.write_state, ledger.to_dict())
        result["state_written"] = args.write_state
    _print_json(result)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scorelang",
        description="社区赛计分语言：编译、分段一致性校验、更正榜单与领取台账（标准库）")
    sub = parser.add_subparsers(dest="command", required=True)

    p_audit = sub.add_parser("audit", help="核验代数声明并给出反例")
    p_audit.add_argument("source", nargs="?", default="examples/source.txt")
    p_audit.add_argument("--checks", help="algebra_checks JSON 文件（默认读同目录 scenario.json）")
    p_audit.add_argument("--output", "-o")
    p_audit.add_argument("--strict", action="store_true",
                         help="发现被证伪声明时以退出码 3 结束")
    p_audit.set_defaults(func=cmd_audit)

    p_compile = sub.add_parser("compile", help="编译源码为带分段分析的产物 JSON")
    p_compile.add_argument("source", nargs="?", default="examples/source.txt")
    p_compile.add_argument("--project", help="项目目录（用于读取 algebra_checks）")
    p_compile.add_argument("--output", "-o")
    p_compile.set_defaults(func=cmd_compile)

    p_seg = sub.add_parser("segments", help="用多种分段验证编译结果一致")
    p_seg.add_argument("project", nargs="?", default="examples")
    p_seg.set_defaults(func=cmd_segments)

    p_run = sub.add_parser("run", help="装入项目，跑通发布/更正/分段/领取全流程")
    p_run.add_argument("project", nargs="?", default="examples")
    p_run.add_argument("--output", "-o", help="把完整报告写入 JSON 文件")
    p_run.add_argument("--json", action="store_true", help="stdout 输出 JSON 而非中文报告")
    p_run.add_argument("--quiet", action="store_true", help="写文件时不打印文本报告")
    p_run.add_argument("--no-redemption-actions", action="store_true",
                       help="只呈现领取台账，不实际办理 K2")
    p_run.add_argument("--claim-token", default="K2", help="演示实际办理的令牌（默认 K2）")
    p_run.add_argument("--write-ledger", help="把办理后的台账写入 JSON 文件")
    p_run.set_defaults(func=cmd_run)

    p_demo = sub.add_parser("demo", help="一键运行 examples 合成演练并写出工件")
    p_demo.add_argument("project", nargs="?", default="examples")
    p_demo.add_argument("--output", "-o", default="out/report.json")
    p_demo.add_argument("--ledger-output", default="out/redemption-ledger.json")
    p_demo.set_defaults(func=cmd_demo)

    p_red = sub.add_parser("redeem", help="对回执令牌执行 issue/claim")
    p_red.add_argument("project", nargs="?", default="examples")
    p_red.add_argument("--token", required=True)
    p_red.add_argument("--action", required=True, choices=["issue", "claim", "list"])
    p_red.add_argument("--rev", type=int, default=2)
    p_red.add_argument("--write-state")
    p_red.set_defaults(func=cmd_redeem)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
