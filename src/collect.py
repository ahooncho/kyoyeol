"""다중 소스 교열 수집기: 기자교열 PDF(표준 주석 + 태블릿 손글씨 감지), 부장·멘토 .hwpx/.hwp 메모를
통일된 YAML(feedback.yaml)로 추출한다.

usage:
  python src/collect.py --orig data/480/480_조판본_원본.pdf --out feedback.yaml \
      [--crops-dir crops/] [--extra-yaml handwriting.yaml] INPUT [INPUT ...]
"""
import argparse
import json
import os
import re
import struct
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
import zlib

import pymupdf
import yaml
from rapidfuzz import fuzz

WS = re.compile(r"\s+")
HP_NS = "http://www.hancom.co.kr/hwpml/2011/paragraph"


def norm(s):
    return WS.sub("", str(s)).replace("\u00ad", "")


def infer_author(path, fallback=""):
    name = unicodedata.normalize("NFC", os.path.basename(path))
    m = re.search(r"_([가-힣]{2,4})\.(pdf|hwpx|hwp)$", name, re.I)
    if m:
        return m.group(1)
    m = re.search(r"(부장교열|멘토교열|편집장수정|편집장교열)", name)
    if m:
        return m.group(1)
    return fallback or os.path.splitext(name)[0]


def _page_map(doc, orig_doc):
    """Map each 0-based page index of doc -> 1-based page number of orig_doc."""
    if len(doc) == len(orig_doc):
        return {i: i + 1 for i in range(len(doc))}
    orig_texts = [norm(orig_doc[j].get_text("text"))[:1200] for j in range(len(orig_doc))]
    mapping = {}
    for i in range(len(doc)):
        t = norm(doc[i].get_text("text"))[:1200]
        if not t:
            continue
        best_j = max(range(len(orig_doc)), key=lambda j: fuzz.ratio(t, orig_texts[j]))
        if fuzz.ratio(t, orig_texts[best_j]) >= 45:
            mapping[i] = best_j + 1
    return mapping


def _words_in_rects(words, rects, pad=1.5):
    hits = []
    seen = set()
    for rect in rects:
        r = pymupdf.Rect(rect.x0 - pad, rect.y0 - pad, rect.x1 + pad, rect.y1 + pad)
        for idx, w in enumerate(words):
            if idx in seen:
                continue
            wr = pymupdf.Rect(w[:4])
            # Require meaningful vertical overlap to avoid grabbing adjacent lines
            inter = wr & r
            if not inter.is_empty and inter.height >= min(wr.height, r.height) * 0.35:
                seen.add(idx)
                hits.append(w)
    hits.sort(key=lambda w: (w[5], w[6], w[7]))
    return " ".join(w[4] for w in hits)


def _column_context(words, rect, pad_x=18, pad_y=26, same_col=False):
    if same_col:
        # Restrict to the single newspaper column (~160pt wide) containing rect's center
        cx = (rect.x0 + rect.x1) / 2
        r = pymupdf.Rect(rect.x0 - pad_x, rect.y0 - pad_y, rect.x1 + pad_x, rect.y1 + pad_y)
        hits = [
            w for w in words
            if pymupdf.Rect(w[:4]).intersects(r) and abs(((w[0] + w[2]) / 2) - cx) < 95
        ]
    else:
        r = pymupdf.Rect(rect.x0 - pad_x, rect.y0 - pad_y, rect.x1 + pad_x, rect.y1 + pad_y)
        hits = [w for w in words if pymupdf.Rect(w[:4]).intersects(r)]
    hits.sort(key=lambda w: (w[5], w[6], w[7]))
    return " ".join(w[4] for w in hits)


def _quad_rects(annot):
    verts = annot.vertices
    if not verts or len(verts) < 4:
        return [annot.rect]
    rects = []
    for i in range(0, len(verts) - 3, 4):
        xs = [p[0] for p in verts[i : i + 4]]
        ys = [p[1] for p in verts[i : i + 4]]
        rects.append(pymupdf.Rect(min(xs), min(ys), max(xs), max(ys)))
    return rects


def _cluster_rects(rects, gap=28):
    clusters = [pymupdf.Rect(r) for r in rects]
    changed = True
    while changed:
        changed = False
        out = []
        while clusters:
            cur = clusters.pop(0)
            i = 0
            while i < len(clusters):
                if (cur + (-gap, -gap, gap, gap)).intersects(clusters[i]):
                    cur |= clusters.pop(i)
                    changed = True
                else:
                    i += 1
            out.append(cur)
        clusters = out
    return clusters


def collect_pdf(pdf_path, orig_doc, crops_dir=None, author=None):
    author = author or infer_author(pdf_path)
    src_name = unicodedata.normalize("NFC", os.path.basename(pdf_path))
    doc = pymupdf.open(pdf_path)
    pmap = _page_map(doc, orig_doc)

    items = []
    crops = []
    orig_words_cache = {}
    orig_draw_cache = {}

    for i in range(len(doc)):
        if i not in pmap:
            continue
        pno = pmap[i]
        page = doc[i]  # bind page object so annots stay attached
        orig_page = orig_doc[pno - 1]
        if pno not in orig_words_cache:
            orig_words_cache[pno] = orig_page.get_text("words")
        words = orig_words_cache[pno]

        annots = list(page.annots() or [])
        for a in annots:
            atype = a.type[1]
            if atype == "Popup":
                continue
            info = a.info or {}
            content = (info.get("content") or "").replace("\r\n", "\n").replace("\r", "\n").strip()
            if not content and atype not in ("Highlight", "Underline", "StrikeOut", "Squiggly"):
                continue
            r = a.rect
            if atype in ("Highlight", "Underline", "StrikeOut", "Squiggly"):
                qrects = _quad_rects(a)
                quote = _words_in_rects(words, qrects, pad=1.5)
                ctx = _column_context(words, r, pad_x=14, pad_y=20)
            else:
                # Sticky notes (Text/FreeText): grab tight same-column line as quote + wider same-column context
                quote = _column_context(words, r, pad_x=24, pad_y=8, same_col=True)
                ctx = _column_context(words, r, pad_x=28, pad_y=26, same_col=True)

            items.append({
                "source": src_name,
                "source_type": "pdf",
                "author": author,
                "kind": atype,
                "page": pno,
                "quote": quote,
                "context": ctx,
                "content": content,
                "rect": [round(r.x0, 1), round(r.y0, 1), round(r.x1, 1), round(r.y1, 1)],
            })

        # Detect flattened tablet handwriting (0 annots + extra vector drawings)
        if not annots:
            if pno not in orig_draw_cache:
                orig_draw_cache[pno] = [
                    (round(d["rect"].x0), round(d["rect"].y0), round(d["rect"].x1), round(d["rect"].y1))
                    for d in orig_page.get_drawings()
                    if d.get("rect")
                ]
            orig_set = set(orig_draw_cache[pno])
            cur_draws = page.get_drawings()
            if len(cur_draws) - len(orig_draw_cache[pno]) >= 5:
                new_rects = []
                for d in cur_draws:
                    dr = d.get("rect")
                    if not dr or dr.is_empty:
                        continue
                    key = (round(dr.x0), round(dr.y0), round(dr.x1), round(dr.y1))
                    if key not in orig_set and dr.width < page.rect.width * 0.9:
                        new_rects.append(dr)
                clusters = _cluster_rects(new_rects, gap=30)
                # Filter out tiny noise clusters
                clusters = [c for c in clusters if c.width >= 10 or c.height >= 10]
                for ci, c in enumerate(clusters, 1):
                    pad_r = (c + (-45, -45, 45, 45)) & page.rect
                    crop_path = None
                    if crops_dir:
                        os.makedirs(crops_dir, exist_ok=True)
                        crop_path = os.path.join(crops_dir, f"{author}_p{pno:02d}_c{ci:02d}.png")
                        page.get_pixmap(dpi=180, clip=pad_r).save(crop_path)
                    crops.append({
                        "source": src_name,
                        "author": author,
                        "page": pno,
                        "rect": [round(c.x0, 1), round(c.y0, 1), round(c.x1, 1), round(c.y1, 1)],
                        "nearby_text": _column_context(words, c, pad_x=40, pad_y=45),
                        "crop_png": crop_path,
                    })

    doc.close()
    return items, crops


def _tag_local(tag):
    return tag.split("}", 1)[1] if "}" in tag else tag


def collect_hwpx(hwpx_path, author=None):
    """Extract native <hp:fieldBegin type='MEMO'> ... <hp:fieldEnd/> memos from a .hwpx file."""
    src_name = unicodedata.normalize("NFC", os.path.basename(hwpx_path))
    fallback_author = author or infer_author(hwpx_path)
    items = []
    with zipfile.ZipFile(hwpx_path) as z:
        sec_names = sorted(n for n in z.namelist() if re.match(r"Contents/section\d+\.xml$", n))
        for sname in sec_names:
            root = ET.fromstring(z.read(sname))
            for p_idx, p in enumerate(root.findall(f".//{{{HP_NS}}}p")):
                # Skip nested <hp:p> inside <hp:subList> (memo bodies)
                # Walk direct children of root or check top-level paragraphs
                pass
            # Only iterate direct section paragraphs (children of <hs:sec>)
            for p_idx, p in enumerate(list(root)):
                if _tag_local(p.tag) != "p":
                    continue
                # Collect full paragraph plain text (excluding subList inside fieldBegin)
                full_text_parts = []
                active_memos = {}  # begin_id -> dict
                finished_memos = []

                for run in p:
                    if _tag_local(run.tag) != "run":
                        continue
                    for child in run:
                        lt = _tag_local(child.tag)
                        if lt == "ctrl":
                            for c2 in child:
                                lt2 = _tag_local(c2.tag)
                                if lt2 == "fieldBegin" and c2.attrib.get("type") == "MEMO":
                                    bid = c2.attrib.get("id", "")
                                    m_author = fallback_author
                                    m_dt = ""
                                    for sp in c2.findall(f".//{{{HP_NS}}}stringParam"):
                                        if sp.attrib.get("name") == "Author" and sp.text:
                                            m_author = sp.text.strip()
                                        elif sp.attrib.get("name") == "CreateDateTime" and sp.text:
                                            m_dt = sp.text.strip()
                                    body_lines = []
                                    sub = c2.find(f"{{{HP_NS}}}subList")
                                    if sub is not None:
                                        for mp in sub.findall(f"{{{HP_NS}}}p"):
                                            line = "".join(t.text or "" for t in mp.findall(f".//{{{HP_NS}}}t"))
                                            body_lines.append(line)
                                    active_memos[bid] = {
                                        "author": author or m_author,
                                        "datetime": m_dt,
                                        "content": "\n".join(body_lines).strip(),
                                        "quote_parts": [],
                                    }
                                elif lt2 == "fieldEnd":
                                    bid = c2.attrib.get("beginIDRef", "")
                                    if bid in active_memos:
                                        finished_memos.append(active_memos.pop(bid))
                        elif lt == "t":
                            txt = child.text or ""
                            full_text_parts.append(txt)
                            for m in active_memos.values():
                                m["quote_parts"].append(txt)

                # Flush any unclosed memos in the paragraph
                finished_memos.extend(active_memos.values())
                para_text = "".join(full_text_parts).strip()
                for m in finished_memos:
                    if not m["content"]:
                        continue
                    items.append({
                        "source": src_name,
                        "source_type": "hwpx",
                        "author": m["author"],
                        "kind": "MEMO",
                        "page": None,
                        "quote": "".join(m["quote_parts"]).strip(),
                        "context": para_text,
                        "content": m["content"],
                        "rect": None,
                    })
    return items


def collect_hwp(hwp_path, author=None):
    """Extract legacy binary .hwp memo texts (level >= 2 HWPTAG_PARA_TEXT)."""
    import olefile

    src_name = unicodedata.normalize("NFC", os.path.basename(hwp_path))
    author = author or infer_author(hwp_path)
    ole = olefile.OleFileIO(hwp_path)
    packed = ole.openstream("FileHeader").read()[36] & 1
    items = []
    for sec in sorted((s for s in ole.listdir() if s[0] == "BodyText"), key=lambda s: int(s[1][7:])):
        data = ole.openstream(sec).read()
        if packed:
            data = zlib.decompress(data, -15)
        i = 0
        last_body = ""
        while i < len(data):
            h, = struct.unpack_from("<I", data, i)
            tag, level, size = h & 0x3FF, (h >> 10) & 0x3FF, h >> 20
            i += 4
            if size == 0xFFF:
                size, = struct.unpack_from("<I", data, i)
                i += 4
            if tag == 67:  # HWPTAG_PARA_TEXT
                rec, j, t = data[i : i + size], 0, []
                while j + 1 < len(rec):
                    c, = struct.unpack_from("<H", rec, j)
                    if c < 32 and c not in (0, 10, 13) and c < 24:
                        if c == 9:
                            t.append("\t")
                        j += 16
                        continue
                    if c == 10 or c >= 32:
                        t.append("\n" if c == 10 else chr(c))
                    j += 2
                txt = "".join(t).strip()
                if level <= 1 and txt:
                    last_body = txt
                elif level >= 2 and txt:
                    items.append({
                        "source": src_name,
                        "source_type": "hwp",
                        "author": author,
                        "kind": "MEMO",
                        "page": None,
                        "quote": "",
                        "context": last_body,
                        "content": txt,
                        "rect": None,
                    })
            i += size
    return items


def collect_ledger(ledger_path, orig_doc, author="조아훈"):
    """Convert a kyoyeol outbound ledger.yaml into unified feedback items."""
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from anchor import PageText

    src_name = unicodedata.normalize("NFC", os.path.basename(ledger_path))
    L = yaml.safe_load(open(ledger_path, encoding="utf-8")) or {}
    pts = {}
    items = []
    for it in L.get("items", []):
        if "at" not in it:
            continue
        pno = it["p"]
        if pno not in pts:
            pts[pno] = PageText(orig_doc[pno - 1])
        pt = pts[pno]
        qs = it["at"] if isinstance(it["at"], list) else [it["at"]]
        kind = it.get("kind", "고침")
        why = it.get("why", "")
        if "to" in it:
            msg = f"({kind}·{why}) {it.get('from', qs[0])} → {it['to']}" if why else f"({kind}) {it.get('from', qs[0])} → {it['to']}"
        else:
            msg = f"({kind}·{why}) {it.get('say', '')}" if why else f"({kind}) {it.get('say', '')}"
        if it.get("note"):
            msg += f" ({it['note']})"
        for q in qs:
            try:
                spans = pt.find_all(q) if it.get("all") else [pt.find(q, ctx=it.get("ctx"), n=it.get("n", 1))]
            except LookupError:
                spans = []
            rect = None
            if spans:
                rs = pt.rects(*spans[0])
                if rs:
                    r = pymupdf.Rect(rs[0])
                    for rr in rs[1:]:
                        r |= rr
                    rect = [round(r.x0, 1), round(r.y0, 1), round(r.x1, 1), round(r.y1, 1)]
            items.append({
                "source": src_name,
                "source_type": "pdf",
                "author": author,
                "kind": kind,
                "page": pno,
                "quote": str(q),
                "context": str(it.get("ctx") or q),
                "content": msg,
                "rect": rect,
            })
    return items


def main():
    ap = argparse.ArgumentParser(description="다중 소스 교열(PDF/HWPX/HWP/ledger.yaml) 수집기")
    ap.add_argument("--orig", required=True, help="인디자인 원본 조판본 PDF")
    ap.add_argument("--out", required=True, help="출력 feedback.yaml 경로")
    ap.add_argument("--crops-dir", default=None, help="손글씨 플래튼 PDF 크롭 PNG 저장 폴더")
    ap.add_argument("--extra-yaml", action="append", default=[], help="VLM 전사 등 추가 피드백 YAML")
    ap.add_argument("--ledger", action="append", default=[], help="kyoyeol 장부 YAML(예: 본인 교열분 포함 시)")
    ap.add_argument("--ledger-author", default="조아훈", help="--ledger 작성자 이름")
    ap.add_argument("inputs", nargs="+", help="기자교열 PDF 또는 부장·멘토 .hwpx/.hwp 파일들")
    args = ap.parse_args()

    orig_doc = pymupdf.open(args.orig)
    all_items = []
    all_crops = []

    for path in args.inputs:
        low = path.lower()
        if low.endswith(".pdf"):
            its, crs = collect_pdf(path, orig_doc, crops_dir=args.crops_dir)
            all_items.extend(its)
            all_crops.extend(crs)
            print(f"[PDF]  {os.path.basename(path)}: {len(its)}건, 손글씨 크롭 {len(crs)}건")
        elif low.endswith(".hwpx"):
            its = collect_hwpx(path)
            all_items.extend(its)
            print(f"[HWPX] {os.path.basename(path)}: {len(its)}건")
        elif low.endswith(".hwp"):
            its = collect_hwp(path)
            all_items.extend(its)
            print(f"[HWP]  {os.path.basename(path)}: {len(its)}건")
        else:
            print(f"[SKIP] 지원하지 않는 형식: {path}")

    for lp in args.ledger:
        its = collect_ledger(lp, orig_doc, author=args.ledger_author)
        all_items.extend(its)
        print(f"[LDGR] {os.path.basename(lp)}: {len(its)}건")

    for ey in args.extra_yaml:
        extra = yaml.safe_load(open(ey, encoding="utf-8")) or []
        if isinstance(extra, dict):
            extra = extra.get("items", [])
        all_items.extend(extra)
        print(f"[YAML] {os.path.basename(ey)}: {len(extra)}건 추가")

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        yaml.safe_dump({"items": all_items, "flattened_crops": all_crops}, f, allow_unicode=True, sort_keys=False)

    if args.crops_dir and all_crops:
        with open(os.path.join(args.crops_dir, "flattened_crops.json"), "w", encoding="utf-8") as f:
            json.dump(all_crops, f, ensure_ascii=False, indent=2)

    print(f"\n총 {len(all_items)}건 수집 완료 → {args.out} (손글씨 크롭 {len(all_crops)}건)")


if __name__ == "__main__":
    main()
