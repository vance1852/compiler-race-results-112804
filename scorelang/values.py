"""精确数值、规范 JSON 与指纹工具。"""

from __future__ import annotations

import hashlib
import json
from fractions import Fraction
from typing import Any


def as_fraction(value: Any) -> Fraction:
    """把 int/float/str/Fraction 统一成精确分数；字符串支持 ``"7/4"`` 与小数。"""
    if isinstance(value, Fraction):
        return value
    if isinstance(value, bool):
        return Fraction(int(value))
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, float):
        # 只把明确给出的浮点（如测试字面量）转成其精确二进制值不合适；
        # 语言内数字一律从源码字符串解析，这里走 decimal 字符串路径。
        return Fraction(repr(value))
    if isinstance(value, str):
        text = value.strip()
        if "/" in text:
            num, den = text.split("/", 1)
            return Fraction(int(num.strip()), int(den.strip()))
        return Fraction(text)
    raise TypeError(f"无法转成 Fraction: {type(value)!r}")


def jsonable(value: Any) -> Any:
    """把引擎对象转成可 ``json.dump`` 的结构；Fraction 能整除时输出整数。"""
    if isinstance(value, Fraction):
        if value.denominator == 1:
            return value.numerator
        return f"{value.numerator}/{value.denominator}"
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, str)) or value is None:
        return value
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [jsonable(v) for v in value]
    if hasattr(value, "to_dict"):
        return jsonable(value.to_dict())
    if hasattr(value, "__dict__"):
        return {k: jsonable(v) for k, v in vars(value).items() if not k.startswith("_")}
    raise TypeError(f"不可 JSON 序列化: {type(value)!r}")


def canonical_dumps(value: Any) -> str:
    """确定性 JSON 文本：键排序、无空白、Fraction 规范化。"""
    return json.dumps(jsonable(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def fingerprint(value: Any, length: int = 16) -> str:
    """对任意可规范化对象计算 sha256 指纹（默认截 16 位）。"""
    digest = hashlib.sha256(canonical_dumps(value).encode("utf-8")).hexdigest()
    return digest[:length] if length else digest


def fraction_text(value: Fraction) -> str:
    """报告里展示分数：整数原样，否则 ``分子/分母``。"""
    return str(value.numerator) if value.denominator == 1 else f"{value.numerator}/{value.denominator}"
