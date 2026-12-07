"""Вызов модели: один запрос - один JSON по схеме. Учет времени, токенов и стоимости каждого вызова.

Бэкенд выбирается переменной DOC_LLM: claude (Claude Code CLI, по умолчанию) или codex (Codex CLI). Модель - DOC_MODEL
или DOC_MODEL_<ЭТАП> (для claude по умолчанию sonnet на черновике и release notes, haiku на переводе правок, для codex - gpt-6-luna). Ответы кэшируются по тексту запроса: повторный запуск в той же
папке не тратит вызовы на уже полученные ответы.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

CODEX_APP = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"
TIMEOUT = int(os.environ.get("DOC_LLM_TIMEOUT", "600"))
_lock = threading.Lock()


class LLMError(Exception):
    pass


class LimitError(Exception):
    """Исчерпан лимит модели (подписки или API). Прогон останавливается: продолжать без модели - значит записать
    неполный результат. Полученные ответы остаются в кэше, повторный запуск в той же папке их не повторяет."""


LIMIT_RE = re.compile(r"hit your .{0,40}limit|usage limit|rate.?limit|limit reached|quota", re.I)


def backend() -> str:
    name = os.environ.get("DOC_LLM")
    if name:
        return name
    return "claude" if shutil.which("claude") else "codex"


# модели по умолчанию: решения, английский черновик и release notes - sonnet (решения стабильнее, сведение ближе к
# техпису, и без долгого рассуждения это быстрее), перевод правок - haiku
DEFAULT_MODELS = {"claude": {"draft": "sonnet", "rn": "sonnet", "": "haiku"}, "codex": {"": "gpt-6-luna"}}


def model(stage: str = "") -> str:
    """Модель этапа: DOC_MODEL_<ЭТАП> (например DOC_MODEL_DRAFT), иначе DOC_MODEL, иначе модель по умолчанию."""
    d = DEFAULT_MODELS.get(backend(), {})
    return (os.environ.get(f"DOC_MODEL_{stage.upper()}") if stage else None) or os.environ.get("DOC_MODEL") \
        or d.get(stage) or d.get("", "")


def _codex_bin() -> str:
    return shutil.which("codex") or CODEX_APP


def _claude(instruction: str, payload: str, schema: Dict[str, Any], cwd: str, effort: str = "", mdl: str = "") -> Dict[str, Any]:
    cmd = ["claude", "-p", "--model", mdl or model(), "--output-format", "json", "--tools", "", "--json-schema", json.dumps(schema),
           "--system-prompt", instruction, "--no-session-persistence", "--strict-mcp-config"] + (["--effort", effort] if effort else [])
    run = subprocess.run(cmd, input=payload, text=True, capture_output=True, cwd=cwd, timeout=TIMEOUT)
    try:
        out = json.loads(run.stdout)
    except ValueError:
        raise LLMError(f"claude: нет JSON в ответе (код {run.returncode}): {run.stderr[-500:] or run.stdout[-500:]}")
    if out.get("is_error") or out.get("structured_output") is None:
        msg = str(out.get("result"))[:300]
        if LIMIT_RE.search(msg) or out.get("api_error_status") == 429:
            raise LimitError(f"claude: {msg}")
        raise LLMError(f"claude: {out.get('subtype')} {msg}")
    u = out.get("usage", {})
    return {"answer": out["structured_output"],
            "usage": {"input": u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0) + u.get("cache_read_input_tokens", 0),
                      "output": u.get("output_tokens", 0), "cost_usd": out.get("total_cost_usd", 0.0),
                      "thinking": (u.get("output_tokens_details") or {}).get("thinking_tokens", 0), "turns": out.get("num_turns", 1)}}


def _codex(instruction: str, payload: str, schema: Dict[str, Any], cwd: str, effort: str = "", mdl: str = "") -> Dict[str, Any]:
    sp, op = Path(cwd) / "schema.json", Path(cwd) / "answer.json"
    sp.write_text(json.dumps(schema), encoding="utf-8")
    cmd = [_codex_bin(), "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only", "-m", mdl or model(),
           "-c", f'model_reasoning_effort="{effort or "low"}"', "--output-schema", str(sp), "-o", str(op), "-"]
    run = subprocess.run(cmd, input=instruction + "\n\n" + payload, text=True, capture_output=True, cwd=cwd, timeout=TIMEOUT)
    if run.returncode != 0 or not op.is_file():
        if LIMIT_RE.search(run.stderr[-2000:]):
            raise LimitError(f"codex: {run.stderr[-300:]}")
        raise LLMError(f"codex: код {run.returncode}: {run.stderr[-500:]}")
    m = re.search(r"tokens used\s*\n?\s*([\d,]+)", run.stderr)
    total = int(m.group(1).replace(",", "")) if m else 0
    return {"answer": json.loads(op.read_text(encoding="utf-8")), "usage": {"input": total, "output": 0, "cost_usd": 0.0}}


class Client:
    """Вызовы одного прогона: кэш ответов и журнал calls.jsonl в папке dir."""

    def __init__(self, dir: Path):
        self.dir = Path(dir)
        (self.dir / "cache").mkdir(parents=True, exist_ok=True)

    def ask(self, stage: str, instruction: str, payload: Any, schema: Dict[str, Any], tries: int = 2,
            effort: str = "") -> Dict[str, Any]:
        """effort - глубина рассуждения модели (low, medium, high): для механических этапов (перевод, сведение) low
        сокращает время и токены без потери качества."""
        effort = os.environ.get("DOC_EFFORT", effort)
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, indent=1)
        mdl = model({"retry": "draft"}.get(stage.split("_")[0], stage.split("_")[0]))
        key = hashlib.sha256("\n".join([backend(), mdl, effort, instruction, json.dumps(schema), text]).encode()).hexdigest()[:24]
        cached = self.dir / "cache" / f"{stage}-{key}.json"
        if cached.is_file():
            return json.loads(cached.read_text(encoding="utf-8"))["answer"]
        last: Optional[Exception] = None
        for attempt in range(tries):
            start = time.monotonic()
            try:
                with tempfile.TemporaryDirectory() as cwd:
                    res = (_claude if backend() == "claude" else _codex)(instruction, text, schema, cwd, effort, mdl)
            except LimitError as e:
                self._log({"stage": stage, "ok": False, "error": str(e)[:300], "seconds": round(time.monotonic() - start, 1)})
                raise
            except (LLMError, subprocess.TimeoutExpired, ValueError) as e:
                last = e
                self._log({"stage": stage, "ok": False, "error": str(e)[:300], "seconds": round(time.monotonic() - start, 1)})
                continue
            res["seconds"] = round(time.monotonic() - start, 1)
            cached.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
            self._log({"stage": stage, "ok": True, "seconds": res["seconds"], "chars_in": len(instruction) + len(text),
                       **res["usage"], "model": mdl, "backend": backend(), "effort": effort})
            return res["answer"]
        raise LLMError(f"{stage}: {last}")

    def _log(self, row: Dict[str, Any]) -> None:
        with _lock, (self.dir / "calls.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def totals(dir: Path) -> Dict[str, Any]:
    """Сводка по журналу вызовов: число, время, токены, стоимость - всего и по этапам."""
    p = Path(dir) / "calls.jsonl"
    rows = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.is_file() else []
    out: Dict[str, Any] = {"calls": 0, "failed": 0, "seconds": 0.0, "input": 0, "output": 0, "cost_usd": 0.0, "stages": {},
                           "models": sorted({r["model"] for r in rows if r.get("model")})}
    for r in rows:
        st = out["stages"].setdefault(r["stage"], {"calls": 0, "failed": 0, "seconds": 0.0, "input": 0, "output": 0, "cost_usd": 0.0})
        for d in (out, st):
            if r.get("ok"):
                d["calls"] += 1
                d["input"] += r.get("input", 0)
                d["output"] += r.get("output", 0)
                d["cost_usd"] = round(d["cost_usd"] + r.get("cost_usd", 0.0), 4)
            else:
                d["failed"] += 1
            d["seconds"] = round(d["seconds"] + r.get("seconds", 0.0), 1)
    return out
