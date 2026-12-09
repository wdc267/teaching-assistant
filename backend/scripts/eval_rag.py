"""教材检索评测（附录 B4.6 / A35）。

用法（在 backend/ 下，先用 ingest_textbook 建好索引）：
    uv run python -m scripts.eval_rag --db sqlite+aiosqlite:///./data/rag.db

JSONL 每行：{"query": "...", "section_no": "3.2.2"}，section_no 可为列表。
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlmodel.ext.asyncio.session import AsyncSession

from app.config import get_settings
from app.db import session as db_session
from app.db.session import create_engine
from app.llm import embeddings
from app.services import knowledge


def load_queries(path: Path) -> list[dict]:
    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        rows.append(json.loads(line))
    return rows


async def run(args: argparse.Namespace) -> int:
    engine = create_engine(args.db)
    db_session.SessionFactory = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )
    settings = get_settings()
    settings.rag_top_k = args.top_k
    settings.rag_min_match_terms = args.min_match_terms
    if args.no_vector:
        settings.embedding_base_url = ""
        settings.embedding_model = ""
    vector_on = embeddings.is_configured(settings)

    queries = load_queries(Path(args.queries))
    hits = 0
    empties = 0
    failures: list[str] = []

    try:
        for row in queries:
            query = str(row.get("query") or "").strip()
            raw_expected = row.get("section_no")
            expected = (
                {str(x) for x in raw_expected}
                if isinstance(raw_expected, list)
                else {str(raw_expected)}
            )
            refs = await knowledge.search(query, settings)
            if not refs:
                empties += 1
            got = [r.section_no for r in refs]
            if not expected:
                # 负例：无关问题应返回空
                if not refs:
                    hits += 1
                else:
                    failures.append(f"- {query} → {got}（期望空）")
                continue
            if expected & set(got):
                hits += 1
            else:
                failures.append(
                    f"- {query} → {got or '空'}（期望 {sorted(expected)}）"
                )
    finally:
        await engine.dispose()

    total = len(queries)
    rate = hits / total if total else 0.0
    mode = f"FTS + embedding（{settings.embedding_model}）" if vector_on else "FTS-only"
    print(f"检索模式：{mode}")
    print(f"hit@{args.top_k}: {hits}/{total} ({rate:.1%})，空结果 {empties}/{total}")
    if failures:
        print("未命中：")
        print("\n".join(failures))
    return 0 if rate >= args.target else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="评测教材检索命中率")
    parser.add_argument(
        "--db", default="sqlite+aiosqlite:///./data/rag.db", help="入库后的 SQLite URL"
    )
    parser.add_argument("--queries", default="tests/data/rag_eval.jsonl")
    parser.add_argument("--top-k", type=int, default=4)
    parser.add_argument("--min-match-terms", type=int, default=2)
    parser.add_argument(
        "--no-vector", action="store_true", help="强制 FTS-only，便于对比评测"
    )
    parser.add_argument("--target", type=float, default=0.8)
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
