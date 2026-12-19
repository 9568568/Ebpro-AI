"""Offline EasyBuilder Pro V6.10.02 knowledge base reader & search engine."""
from __future__ import annotations

from itertools import chain
from pathlib import Path

if __package__:
    from .runtime_paths import bundle_root, knowledge_dir
else:
    from runtime_paths import bundle_root, knowledge_dir

ROOT = bundle_root()
DEFAULT_KB_ROOT = knowledge_dir()


def _extract_meta(path: Path) -> str:
    title = path.stem
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return title
    for line in lines[:25]:
        stripped = line.strip()
        if stripped.startswith("# "):
            return stripped[2:].strip()
    return title


def _resolve_doc(kb_root: Path, rel_path: str) -> Path:
    if not isinstance(rel_path, str) or not rel_path.strip():
        raise ValueError("path 必须是非空相对路径，例如 references/objects.md。")
    root = kb_root.resolve()
    target = (root / rel_path).resolve()
    example = target.parent == root / "examples" / "blocks" and target.suffix == ".json"
    if not target.is_relative_to(root) or not target.is_file() or not (example or target.suffix.casefold() == ".md"):
        raise ValueError(f"找不到本地知识库文档：{rel_path}")
    return target


def list_docs(kb_root: Path | None = None) -> dict:
    root = (kb_root or DEFAULT_KB_ROOT).resolve()
    if not root.is_dir():
        return {"available": False, "count": 0, "docs": []}
    docs = []
    examples = (root / "examples" / "blocks").glob("*.json")
    for path in sorted(chain(root.rglob("*.md"), examples)):
        if not path.resolve().is_relative_to(root):
            continue
        rel = path.relative_to(root).as_posix()
        docs.append({
            "path": rel,
            "title": _extract_meta(path),
            "bytes": path.stat().st_size,
        })
    return {
        "available": True,
        "count": len(docs),
        "docs": docs,
    }


def search_docs(query: str, *, limit: int = 8, kb_root: Path | None = None) -> dict:
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query 必须是非空检索关键词。")
    limit = max(1, min(30, int(limit)))
    root = (kb_root or DEFAULT_KB_ROOT).resolve()
    if not root.is_dir():
        return {"available": False, "query": query, "count": 0, "hits": []}

    normalized = query.strip().casefold()
    aliases = {"数值输入": "numeric", "数值显示": "numeric", "numeric input": "numeric",
               "numeric display": "numeric", "位状态灯": "bit_lamp", "位指示灯": "bit_lamp",
               "bit lamp": "bit_lamp"}
    # The verified index headings are also the bilingual search vocabulary.
    index = root / "references" / "objects.md"
    if index.is_file():
        with index.open(encoding="utf-8") as source:
            for line in source:
                if line.startswith("## 手册可查"):
                    break
                if line.startswith("### ") and line.rstrip().endswith("`"):
                    names = line[4:].strip().split(" · ")
                    if len(names) == 3:
                        canonical = names[2].strip("`")
                        for label in [*names[0].split("、"), names[1]]:
                            aliases[label.casefold()] = canonical
    normalized = aliases.get(normalized, normalized)
    terms = tuple(dict.fromkeys(normalized.split()))
    scored = []
    partial = []
    for path in sorted(root.rglob("*.md")):
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        rel = path.relative_to(root).as_posix()
        title = _extract_meta(path)
        lower_rel = rel.casefold()
        exact_count = 0
        file_partial = []
        for line_no, line in enumerate(lines, 1):
            low = line.casefold()
            hits = [term for term in terms if term in low]
            if not hits:
                continue
            ctx_start = max(0, line_no - 2)
            ctx_end = min(len(lines), line_no + 2)
            snippet = "\n".join(lines[ctx_start:ctx_end]).strip()
            if all(term in low or term in lower_rel for term in terms):
                score = len(hits) * 10 + (5 if line.lstrip().startswith("#") else 0)
                if rel == "references/objects.md" and line.startswith("### ") and any(
                        f"`{term}`" in low for term in terms):
                    score += 20
                scored.append(((-score,), rel, line_no, title, snippet))
                exact_count += 1
                if exact_count == 3:
                    break
            elif len(terms) > 1 and not scored:
                frequency = sum(low.count(term) for term in hits)
                file_partial.append(((-len(hits), -frequency), rel, line_no, title, snippet))
        if not scored:
            partial.extend(sorted(file_partial)[:3])

    hits = [
        {
            "path": rel,
            "line": line_no,
            "title": title,
            "snippet": snippet,
        }
        for _score, rel, line_no, title, snippet in sorted(scored or partial)[:limit]
    ]
    return {
        "available": True,
        "query": query,
        "count": len(hits),
        "hits": hits,
    }


def read_doc(rel_path: str, *, start_line: int = 1, max_lines: int = 200, kb_root: Path | None = None) -> dict:
    root = (kb_root or DEFAULT_KB_ROOT).resolve()
    target = _resolve_doc(root, rel_path)
    start_line = max(1, int(start_line))
    max_lines = max(1, min(500, int(max_lines)))
    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    end_line = min(len(lines), start_line + max_lines - 1)
    content = "\n".join(lines[start_line - 1:end_line])
    return {
        "path": target.relative_to(root).as_posix(),
        "title": _extract_meta(target),
        "start_line": start_line,
        "end_line": end_line,
        "total_lines": len(lines),
        "content": content,
    }


def query_docs(query: str = '', doc_name: str | None = None, *, kb_root: Path | None = None):
    if doc_name is not None:
        root=(kb_root or DEFAULT_KB_ROOT).resolve()
        target=_resolve_doc(root,doc_name)
        content=target.read_text(encoding='utf-8',errors='replace')
        lines=len(content.splitlines())
        return dict(path=target.relative_to(root).as_posix(),title=_extract_meta(target),
                    start_line=1,end_line=lines,total_lines=lines,content=content)
    return search_docs(query,kb_root=kb_root) if query.strip() else list_docs(kb_root=kb_root)
