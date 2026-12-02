"""scorelang —— 适于分段执行的社区赛计分语言（标准库实现，Python 3.11+）。

公开入口：

* :func:`compile_source` 把规则源码编译成 :class:`CompiledProgram`；
* :func:`audit_algebra` 核验 ``associative`` / ``commutative`` 声明，
  发现反例时返回原语与具体记录组合；
* :func:`build_report` 装入一个交换包目录，跑通发布、更正、分段校验与领取；
* 命令行 ``python3 -m scorelang demo`` 执行完整合成演练。

所有数值在表达式层使用 :class:`fractions.Fraction` 精确运算，
避免 ``(prior + result) / 2`` 这类平均原语被浮点误差掩盖结合律反例。
"""

from .dsl import (
    DSLParseError,
    ParseError,
    Program,
    RankDecl,
    RecordDecl,
    AggDecl,
    PublishDecl,
    parse_source,
    eval_expr,
)
from .compiler import CompiledProgram, compile_source
from .algebra import (audit_algebra, associativity_witness as check_associativity,
                      commutativity_witness as check_commutativity,
                      find_associativity_counterexample,
                      find_commutativity_counterexample)
from .engine import Board, RankRow, compute_board, segmented_board, segment_consistency
from .pipeline import ProjectRun, build_report
from .records import load_project
from .redemption import RedemptionLedger, RedemptionError

__version__ = "1.0.0"

__all__ = [
    "DSLParseError",
    "ParseError",
    "Program",
    "RankDecl",
    "RecordDecl",
    "AggDecl",
    "PublishDecl",
    "parse_source",
    "eval_expr",
    "CompiledProgram",
    "compile_source",
    "audit_algebra",
    "check_associativity",
    "check_commutativity",
    "Board",
    "RankRow",
    "compute_board",
    "segmented_board",
    "segment_consistency",
    "ProjectRun",
    "build_report",
    "load_project",
    "RedemptionLedger",
    "RedemptionError",
    "__version__",
]
