"""Учет отдельного раунда проверки при ручном запуске навыка."""

import argparse
import sys

import _ws


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("map", "doc-map", "docs"))
    parser.add_argument("round", type=int)
    parser.add_argument("--prepare", action="store_true", help="подготовить объем проверки документации")
    args = parser.parse_args()
    ws = _ws.root()
    sys.path.insert(0, str(ws / "tools"))
    from pipeline import reviews

    if args.prepare:
        if args.kind != "docs":
            parser.error("--prepare используется с этапом docs")
        scope = reviews.prepare_docs(ws, args.round)
        print(f"work/review/rounds/round-{args.round}-scope.json")
        return 2 if scope["issues"] else 0

    result = reviews.record(ws, args.kind, args.round)
    report = reviews.directory(ws, args.kind) / f"round-{args.round}.md"
    print(report.relative_to(ws))
    return 2 if result["error"] else int(bool(result["pending"]))


if __name__ == "__main__":
    sys.exit(main())
