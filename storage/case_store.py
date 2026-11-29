"""验收用例的落盘格式（B18 续）—— 一个 `.cases.json` 装一组「输入 → 期望输出」。

## 为什么需要文件

页面上手写的用例最多 8 行。真实业务动辄几十组（各种边界、各种反例），
而用例的价值恰恰在**数量**上：写得越全，`已验证` 才越有意义（见 ``docs/已知边界.md`` #67）。
手写 30 行在界面上既卡又改不动，所以给一个纯文本格式：能手写、能进版本库、能手改、
能在命令行直接跑。

## 文件长什么样

```json
{
  "version": 1,
  "graph": "用户中心",
  "cases": [
    {"label": "密码够长", "inputs": {"user": "alice", "pwd": "abcdefgh"}, "expect": "注册成功"},
    {"label": "密码太短", "inputs": {"user": "alice", "pwd": "abc"}, "expect": "密码太短"},
    {"label": "覆盖 …False 分支", "inputs": {"pwd": "a"}, "expect": "", "origin": "witness"}
  ]
}
```

``origin`` 可选（``user`` 自己写的 / ``witness`` 系统补的 / ``trial`` 试跑），**只在不是
``user`` 时写出来** —— 它是给覆盖看板分账用的：``分支 4/4 走到`` 里有多少是系统按没走到的
分支挑的输入，用户有权知道（见 ``docs/已知边界.md`` #81）。缺省当 ``user``：宁可少标一条，
也不把用户自己想出来的用例说成机器补的。写成别的值直接报错 —— 那不是"标错了"，是"以为标上了"。

顶层的 ``version`` / ``graph`` / ``note`` 都只为"人看懂"服务，解析时忽略
（``version`` 存在且不是 1 时报错——那是另一套格式，不能猜）。
也接受**裸数组**（``[{"inputs": …}, …]``），因为那份文件多半是脚本生成的。

## 三条硬规矩

1. **读不懂就报错，不猜**：错在哪一条、哪个字段，消息里要说清楚。
   悄悄跳过一条的后果是"导入了 30 条、跑了 29 条"，而用户以为验全了。
2. **空的用例文件算错**：0 条用例导进去，用户会以为"导成功了"，
   实际什么都没验。这种"看起来成功的空动作"是这个项目一直在防的东西。
3. **``expect`` 只收字符串和数字**：``true`` / ``false`` 明确报错，让他写「真」「假」。
   因为判定口径是"显示成什么样就写什么样"（``docs/已知边界.md`` #70），
   布尔输出在界面上显示为「真」，写 ``true`` 永远不可能命中，留着它等于留个坑。
"""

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

#: 用例文件后缀。与图文件 ``.flow.json`` 一样走"双后缀"，一眼能看出装的是什么。
CASE_SUFFIX = ".cases.json"

#: 一个文件最多装多少条。拦住"误把一个日志文件当用例导进来"这种事，
#: 也顺手给页面一个明确的拒绝理由（比悄悄截断诚实）。
MAX_CASES = 200

#: 能读懂的格式版本。别的版本是另一套字段，不能猜。
_VERSION = 1


class CaseFileError(ValueError):
    """用例文件读不懂。消息是给人看的，必须能指到"第几条、哪个字段"。"""


# ---------------------------------------------------------------- 解析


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

    # 「没写 inputs / expect 字段」与「写了但是 null」都当空，但字段名要认全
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


# ---------------------------------------------------------------- 落盘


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
        # 只在"不是人写的"时才写出来：文件干净，人改的时候也不会被一堆 user 呛到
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
