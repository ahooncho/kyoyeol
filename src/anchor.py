"""Resolve a quoted phrase on a PDF page (InDesign text layer) to character/line rectangles."""
import re
import pymupdf
from rapidfuzz import fuzz

WS = re.compile(r"\s+")


def norm(s):
    return WS.sub("", str(s)).replace("­", "")


class PageText:
    """chars: [(char, Rect, line_key)] without whitespace; stream: the same as one string."""

    def __init__(self, page):
        self.chars, self.lines = [], {}
        for b in page.get_text("rawdict")["blocks"]:
            for li, l in enumerate(b.get("lines", [])):
                key = (b["number"], li)
                self.lines[key] = pymupdf.Rect(l["bbox"])
                for s in l["spans"]:
                    for ch in s["chars"]:
                        if not ch["c"].isspace():
                            self.chars.append((ch["c"], pymupdf.Rect(ch["bbox"]), key))
        self.stream = "".join(c[0] for c in self.chars)
        t = self.stream
        if len(t) < 200 or sum("가" <= c <= "힣" for c in t) / len(t) < 0.35:
            raise ValueError("텍스트 레이어가 깨진 PDF입니다. 인디자인에서 바로 받은 원본 PDF가 필요합니다.")

    def find(self, quote, ctx=None, n=1, min_score=80):
        """Span (a, b) into self.chars for the n-th occurrence of quote (inside ctx if given)."""
        q, s = norm(quote), self.stream
        lo, hi = 0, len(s)
        if ctx:
            span = self._locate(norm(ctx), s, 0, len(s), 1, min_score)
            if span is None:
                raise LookupError(f"ctx not found: {ctx}")
            lo, hi = span
        span = self._locate(q, s, lo, hi, n, min_score)
        if span is None:
            raise LookupError(f"not found: {quote}")
        return span

    def find_all(self, quote):
        q, s, out, i = norm(quote), self.stream, [], 0
        while (i := s.find(q, i)) >= 0:
            out.append((i, i + len(q)))
            i += 1
        if not out:
            raise LookupError(f"not found: {quote}")
        return out

    @staticmethod
    def _locate(q, s, lo, hi, n, min_score):
        idx, start = [], lo
        while (i := s.find(q, start, hi)) >= 0:
            idx.append(i)
            start = i + 1
        if len(idx) >= n:
            return idx[n - 1], idx[n - 1] + len(q)
        if n > 1:
            return None
        al = fuzz.partial_ratio_alignment(q, s[lo:hi])
        if al is None or al.score < min_score:
            return None
        return lo + al.dest_start, lo + al.dest_end

    def rects(self, a, b):
        """One rect per text line covered by chars[a:b]."""
        lines, order = {}, []
        for c, r, key in self.chars[a:b]:
            if key not in lines:
                lines[key] = pymupdf.Rect(r)
                order.append(key)
            else:
                lines[key] |= r
        return [lines[k] for k in order]

    def char_rects(self, a, b):
        return [(pymupdf.Rect(r), key) for _, r, key in self.chars[a:b]]

    def line_box(self, a, b):
        """Full column-line box(es) around chars[a:b] (for a facsimile excerpt)."""
        keys = []
        for _, _, k in self.chars[a:b]:
            if k not in keys:
                keys.append(k)
        box = pymupdf.Rect(self.lines[keys[0]])
        for k in keys[1:]:
            if abs(self.lines[k].x0 - box.x0) < 30:      # same column only
                box |= self.lines[k]
        for k, r in self.lines.items():                   # line fragments split by wide gaps
            if k[0] == keys[0][0] and r.y0 < box.y1 - 3 and r.y1 > box.y0 + 3 and r.height < 20:
                box |= r
        return box
