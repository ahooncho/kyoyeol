"""구 .hwp 원고를 본지 표준 양식 .hwpx로 변환한다(표준 라이브러리 + olefile).
변환된 .hwpx는 header.xml 메모 스타일(id=17)과 linesegarray, 15개 한컴 네임스페이스를 보존해
inject_hwpx.py로 바로 네이티브 메모를 주입할 수 있다.

usage:
  python src/hwp_to_hwpx.py 입력.hwp 출력.hwpx [--template ref/원고양식.hwpx]
"""
import argparse
import os
import re
import sys
import zipfile
from xml.dom import minidom
from xml.sax.saxutils import escape

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hwp_text import read as read_hwp

DEFAULT_TEMPLATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "ref", "원고양식.hwpx")

WIDTH = {
    "hangul": 1000, "space": 400, "digit": 600, "upper": 625, "lower": 600,
    "punct": 425, "paren": 300, "full": 925, "other": 450,
}
LINE_W, LINE_H, TEXT_H = 42520, 1600, 1000

BYLINE_RE = re.compile(r"(기자\s+[A-Za-z0-9._-]+@|^[가-힣]{2,4}\s*/\s*\S+)")


def _cls(ch):
    if "가" <= ch <= "힣":
        return "hangul"
    if ch == " ":
        return "space"
    if ch.isdigit():
        return "digit"
    if "A" <= ch <= "Z":
        return "upper"
    if "a" <= ch <= "z":
        return "lower"
    if ch in ".,:;":
        return "punct"
    if ch in "()‘’“”'\"":
        return "paren"
    if ch in "△「」…※·":
        return "full"
    return "other"


def _breaks(text):
    pos, acc = [0], 0
    for i, ch in enumerate(text):
        w = WIDTH[_cls(ch)]
        if ch == " ":
            acc += w
            continue
        if acc + w > LINE_W and i > pos[-1]:
            pos.append(i)
            acc = w
        else:
            acc += w
    return pos


class _Layout:
    def __init__(self, body_h):
        self.body_h, self.v = body_h, 0

    def segs(self, text):
        out = []
        for tp in (_breaks(text) if text else [0]):
            if self.v + TEXT_H > self.body_h:
                self.v = 0
            out.append(
                f'<hp:lineseg textpos="{tp}" vertpos="{self.v}" vertsize="{TEXT_H}" textheight="{TEXT_H}" '
                f'baseline="850" spacing="600" horzpos="0" horzsize="{LINE_W}" flags="393216"/>'
            )
            self.v += LINE_H
        return "<hp:linesegarray>" + "".join(out) + "</hp:linesegarray>"


def _is_subheading(line):
    s = line.strip()
    if not s or len(s) > 48:
        return False
    if s.startswith("(부제)") or s.startswith("▲"):
        return False
    if re.search(r"(다\.|다”|다'|요\.|함\.|임\.)$", s):
        return False
    return True


def convert_hwp_to_hwpx(hwp_path, out_hwpx, template_path=DEFAULT_TEMPLATE):
    raw_text = read_hwp(hwp_path)
    lines = [l.strip() for l in raw_text.splitlines() if l.strip()]
    if not lines:
        raise RuntimeError(f"빈 HWP 파일입니다: {hwp_path}")

    title = lines[0]
    rest = lines[1:]

    bylines = []
    while rest and BYLINE_RE.search(rest[-1]):
        bylines.insert(0, rest.pop())

    blocks = []
    for l in rest:
        blocks.append(("sub" if _is_subheading(l) else "body", l))

    with zipfile.ZipFile(template_path, "r") as zin:
        sec = zin.read("Contents/section0.xml").decode("utf-8")
        infos = zin.infolist()
        all_data = {info.filename: zin.read(info.filename) for info in infos}

    pg = int(re.search(r'<hp:pagePr [^>]*height="(\d+)"', sec).group(1))
    mg = dict(re.findall(r'(header|footer|top|bottom)="(\d+)"', re.search(r"<hp:margin [^>]*/>", sec).group(0)))
    layout = _Layout(pg - sum(int(mg[k]) for k in ("header", "footer", "top", "bottom")))

    head = sec[: sec.index("<hp:p ")]
    first = re.search(r"<hp:p [^>]*>.*?</hp:p>", sec, re.S).group(0)
    secrun = re.search(r'<hp:run charPrIDRef="\d+"><hp:secPr.*?</hp:run>', first, re.S).group(0)

    def make_para(text, char="0", parapr="0"):
        if text is None:
            return (
                f'<hp:p id="0" paraPrIDRef="{parapr}" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
                f'<hp:run charPrIDRef="{char}"/>{layout.segs("")}</hp:p>'
            )
        return (
            f'<hp:p id="0" paraPrIDRef="{parapr}" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
            f'<hp:run charPrIDRef="{char}"><hp:t>{escape(text)}</hp:t></hp:run>{layout.segs(text)}</hp:p>'
        )

    p0 = (
        re.match(r"<hp:p [^>]*>", first).group(0)
        + secrun
        + f'<hp:run charPrIDRef="0"><hp:t>{escape(title)}</hp:t></hp:run>{layout.segs(title)}</hp:p>'
    )

    body = [p0, make_para(None)]
    prev = None
    for kind, text in blocks:
        if kind == "sub":
            if prev == "body":
                body.append(make_para(None))
            body.append(make_para(text, char="7"))
        else:
            body.append(make_para(text))
        prev = kind
    if bylines:
        body.append(make_para(None))
        for b in bylines:
            body.append(make_para(b, parapr="20"))

    new_sec = (head + "".join(body) + "</hs:sec>").encode("utf-8")
    minidom.parseString(new_sec)

    plain = "\n".join([title, ""] + [t for _, t in blocks] + ([""] + bylines if bylines else []))
    os.makedirs(os.path.dirname(os.path.abspath(out_hwpx)), exist_ok=True)
    with zipfile.ZipFile(out_hwpx, "w") as zout:
        if "mimetype" in all_data:
            zout.writestr("mimetype", all_data["mimetype"], compress_type=zipfile.ZIP_STORED)
        for info in infos:
            fn = info.filename
            if fn == "mimetype":
                continue
            data = all_data[fn]
            if fn == "Contents/section0.xml":
                data = new_sec
            elif fn == "Contents/content.hpf":
                data = re.sub(
                    r"<opf:title>.*?</opf:title>",
                    f"<opf:title>{escape(title)}</opf:title>",
                    data.decode("utf-8"),
                ).encode("utf-8")
            elif fn == "Preview/PrvText.txt":
                data = plain.encode("utf-8")
            zout.writestr(fn, data, compress_type=zipfile.ZIP_DEFLATED)
    return out_hwpx


def main():
    ap = argparse.ArgumentParser(description="구 .hwp 원고를 본지 양식 .hwpx로 변환")
    ap.add_argument("hwp", help="입력 .hwp 파일")
    ap.add_argument("out", help="출력 .hwpx 파일")
    ap.add_argument("--template", default=DEFAULT_TEMPLATE, help="본지 양식 .hwpx 템플릿")
    args = ap.parse_args()
    convert_hwp_to_hwpx(args.hwp, args.out, args.template)
    print(f"변환 완료: {args.hwp} → {args.out}")


if __name__ == "__main__":
    main()
