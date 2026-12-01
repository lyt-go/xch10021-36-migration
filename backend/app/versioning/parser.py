"""存量文本输入参数解析。

历史参数是按行书写的手填文本，形如 ``wind_speed=12.5``，其中夹杂历史
简写（如 ``ws=12.5`` 或更口语化的 ``风速 12.5``）。解析规则：

* 已知简写按词典展开为规范参数键，并保留原始行作为证据；
* 无法解析的简写/行**不替换成任何默认值**，而是原样保留并生成一条缺项，
  交由对应责任方处理；
* 已验证场次的原始输入文本与验证日期整体保留，解析结果永远不回写覆盖原文。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.versioning.models import OWNER_GOVERNANCE, REQUIRED_PARAM_KEYS

# 行内「键 / 值」允许的分隔写法。
_SEPARATORS = ("=", "：", ":")


@dataclass
class ParsedLine:
    line_no: int
    raw: str
    key: str | None = None        # 规范化后的参数键；无法解析时为 None
    value: Any = None
    shorthand: str | None = None  # 命中的历史简写原文
    resolved: bool = False


@dataclass
class ParseResult:
    parameters: dict[str, Any] = field(default_factory=dict)
    lines: list[dict[str, Any]] = field(default_factory=list)
    gaps: list[dict[str, Any]] = field(default_factory=list)


def _split_line(line: str) -> tuple[str, str] | None:
    for sep in _SEPARATORS:
        if sep in line:
            key, value = line.split(sep, 1)
            return key.strip(), value.strip()
    # 兼容「风速 12.5」这种空格分隔的手填写法。
    parts = line.split()
    if len(parts) >= 2:
        return parts[0].strip(), parts[-1].strip()
    return None


def _coerce_value(text: str) -> Any:
    try:
        number = float(text)
    except ValueError:
        return text
    return int(number) if number.is_integer() else number


def parse_legacy_text(raw_text: str, shorthand: dict[str, str]) -> ParseResult:
    """把存量文本解析成结构化参数与缺项清单。

    ``shorthand`` 是 ``{简写原文: 规范参数键}`` 词典。无法解析时只产生缺项，
    绝不填入默认值，保证缺项版本不会被当成可执行输入参与运行。
    """
    result = ParseResult()
    for line_no, raw_line in enumerate(raw_text.splitlines(), start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        parsed = ParsedLine(line_no=line_no, raw=stripped)
        split = _split_line(stripped)
        if split is None:
            parsed.key = None
        else:
            token, value_text = split
            parsed.value = _coerce_value(value_text)
            if token in shorthand:
                parsed.key = shorthand[token]
                parsed.shorthand = token
                parsed.resolved = True
            elif token in REQUIRED_PARAM_KEYS:
                parsed.key = token
                parsed.resolved = True
            else:
                parsed.key = None  # 未知简写：不猜测、不默认
        result.lines.append({
            "line_no": parsed.line_no,
            "raw": parsed.raw,
            "key": parsed.key,
            "value": parsed.value,
            "shorthand": parsed.shorthand,
            "resolved": parsed.resolved,
        })
        if parsed.resolved and parsed.key is not None:
            result.parameters[parsed.key] = parsed.value
        else:
            result.gaps.append({
                "code": "UNRESOLVED_SHORTHAND",
                "owner": OWNER_GOVERNANCE,
                "line_no": parsed.line_no,
                "raw_line": parsed.raw,
                "detail": "历史简写无法解析，已保留原文，未替换为默认值",
            })
    for key in REQUIRED_PARAM_KEYS:
        if key not in result.parameters:
            result.gaps.append({
                "code": "MISSING_REQUIRED",
                "owner": OWNER_GOVERNANCE,
                "line_no": None,
                "raw_line": None,
                "detail": f"缺少必备参数 {key}",
            })
    return result
