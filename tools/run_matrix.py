"""逐例子进程 + 超时跑压测矩阵，单例卡死不会拖垮整批。

    .venv-cv/Scripts/python.exe tools/run_matrix.py            # 全量
    .venv-cv/Scripts/python.exe tools/run_matrix.py 18         # 从第 18 例开始
    .venv-cv/Scripts/python.exe tools/run_matrix.py --one 18   # 只跑第 18 例
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import stress_sketch as S  # noqa: E402

TIMEOUT = 45  # 单例上限：正常 0.1s 内，超时说明链路里有死循环


def run_one(index: int) -> str:
    """子进程里只跑一例，把结果打成 JSON 单行。"""
    S._disable_ocr()
    family, label, params = S.CASES[index]
    t0 = time.time()
    try:
        result = S.evaluate(S.render(**params))
        result["elapsed"] = round(time.time() - t0, 2)
        result["family"], result["label"] = family, label
        return json.dumps(result, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001
        return json.dumps(
            {"family": family, "label": label, "shape": "-", "edge": "-", "ir": "异常",
             "code": type(exc).__name__, "detail": str(exc)[:120],
             "elapsed": round(time.time() - t0, 2)},
            ensure_ascii=False,
        )


def main() -> int:
    if "--one" in sys.argv:
        print(run_one(int(sys.argv[sys.argv.index("--one") + 1])))
        return 0

    start = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 0
    rows = []
    for index in range(start, len(S.CASES)):
        family, label, _ = S.CASES[index]
        try:
            proc = subprocess.run(
                [sys.executable, __file__, "--one", str(index)],
                cwd=str(ROOT), capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=TIMEOUT,
            )
            payload = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
            result = json.loads(payload) if payload.startswith("{") else {
                "shape": "-", "edge": "-", "ir": "崩溃", "code": "NoOutput",
                "detail": (proc.stderr or "")[-120:], "elapsed": TIMEOUT,
            }
        except subprocess.TimeoutExpired:
            result = {"shape": "-", "edge": "-", "ir": "卡死", "code": "Timeout",
                      "detail": f"超过 {TIMEOUT}s 未返回", "elapsed": TIMEOUT}
        ok = all(result.get(k) == "OK" for k in ("shape", "edge", "ir", "code"))
        result["verdict"] = "OK" if ok else "FAIL"
        result["index"] = index
        rows.append(result)
        print(
            f"[{index:2d}] {family}/{label}: 形状={result['shape'][:22]:22s} "
            f"连线={result['edge'][:10]:10s} IR={result['ir'][:6]:6s} "
            f"代码={result['code'][:14]:14s} {result['verdict']} "
            f"({result['elapsed']}s) {result['detail'][:40]}",
            flush=True,
        )

    total = len(rows)
    failed = sum(1 for r in rows if r["verdict"] == "FAIL")
    print(f"\n合计 {total} 例，失败 {failed}，通过率 {(total - failed) / total:.0%}")
    # logs/ 是运行产物、不入库：干净检出（CI）里没有这个目录，不建就直接 FileNotFoundError，
    # 会让"26 例全过"以退出码 1 收场。先建目录再写。
    (ROOT / "logs").mkdir(parents=True, exist_ok=True)
    (ROOT / "logs" / "matrix_result.json").write_text(
        json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
