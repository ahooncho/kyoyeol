"""aligned.yaml의 병합된 교열 메모를 최종 원고 .hwpx에 네이티브 한글 메모(<hp:fieldBegin type="MEMO">)로 주입한다.
원본 서식·header.xml·secPr·linesegarray를 그대로 보존한다.

usage:
  python src/inject_hwpx.py --manuscript 최종원고.hwpx --aligned aligned.yaml --out 취합원고.hwpx
"""
import argparse
import copy
import datetime
import os
import random
import re
import xml.etree.ElementTree as ET
import zipfile
from xml.dom import minidom

import yaml

HP_NS = "http://www.hancom.co.kr/hwpml/2011/paragraph"
HH_NS = "http://www.hancom.co.kr/hwpml/2011/head"
FIELD_ID_MEMO = "623209829"


def _tag_local(tag):
    return tag.split("}", 1)[1] if "}" in tag else tag


def _register_all_namespaces(xml_bytes):
    text = xml_bytes.decode("utf-8")
    m = re.search(r"<[A-Za-z_][^>]*>", text)
    if not m:
        return ""
    for prefix, uri in re.findall(r'xmlns:([A-Za-z0-9_.-]+)="([^"]+)"', m.group(0)):
        ET.register_namespace(prefix, uri)
    return text[: m.end()]


def _find_memo_style(header_xml_bytes):
    """Dynamically read Memo style IDs from Contents/header.xml."""
    root = ET.fromstring(header_xml_bytes)
    for st in root.findall(f".//{{{HH_NS}}}style"):
        if st.attrib.get("name") == "메모" or st.attrib.get("engName") == "Memo":
            return (
                st.attrib.get("id", "0"),
                st.attrib.get("paraPrIDRef", "0"),
                st.attrib.get("charPrIDRef", "0"),
            )
    return "0", "0", "0"


def _existing_memo_max(root):
    max_num, max_z, used_ids = 0, 0, set()
    for fb in root.findall(f".//{{{HP_NS}}}fieldBegin"):
        if fb.attrib.get("type") != "MEMO":
            continue
        if fb.attrib.get("id"):
            used_ids.add(fb.attrib["id"])
        try:
            max_z = max(max_z, int(fb.attrib.get("zorder", "0")))
        except ValueError:
            pass
        for ip in fb.findall(f".//{{{HP_NS}}}integerParam"):
            if ip.attrib.get("name") == "Number" and ip.text:
                try:
                    max_num = max(max_num, int(ip.text))
                except ValueError:
                    pass
    return max_num, max_z, used_ids


def _build_memo_ctrl_pair(uid, num, zorder, author_label, lines, style_ids, iso_utc):
    style_id, para_pr, char_pr = style_ids
    r1 = random.randint(100000000, 999999999)
    r2 = 31294260 + num

    ctrl_begin = ET.Element(f"{{{HP_NS}}}ctrl")
    fb = ET.SubElement(
        ctrl_begin,
        f"{{{HP_NS}}}fieldBegin",
        {
            "id": str(uid),
            "type": "MEMO",
            "name": "",
            "editable": "1",
            "dirty": "1",
            "zorder": str(zorder),
            "fieldid": FIELD_ID_MEMO,
            "metaTag": "",
        },
    )
    params = ET.SubElement(fb, f"{{{HP_NS}}}parameters", {"cnt": "7", "name": ""})
    ET.SubElement(params, f"{{{HP_NS}}}integerParam", {"name": "Prop"}).text = "0"
    ET.SubElement(params, f"{{{HP_NS}}}stringParam", {"name": "Command"}).text = (
        f"MEMO/65535/{num}/{r1}/{r2}/{author_label}/\\;;"
    )
    ET.SubElement(params, f"{{{HP_NS}}}stringParam", {"name": "ID"}).text = f"memo{num}"
    ET.SubElement(params, f"{{{HP_NS}}}integerParam", {"name": "Number"}).text = str(num)
    ET.SubElement(params, f"{{{HP_NS}}}stringParam", {"name": "Author"}).text = author_label
    ET.SubElement(params, f"{{{HP_NS}}}stringParam", {"name": "MemoShapeIDRef"}).text = "65535"
    ET.SubElement(params, f"{{{HP_NS}}}stringParam", {"name": "CreateDateTime"}).text = iso_utc

    sub = ET.SubElement(
        fb,
        f"{{{HP_NS}}}subList",
        {
            "id": "",
            "textDirection": "HORIZONTAL",
            "lineWrap": "BREAK",
            "vertAlign": "TOP",
            "linkListIDRef": "0",
            "linkListNextIDRef": "0",
            "textWidth": "0",
            "textHeight": "0",
            "hasTextRef": "0",
            "hasNumRef": "0",
        },
    )
    for line in lines:
        mp = ET.SubElement(
            sub,
            f"{{{HP_NS}}}p",
            {
                "id": "0",
                "paraPrIDRef": para_pr,
                "styleIDRef": style_id,
                "pageBreak": "0",
                "columnBreak": "0",
                "merged": "0",
            },
        )
        mrun = ET.SubElement(mp, f"{{{HP_NS}}}run", {"charPrIDRef": char_pr})
        if line:
            ET.SubElement(mrun, f"{{{HP_NS}}}t").text = line

    ctrl_end = ET.Element(f"{{{HP_NS}}}ctrl")
    ET.SubElement(ctrl_end, f"{{{HP_NS}}}fieldEnd", {"beginIDRef": str(uid), "fieldid": FIELD_ID_MEMO})
    return ctrl_begin, ctrl_end


def _inject_into_paragraph(p_el, spans, style_ids, state, iso_utc):
    """Inject non-overlapping memo spans [(start, end, author_label, lines), ...] into <hp:p>.
    Preserves <hp:secPr>, <hp:colPr>, <hp:linesegarray>, and all run charPrIDRef attributes.
    """
    if not spans:
        return
    spans = sorted(spans, key=lambda x: x[0])

    # Collect boundary points so we can slice <hp:t> text cleanly across multiple <hp:run>s
    starts = {s: (author, lines) for s, e, author, lines in spans}
    ends = {e: True for s, e, _, _ in spans}
    cuts = sorted(set(starts.keys()) | set(ends.keys()))

    new_children = []
    pos = 0
    open_end_ctrl = None

    for child in list(p_el):
        if _tag_local(child.tag) != "run":
            # Keep <hp:linesegarray> etc. untouched
            new_children.append(child)
            continue

        # Check if this run has any <hp:t>
        has_t = any(_tag_local(c.tag) == "t" for c in child)
        if not has_t:
            # e.g. <hp:secPr> run in para 0 — keep untouched!
            new_children.append(child)
            continue

        new_run = ET.Element(child.tag, child.attrib)
        for rc in list(child):
            if _tag_local(rc.tag) != "t":
                new_run.append(copy.deepcopy(rc))
                continue
            txt = rc.text or ""
            t_start = pos
            t_end = pos + len(txt)
            # Find cut points strictly inside (t_start, t_end) plus boundaries
            inner_cuts = [t_start] + [c for c in cuts if t_start < c < t_end] + [t_end]
            for a, b in zip(inner_cuts, inner_cuts[1:]):
                if a in starts:
                    author_label, lines = starts.pop(a)
                    state["num"] += 1
                    state["z"] += 1
                    uid = state["uid"]
                    state["uid"] += 1
                    c_beg, c_end = _build_memo_ctrl_pair(
                        uid, state["num"], state["z"], author_label, lines, style_ids, iso_utc
                    )
                    new_run.append(c_beg)
                    open_end_ctrl = c_end
                seg = txt[a - t_start : b - t_start]
                if seg:
                    t_el = ET.Element(f"{{{HP_NS}}}t")
                    t_el.text = seg
                    new_run.append(t_el)
                if b in ends and open_end_ctrl is not None:
                    new_run.append(open_end_ctrl)
                    open_end_ctrl = None
                    ends.pop(b, None)
            pos = t_end
        new_children.append(new_run)

    # Flush any open fieldEnd if span reached exact end of paragraph
    if open_end_ctrl is not None:
        for ch in reversed(new_children):
            if _tag_local(ch.tag) == "run" and any(_tag_local(c.tag) == "t" for c in ch):
                ch.append(open_end_ctrl)
                break

    p_el[:] = new_children


def _format_entries(entries):
    authors = []
    lines = []
    for en in entries:
        a = en.get("author", "기자")
        if a not in authors:
            authors.append(a)
        content = (en.get("content") or "").strip()
        sublines = content.splitlines() or [""]
        lines.append(f"[{a}] {sublines[0]}")
        for sl in sublines[1:]:
            lines.append(f"  {sl}")
    author_label = "·".join(authors[:3]) + (" 외" if len(authors) > 3 else "")
    return author_label, lines


def inject_hwpx(manuscript_path, aligned, out_path):
    with zipfile.ZipFile(manuscript_path, "r") as zin:
        hdr_bytes = zin.read("Contents/header.xml")
        sec_bytes = zin.read("Contents/section0.xml")
        all_infos = zin.infolist()
        all_data = {info.filename: zin.read(info.filename) for info in all_infos}

    orig_header = _register_all_namespaces(sec_bytes)
    style_ids = _find_memo_style(hdr_bytes)
    root = ET.fromstring(sec_bytes)

    max_num, max_z, used_ids = _existing_memo_max(root)
    base_uid = 1263840000
    while str(base_uid) in used_ids:
        base_uid += 100
    state = {"num": max_num, "z": max_z, "uid": base_uid}
    iso_utc = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Gather top-level paragraphs
    top_paras = [el for el in list(root) if _tag_local(el.tag) == "p"]

    # Build per-paragraph injection spans
    para_spans = {}
    for g in aligned.get("merged_memos", []):
        pidx, s, e = g["para"], g["start"], g["end"]
        if pidx < len(top_paras) and e > s:
            author_label, lines = _format_entries(g["entries"])
            para_spans.setdefault(pidx, []).append((s, e, author_label, lines))

    # Decision #3: Unanchored (caption / infographic / layout) memos -> single consolidated memo on para 0 (title)
    unanchored = aligned.get("unanchored_memos", [])
    if unanchored and top_paras:
        p0_text = "".join(
            ch.text or ""
            for run in top_paras[0]
            if _tag_local(run.tag) == "run"
            for ch in run
            if _tag_local(ch.tag) == "t"
        )
        if p0_text:
            author_label, lines = _format_entries(unanchored)
            lines = ["[지면·인포그래픽]"] + lines
            # Merge with any existing span on para 0 if overlapping
            existing_p0 = para_spans.get(0, [])
            if existing_p0:
                s0, e0, a0, l0 = existing_p0[0]
                merged_lines = l0 + [""] + lines
                merged_author = f"{a0}·{author_label}" if author_label not in a0 else a0
                existing_p0[0] = (0, max(e0, len(p0_text)), merged_author, merged_lines)
            else:
                para_spans.setdefault(0, []).append((0, len(p0_text), author_label, lines))

    for pidx, spans in para_spans.items():
        _inject_into_paragraph(top_paras[pidx], spans, style_ids, state, iso_utc)

    raw_sec = ET.tostring(root, encoding="utf-8").decode("utf-8")
    # Preserve the exact original XML declaration and root <hs:sec xmlns:...> header
    if orig_header:
        m_root = re.search(r"<[A-Za-z_][^>]*>", raw_sec)
        if m_root:
            raw_sec = orig_header + raw_sec[m_root.end() :]
    new_sec = raw_sec.encode("utf-8")
    assert b"ns0:" not in new_sec and b"ns1:" not in new_sec, "Namespace prefix corruption detected"
    assert new_sec.startswith(b'<?xml version="1.0"') and b"<hs:sec " in new_sec, "Invalid HWPX section header"
    # Validate XML well-formedness strictly
    minidom.parseString(new_sec)

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with zipfile.ZipFile(out_path, "w") as zout:
        # Ensure mimetype is written FIRST and uncompressed (ZIP_STORED)
        if "mimetype" in all_data:
            zout.writestr("mimetype", all_data["mimetype"], compress_type=zipfile.ZIP_STORED)
        for info in all_infos:
            if info.filename == "mimetype":
                continue
            data = new_sec if info.filename == "Contents/section0.xml" else all_data[info.filename]
            zout.writestr(info.filename, data, compress_type=zipfile.ZIP_DEFLATED)

    return state["num"] - max_num


def main():
    ap = argparse.ArgumentParser(description="병합된 교열 메모를 최종 원고 .hwpx에 네이티브 MEMO로 주입")
    ap.add_argument("--manuscript", required=True, help="대상 최종 원고 .hwpx")
    ap.add_argument("--aligned", required=True, help="align.py 출력 aligned.yaml")
    ap.add_argument("--out", required=True, help="출력 .hwpx")
    args = ap.parse_args()

    aligned = yaml.safe_load(open(args.aligned, encoding="utf-8"))
    n = inject_hwpx(args.manuscript, aligned, args.out)
    print(f"네이티브 메모 {n}개 주입 완료 → {args.out}")


if __name__ == "__main__":
    main()
