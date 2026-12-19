"""report.md: counts and positions only -- never the original text."""

from __future__ import annotations

from collections import Counter

from .pipeline import Analysis, RedactResult

REASONS = {
    "import_path": "import 路徑",
    "attribute_access": "屬性存取（L2 不替換，L3 才會連同屬性名一起換）",
    "serialization_key": "序列化 key（物件或字典的 key）",
    "export_name": "__all__ / __slots__ 名稱",
    "pragma": "工具指令註解（如 noqa、eslint、@ts-）",
    "high_entropy": "高熵字串（雜湊、金鑰、base64）",
    "pattern_mixed": "regex 語法把詞拆開了，整個節點跳過",
    "not_in_level": "L1 不替換字串",
}


def _lines(items, fmt):
    return [fmt(i) for i in items] or ["- 無"]


def scan_report(an: Analysis, det: dict) -> str:
    out = ["# coderedact 掃描報告", ""]
    counts = Counter(n["action"] for n in det["nodes"])
    out.append(f"- 檔案：{len(an.files)} 個（不支援 {len(an.unsupported)} 個、無法讀取 {len(an.failed)} 個）")
    out.append(f"- 命中節點：{len(det['nodes'])} 個；會替換 {counts.get('replace', 0)} 個")
    out.append(f"- 被 allow.txt 排除的中文命中：{an.excluded} 次")
    out.append("")
    out.append("## 命中位置")
    out.extend(
        _lines(det["nodes"], lambda n: f"- {n['file']} byte {n['byte_start']}–{n['byte_end']}：{n['kind']}／{n['context']}，{n['action']}")
    )
    out.extend(_common(an))
    return "\n".join(out) + "\n"


def redact_report(res: RedactResult) -> str:
    an, p, m = res.analysis, res.plan, res.mapping
    out = ["# coderedact 替換報告", ""]
    out.append(f"- 等級：{res.level}")
    if res.downgraded_from:
        out.append(f"- **{res.downgraded_from} 驗證沒通過，已自動降級成 {res.level}：字串沒有替換。**")
        out.extend(f"  - {e}" for e in res.validation_errors)
    out.append(f"- 替換：{len(m['occurrences'])} 處，{len(m['entries'])} 個代碼")
    out.append(f"- 被 allow.txt 排除的中文命中：{an.excluded} 次")
    out.append("")
    out.append("## 各檔案")
    per = Counter(o["file"] for o in m["occurrences"])
    kinds: dict[str, Counter] = {}
    for r in p.replacements:
        label = "註解" if r.space == "REDACTED_COMMENT" else ("regex" if r.context == "pattern" else "字串")
        kinds.setdefault(r.file, Counter())[label] += 1
    rows = []
    for rel in sorted(m["files"]):
        detail = "、".join(f"{k} {v}" for k, v in sorted(kinds.get(rel, {}).items()))
        rows.append(f"- {rel}：{per.get(rel, 0)} 處" + (f"（{detail}）" if detail else ""))
    out.extend(rows or ["- 無"])
    out.append("")
    out.append("## 跳過的位置（不可替換）")
    out.extend(_lines(p.skipped, lambda s: f"- {s.file}:{s.line}（{s.kind}）{REASONS.get(s.reason, s.reason)}"))
    out.append("")
    out.append("## uncertain（列給你決定，沒有替換）")
    out.extend(_lines(p.uncertain, lambda s: f"- {s.file}:{s.line}（{s.kind}）"))
    out.append("")
    out.append("## 語意依賴（邏輯取決於字串內容，請 AI 解讀時注意）")
    out.extend(_lines(p.semantic, lambda s: f"- {s.file}:{s.line}" + ("（regex／樣式）" if s.reason == "pattern" else "")))
    out.append("")
    out.append("## 只填 x、無法從 AI 回覆還原的位置")
    fills = [o for o in m["occurrences"] if o.get("fill_only")]
    out.extend(_lines(fills, lambda o: f"- {o['file']} byte {o['out_start']}–{o['out_end']}（{o['code']}）"))
    out.extend(_common(an))
    return "\n".join(out) + "\n"


def _common(an: Analysis) -> list[str]:
    out = ["", "## 沒有處理的檔案"]
    items = [f"- {r}：M1 不支援這種檔案，沒有輸出" for r in an.unsupported]
    items += [f"- {r}：{why}" for r, why in an.failed]
    out.extend(items or ["- 無"])
    if an.warnings:
        out += ["", "## 詞庫警告"] + [f"- {w}" for w in an.warnings]
    return out
