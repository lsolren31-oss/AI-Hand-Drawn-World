
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from engines.blueprint import Case
from engines.coverage import ORIGIN_USER, ORIGINS

__all__ = [
    "CASE_SUFFIX",
    "MAX_CASES",
    "CaseFileError",
    "dump_cases",
    "load_cases",
    "parse_cases",
    "save_cases",
]

CASE_SUFFIX = ".cases.json"

MAX_CASES = 200

#: 能读懂的格式版本。别的版本是另一套字段，不能猜。
_VERSION = 1


class CaseFileError(ValueError):
    """用例文件读不懂。消息是给人看的，必须能指到"第几条、哪个字段"。"""




def _coerce_expect(raw: Any, where: str) -> str:
    """期望值：字符串原样收，数字转成文本，布尔与容器一律报错。"""
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, bool):  # 必须排在 int 前面：bool 是 int 的子类
        raise CaseFileError(
            f"{where}的 expect 写成了 {str(raw).lower()}。"
            "判定口径是「显示成什么样就写什么样」，布尔输出在界面上是「真」/「假」，"
            "所以这里要写「真」或「假」。"
        )
    if isinstance(raw, int | float):
        return str(raw)
    raise CaseFileError(f"{where}的 expect 只能是字符串或数字，收到 {type(raw).__name__}")


def _coerce_inputs(raw: Any, where: str) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise CaseFileError(
            f"{where}的 inputs 必须是键值对（形如 {{「user」: 「alice」}}），"
            f"收到 {type(raw).__name__}"
        )
    return dict(raw)


def _coerce_one(raw: Any, index: int) -> Case:
    where = f"第 {index} 条用例"
    if not isinstance(raw, dict):
        raise CaseFileError(f"{where} 应该是对象，收到 {type(raw).__name__}")

    unknown = set(raw) - {"inputs", "expect", "label", "note", "origin"}
    if unknown:
        names = "、".join(sorted(unknown))
        raise CaseFileError(
            f"{where} 有认不得的字段：{names}。只认 inputs / expect / label / origin"
            "（写错字段名的用例会跑成「什么都不验」，所以这里直接报错）"
        )

    label = raw.get("label") or ""
    if not isinstance(label, str):
        raise CaseFileError(f"{where}的 label 必须是字符串")
    return Case(
        inputs=_coerce_inputs(raw.get("inputs"), where),
        expect=_coerce_expect(raw.get("expect"), where),
        label=label.strip(),
        origin=_coerce_origin(raw.get("origin"), where),
    )


def _coerce_origin(raw: Any, where: str) -> str:
    """``origin`` 只认三个值。缺省当 ``user``，写错直接报错（不猜、不悄悄改成默认）。"""
    if raw is None or raw == "":
        return ORIGIN_USER
    text = str(raw).strip()
    if text in ORIGINS:
        return text
    raise CaseFileError(
        f"{where}的 origin 写成了 {raw!r}，只认 {' / '.join(ORIGINS)}。"
        "它标记「这组输入是谁挑的」，写错了覆盖看板的分账就是假的。"
    )


def parse_cases(text: str) -> list[Case]:
    """JSON 文本 → ``Case`` 列表。**读不懂就抛 ``CaseFileError``，不猜。**

    ``json.JSONDecodeError`` 自带行列号，转成"第几行第几列"比"解析失败"有用得多——
    这类文件多半是手改出来的，一个逗号就能坏。
    """
    raw = (text or "").strip()
    if not raw:
        raise CaseFileError("用例文件是空的（一个字节都没有）")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise CaseFileError(f"不是合法 JSON：第 {exc.lineno} 行第 {exc.colno} 列 {exc.msg}") from exc

    if isinstance(payload, dict):
        if "version" in payload and payload["version"] != _VERSION:
            raise CaseFileError(
                f"用例文件版本是 {payload['version']!r}，这个版本只认 {_VERSION}"
                "（别的版本字段含义可能不同，猜不如报错）"
            )
        if "cases" not in payload:
            raise CaseFileError("顶层对象里没有 cases 字段（要么给 cases 数组，要么直接给数组）")
        items = payload["cases"]
        if not isinstance(items, list):
            raise CaseFileError(f"cases 应该是数组，收到 {type(items).__name__}")
    elif isinstance(payload, list):
        items = payload
    else:
        raise CaseFileError(f"顶层应该是对象或数组，收到 {type(payload).__name__}")

    if not items:
        raise CaseFileError("这个文件里一条用例都没有 —— 导进去什么都不会验，先写几条再来")
    if len(items) > MAX_CASES:
        raise CaseFileError(f"一个文件最多 {MAX_CASES} 条用例，这个文件有 {len(items)} 条（拆成几个文件）")

    return [_coerce_one(item, index) for index, item in enumerate(items, start=1)]




def dump_cases(cases: list[Case], *, graph_name: str = "") -> str:
    """``Case`` 列表 → JSON 文本（人能读、能手改、能进版本库）。

    ``graph_name`` 只写进注释性字段，解析时不依赖它 —— 把用例绑到图上会让人
    "换一张图就不能用了"，而同样一组输入在两张图上跑本来就是合理需求。
    """
    rows: list[dict[str, Any]] = []
    for item in cases:
        row: dict[str, Any] = {}
        if item.label.strip():
            row["label"] = item.label.strip()
        row["inputs"] = dict(item.inputs)
        row["expect"] = item.expect
        if item.origin and item.origin != ORIGIN_USER:
            row["origin"] = item.origin
        rows.append(row)

    payload: dict[str, Any] = {"version": _VERSION}
    if graph_name.strip():
        payload["graph"] = graph_name.strip()
    payload["cases"] = rows
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def load_cases(path: str | Path) -> list[Case]:
    """读一个用例文件。文件不存在 / 读不动由 ``OSError`` 报，内容有问题由 ``CaseFileError`` 报。"""
    return parse_cases(Path(path).read_text(encoding="utf-8"))


def save_cases(path: str | Path, cases: list[Case], *, graph_name: str = "") -> str:
    """写用例文件，返回写入的路径。

    目录不存在就建（用户常写 ``out/我的用例.cases.json``）；后缀不强制，
    但 ``.cases.json`` 能让它和图文件一眼区分开。
    """
    target = Path(path)
    if target.suffix.lower() != ".json":
        target = target.with_name(target.name + ".json")
    if not cases:
        # 空文件写出去，下次导入会被 parse_cases 拒掉 —— 与其留个坑，不如现在就说
        raise CaseFileError("没有用例可写（至少写一条）")
    if len(cases) > MAX_CASES:
        raise CaseFileError(f"一个文件最多 {MAX_CASES} 条用例，这里有 {len(cases)} 条")

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(dump_cases(cases, graph_name=graph_name), encoding="utf-8", newline="\n")
    return str(target)
