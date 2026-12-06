"""수집된 교열 항목(feedback.yaml) 중 특정 최종 원고(.hwpx)에 해당하는 항목만 필터링하고,
원고 문단 문자 오프셋에 정렬한 뒤 겹치는 구간을 작성자별 줄바꿈으로 병합해 aligned.yaml을 만든다.

usage:
  python src/align.py --manuscript 최종원고.hwpx --orig 조판본.pdf --feedback feedback.yaml \
      --out aligned.yaml [--page N]
"""
import argparse
import os
import re
import sys
import xml.etree.ElementTree as ET
import zipfile

import pymupdf
import yaml
from rapidfuzz import fuzz

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from anchor import PageText, norm

HP_NS = "http://www.hancom.co.kr/hwpml/2011/paragraph"


def _tag_local(tag):
    return tag.split("}", 1)[1] if "}" in tag else tag


def read_hwpx_paragraphs(hwpx_path):
    """Return list of (para_idx, plain_text) for top-level <hp:p> in Contents/section0.xml."""
    with zipfile.ZipFile(hwpx_path) as z:
        root = ET.fromstring(z.read("Contents/section0.xml"))
    paras = []
    idx = 0
    for el in list(root):
        if _tag_local(el.tag) != "p":
            continue
        parts = []
        for run in el:
            if _tag_local(run.tag) != "run":
                continue
            for ch in run:
                if _tag_local(ch.tag) == "t" and ch.text:
                    parts.append(ch.text)
        paras.append((idx, "".join(parts)))
        idx += 1
    return paras


def detect_article_region(paras, orig_doc, forced_page=None):
    """Find which page the manuscript appears on and its bounding rect on that page."""
    nonempty = [t for _, t in paras if len(norm(t)) >= 12]
    sample_phrases = []
    for t in nonempty:
        if len(t) > 10:
            sample_phrases.append(t[:35])
            if len(t) > 80:
                sample_phrases.append(t[len(t) // 2 : len(t) // 2 + 35])
                sample_phrases.append(t[-35:])

    candidate_pages = [forced_page] if forced_page else list(range(1, len(orig_doc) + 1))
    best_pno, best_hits, best_box = None, -1, None

    for pno in candidate_pages:
        pt = PageText(orig_doc[pno - 1])
        hits = 0
        box = None
        for ph in sample_phrases:
            q = norm(ph)
            if len(q) < 8:
                continue
            i = pt.stream.find(q)
            if i >= 0:
                hits += 1
                for r in pt.rects(i, i + len(q)):
                    box = pymupdf.Rect(r) if box is None else (box | r)
        if hits > best_hits:
            best_pno, best_hits, best_box = pno, hits, box

    if best_pno is None or best_hits == 0:
        raise RuntimeError("원고 텍스트를 조판본 PDF에서 찾을 수 없습니다. --page 옵션을 확인해 주세요.")
    return best_pno, best_box


def _norm_with_map(text):
    """Return (norm_str, index_map) where index_map[k] is the raw index in text for norm_str[k]."""
    chars, imap = [], []
    for i, ch in enumerate(text):
        if not ch.isspace() and ch != "\u00ad":
            chars.append(ch)
            imap.append(i)
    return "".join(chars), imap


def match_in_manuscript(paras, quote, context, min_score=78):
    """Locate quote (or best sub-phrase from context) in manuscript paragraphs.
    Returns (para_idx, start_raw, end_raw, matched_text) or None.
    """
    candidates = []
    q = (quote or "").strip()
    if len(norm(q)) >= 2:
        candidates.append(("quote", q))
    ctx = (context or "").strip()
    if len(norm(ctx)) >= 6:
        # Also try sliding slices of context if quote is empty (sticky note)
        candidates.append(("context", ctx))

    # 1. Exact whitespace-normalized match on quote first
    if q and len(norm(q)) >= 2:
        qn = norm(q)
        exact_hits = []
        for pidx, ptxt in paras:
            pn, imap = _norm_with_map(ptxt)
            pos = pn.find(qn)
            if pos >= 0:
                s = imap[pos]
                e = imap[pos + len(qn) - 1] + 1
                # Score with context if multiple hits
                cscore = fuzz.partial_ratio(norm(ctx), pn) if ctx else 100
                exact_hits.append((cscore, pidx, s, e, ptxt[s:e]))
        if exact_hits:
            exact_hits.sort(reverse=True)
            _, pidx, s, e, mtxt = exact_hits[0]
            return pidx, s, e, mtxt

    # 2. Fuzzy alignment on quote (for slight PDF vs HWPX punctuation/wording diffs)
    if q and len(norm(q)) >= 4:
        qn = norm(q)
        best = None
        for pidx, ptxt in paras:
            pn, imap = _norm_with_map(ptxt)
            if len(pn) < 4:
                continue
            al = fuzz.partial_ratio_alignment(qn, pn)
            if al and al.score >= min_score and al.dest_end > al.dest_start:
                cscore = fuzz.partial_ratio(norm(ctx), pn) if ctx else al.score
                cand = (al.score + 0.25 * cscore, pidx, imap[al.dest_start], imap[al.dest_end - 1] + 1)
                if best is None or cand[0] > best[0]:
                    best = cand
        if best:
            _, pidx, s, e = best
            return pidx, s, e, paras[pidx][1][s:e]

    # 3. Context-based match (for sticky notes / HWP memos without exact quote)
    if ctx and len(norm(ctx)) >= 8:
        # Try matching 4~8 word chunks from the center of context
        tokens = ctx.split()
        best = None
        mid = len(tokens) // 2
        probes = [ctx]
        if len(tokens) >= 4:
            for win in (6, 4, 3):
                lo = max(0, mid - win // 2)
                probes.append(" ".join(tokens[lo : lo + win]))
        for probe in probes:
            qn = norm(probe)
            if len(qn) < 6:
                continue
            for pidx, ptxt in paras:
                pn, imap = _norm_with_map(ptxt)
                if len(pn) < 6:
                    continue
                al = fuzz.partial_ratio_alignment(qn, pn)
                if al and al.score >= max(min_score, 80) and al.dest_end > al.dest_start:
                    cand = (al.score, len(qn), pidx, imap[al.dest_start], imap[al.dest_end - 1] + 1)
                    if best is None or (cand[0], cand[1]) > (best[0], best[1]):
                        best = cand
            if best and best[0] >= 92:
                break
        if best:
            _, _, pidx, s, e = best
            # Trim overly long anchor spans (cap around 45 chars for neat HWPX highlighting)
            if e - s > 45:
                e = s + 45
            return pidx, s, e, paras[pidx][1][s:e]

    return None


def align_feedback(hwpx_path, orig_pdf_path, feedback_items, forced_page=None):
    paras = read_hwpx_paragraphs(hwpx_path)
    orig_doc = pymupdf.open(orig_pdf_path)
    art_page, art_box = detect_article_region(paras, orig_doc, forced_page=forced_page)

    # Expand article_box modestly upward/sideways to include its headline/infographic/caption,
    # while keeping bottom boundary tight so we don't absorb the article below.
    page_rect = orig_doc[art_page - 1].rect
    region_box = pymupdf.Rect(
        max(0, art_box.x0 - 25),
        max(0, art_box.y0 - 40),
        min(page_rect.width, art_box.x1 + 25),
        min(page_rect.height, art_box.y1 + 25),
    )

    anchored_raw = []  # (para_idx, start, end, entry_dict)
    unanchored = []    # entry_dict (caption / infographic / layout / editor-modified text)

    for it in feedback_items:
        stype = it.get("source_type", "pdf")
        pno = it.get("page")
        rect = it.get("rect")
        content = (it.get("content") or "").strip()
        if not content:
            continue

        # Filter PDF items to this page & article region
        if stype in ("pdf", "handwriting"):
            if pno != art_page:
                continue
            if rect:
                r = pymupdf.Rect(rect)
                if not region_box.intersects(r):
                    continue

        hit = match_in_manuscript(paras, it.get("quote", ""), it.get("context", ""))
        entry = {
            "author": it.get("author", "기자"),
            "source": it.get("source", ""),
            "kind": it.get("kind", ""),
            "quote": it.get("quote", ""),
            "content": content,
        }
        if hit:
            pidx, s, e, mtxt = hit
            anchored_raw.append((pidx, s, e, entry))
        else:
            # Keep unanchored items ONLY if they came from this article's PDF region (or explicit HWPX/HWP for this article)
            if stype in ("pdf", "handwriting") and rect and region_box.intersects(pymupdf.Rect(rect)):
                unanchored.append(entry)
            elif stype in ("hwpx", "hwp"):
                unanchored.append(entry)

    # Merge overlapping spans within each paragraph (Decision #1 & #2)
    by_para = {}
    for pidx, s, e, entry in anchored_raw:
        by_para.setdefault(pidx, []).append((s, e, entry))

    merged_memos = []
    for pidx in sorted(by_para):
        spans = sorted(by_para[pidx], key=lambda x: (x[0], x[1]))
        groups = []
        for s, e, entry in spans:
            if groups and s < groups[-1]["end"]:
                groups[-1]["end"] = max(groups[-1]["end"], e)
                groups[-1]["entries"].append(entry)
            else:
                groups.append({"para": pidx, "start": s, "end": e, "entries": [entry]})
        for g in groups:
            # Deduplicate identical (author, content) while preserving order and verbatim text
            dedup, seen = [], set()
            for en in g["entries"]:
                k = (en["author"], en["content"])
                if k not in seen:
                    seen.add(k)
                    dedup.append(en)
            g["entries"] = dedup
            g["anchor_text"] = paras[pidx][1][g["start"] : g["end"]]
            merged_memos.append(g)

    # Deduplicate unanchored entries (Decision #3: attach as single [지면·인포그래픽] memo on title para 0)
    un_dedup, un_seen = [], set()
    for en in unanchored:
        k = (en["author"], en["content"])
        if k not in un_seen:
            un_seen.add(k)
            un_dedup.append(en)

    return {
        "manuscript": os.path.basename(hwpx_path),
        "article_page": art_page,
        "article_bbox": [round(art_box.x0, 1), round(art_box.y0, 1), round(art_box.x1, 1), round(art_box.y1, 1)],
        "merged_memos": merged_memos,
        "unanchored_memos": un_dedup,
    }


def main():
    ap = argparse.ArgumentParser(description="교열 항목을 최종 원고(.hwpx) 문단 오프셋에 정렬·병합")
    ap.add_argument("--manuscript", required=True, help="대상 최종 원고 .hwpx")
    ap.add_argument("--orig", required=True, help="인디자인 원본 조판본 PDF")
    ap.add_argument("--feedback", required=True, help="collect.py 출력 feedback.yaml")
    ap.add_argument("--out", required=True, help="출력 aligned.yaml")
    ap.add_argument("--page", type=int, default=None, help="기사 면 번호 (생략 시 자동 탐색)")
    args = ap.parse_args()

    fb = yaml.safe_load(open(args.feedback, encoding="utf-8")) or {}
    items = fb.get("items", fb) if isinstance(fb, dict) else fb
    res = align_feedback(args.manuscript, args.orig, items, forced_page=args.page)

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        yaml.safe_dump(res, f, allow_unicode=True, sort_keys=False)

    print(
        f"[{res['manuscript']}] {res['article_page']}면 자동 매칭 완료: "
        f"본문 메모 {len(res['merged_memos'])}개, 지면·인포그래픽 통합 {len(res['unanchored_memos'])}건 → {args.out}"
    )


if __name__ == "__main__":
    main()
