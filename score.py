#!/usr/bin/env python3
"""scorelang 顶层入口：``python3 score.py demo``。

等价于 ``python3 -m scorelang``。
"""

from scorelang.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
