"""교열 장부(YAML)를 조판본 PDF 위에 그린다. 지면 좌우에 레일을 붙이고 지면에는 표시와 번호만 둔다.

usage: python render.py ledger.yaml source.pdf out.pdf [--pages 2,3]
                        [--style B|A] [--font NotoSansKR|IBMPlexSansKR]
                        [--layout article|aligned] [--no-excerpt] [--marks proof|hl]
기본값은 2026-11-11에 고른 조합이다: 적청 팔레트(B), 기사별 묶음 + 줄 발췌, 교정부호.
"""
import argparse, difflib, json, os, sys
import yaml, pymupdf
sys.path.insert(0, os.path.dirname(__file__))
from anchor import PageText, norm

FD = os.environ.get("KYOYEOL_FONTS", os.path.join(os.path.dirname(__file__), "..", "fonts"))
ARCH = pymupdf.Archive(FD)
ORDER = ["고침", "확인", "조판", "제안"]
KEY = {"고침": "그대로 수정", "확인": "확인 후 회신", "조판": "편집 기자 처리", "제안": "반영 여부 선택"}

def hx(h):
    h = h.lstrip("#"); return tuple(int(h[i:i + 2], 16) / 255 for i in (0, 2, 4))

# kind: (accent, in-text tint).  A: 무채색 바탕 + Okabe–Ito.  B: 흰 바탕 + 적청 연필.
STYLES = {
    "A": dict(rail="#F0F0F0", edge=None, ink="#1A1A1A", sub="#4D4D4D", dim="#767676", rule="#B8B8B8",
              label="ink", quote=None,
              kind={"고침": ("#D55E00", "#F7D5BD"), "확인": ("#0072B2", "#C4DDEC"),
                    "조판": ("#CC79A7", "#F3DCE8"), "제안": ("#7F7F7F", "#E0E0E0")}),
    "B": dict(rail="#FFFFFF", edge="#8C8C8C", ink="#1A1A1A", sub="#4D4D4D", dim="#767676", rule="#B8B8B8",
              label="accent", quote="NotoSerifKR",
              kind={"고침": ("#CC1F2D", "#F8D0D3"), "확인": ("#1F55A8", "#CFDDF3"),
                    "조판": ("#1A1A1A", "#D6D6D6"), "제안": ("#808080", "#E6E6E6")}),
}

R = 229.6                 # rail width (81 mm)
OUT, IN = 14, 22          # entry inset from the outer edge / from the page edge
TOP, BOT = 84, 1268       # entry area (page header rule is at y 69.2, footer rule at 1280.1)
HEAD_Y = 69.2
HANG, NUM = 18, 11.5      # hanging indent, number square
PT, HEADH, PB = 7, 12, 8  # entry paddings
GH = 21                   # article group header height


class Ctx:
    """Fonts, colours and CSS for one style."""

    def __init__(self, style, font):
        self.s = s = STYLES[style]
        ext = "ttf"
        self.ff = {k: os.path.join(FD, f"{font}-{w}.{ext}") for k, w in (("R", "Regular"), ("M", "Medium"), ("B", "Bold"))}
        self.font = {k: pymupdf.Font(fontfile=v) for k, v in self.ff.items()}
        q = s["quote"]
        qface = (f"@font-face {{font-family: Q; src: url({q}-Regular.ttf);}}"
                 f"@font-face {{font-family: Q; font-weight: bold; src: url({q}-Bold.ttf);}}") if q else ""
        self.css = f"""
@font-face {{font-family: S; src: url({font}-Regular.{ext});}}
@font-face {{font-family: S; font-weight: bold; src: url({font}-Bold.{ext});}}
{qface}
* {{font-family: S; margin: 0; padding: 0;}}
.df {{font-family: {'Q' if q else 'S'}; font-size: {9.6 if q else 9.4}pt; line-height: 1.42; color: {s['ink']};}}
.del {{color: {s['dim']}; text-decoration: line-through;}}
.ar {{font-family: S; color: {s['dim']};}}
.to {{font-weight: bold;}}
.say {{font-family: S; font-size: 9.2pt;}}
.nt {{font-size: 7.9pt; line-height: 1.45; color: {s['sub']}; margin-top: 1.5pt;}}
"""
        for k in ("ink", "sub", "dim", "rule", "rail"):
            setattr(self, k, hx(s[k]))
        self._scratch = pymupdf.open().new_page(width=400, height=2000)

    def accent(self, kind): return hx(self.s["kind"][kind][0])
    def tint(self, kind): return hx(self.s["kind"][kind][1])

    def text(self, page, x, y, t, size, w="R", color=None, right=False):
        tw = self.font[w].text_length(t, fontsize=size)
        page.insert_text((x - tw if right else x, y), t, fontsize=size, fontname="F" + w,
                         fontfile=self.ff[w], color=self.ink if color is None else color)
        return tw

    def html_h(self, html, w):
        spare, _ = self._scratch.insert_htmlbox(pymupdf.Rect(0, 0, w, 2000), html, css=self.css, archive=ARCH)
        return 2000 - spare


def esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def body_html(it, quote_at=True):
    at = it["at"] if isinstance(it["at"], str) else ""
    if "to" in it:
        top = (f'<span class="del">{esc(it.get("from", at))}</span> <span class="ar">→</span> '
               f'<span class="to">{esc(it["to"])}</span>')
    else:
        top = f'<span class="say">{esc(it.get("say", ""))}</span>'
        if quote_at and at and len(at) <= 12:
            top = f'{esc(at)} <span class="ar">—</span> ' + top
    h = f'<div class="df">{top}</div>'
    if it.get("note"):
        h += f'<div class="nt">{esc(it["note"])}</div>'
    return h


# ── 교정부호: from → to 차이를 지면 위 부호로 ──────────────────────────────
def proof_ops(frm, to):
    """Ops on the whitespace-free index of frm: join/split k, del a b, rep a b text, ins k text."""
    sm = difflib.SequenceMatcher(None, frm, to, autojunk=False)
    ns = [0]
    for ch in frm:
        ns.append(ns[-1] + (not ch.isspace()))
    ops = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        a, b, old, new = ns[i1], ns[i2], frm[i1:i2].strip(), to[j1:j2].strip()
        if tag == "equal":
            continue
        if not old and not new:
            ops.append(("join" if tag == "delete" else "split", a))
        elif not new:
            ops.append(("del", a, b))
        elif not old:
            ops.append(("ins", a, new))
        else:
            ops.append(("rep", a, b, new))
    if sm.ratio() < 0.5 or len(ops) > 3:
        return [("rep", 0, ns[-1], to.strip())]  # 통째로 바꿈: 길면 수정안은 레일에서만
    return ops

def runs(crs):
    """Group consecutive (rect, line_key) into one rect per line."""
    out = []
    for r, k in crs:
        if out and out[-1][1] == k:
            out[-1][0] |= r
        else:
            out.append([pymupdf.Rect(r), k])
    return [r for r, _ in out]

def draw_proof(pg, cx, crs, ops, col):
    """crs: per-char (rect, line_key) of the `from` text."""
    n = len(crs)
    for op in ops:
        if op[0] in ("join", "split"):
            k = op[1]
            if not 0 < k < n:
                continue
            (l, lk), (r, rk) = crs[k - 1], crs[k]
            if op[0] == "join" and lk == rk:
                for y, d in ((l.y0 + 0.8, -2.2), (l.y1 - 0.6, 2.2)):
                    pg.draw_bezier((l.x1 - 1.6, y), (l.x1 - 0.2, y + d), (r.x0 + 0.2, y + d), (r.x0 + 1.6, y),
                                   color=col, width=0.8)
            elif op[0] == "split":
                x = (l.x1 + r.x0) / 2 if lk == rk else r.x0 - 0.6
                pg.draw_polyline([(x - 2.7, r.y0 - 3.4), (x, r.y0 + 1.6), (x + 2.7, r.y0 - 3.4)], color=col, width=0.9)
        elif op[0] in ("del", "rep"):
            rs = runs(crs[op[1]:op[2]])
            for r in rs:
                y = (r.y0 + r.y1) / 2 + 0.3
                pg.draw_line((r.x0 - 0.6, y), (r.x1 + 0.6, y), color=col, width=0.9)
            if op[0] == "rep" and op[3] and rs:
                over_text(pg, cx, rs[0], op[3], col)
        elif op[0] == "ins" and 0 < op[1] <= n:
            r = crs[min(op[1], n - 1)][0]
            x = r.x0 if op[1] < n else r.x1
            pg.draw_polyline([(x - 2.4, r.y0 + 1.6), (x, r.y0 - 3.0), (x + 2.4, r.y0 + 1.6)], color=col, width=0.9)
            over_text(pg, cx, pymupdf.Rect(x, r.y0, x, r.y1), op[2], col)

def over_text(pg, cx, r, t, col, size=5.8):
    """수정 글자를 행간(고칠 글자 바로 위)에 쓴다. 너무 길면 쓰지 않는다(레일에서 읽음)."""
    tw = cx.font["B"].text_length(t, fontsize=size)
    if len(t) > 6 or tw > max(r.width + 12, 14):
        return
    cx.text(pg, max((r.x0 + r.x1) / 2 - tw / 2, r.x0 + 1.6), r.y0 - 0.2, t, size, "B", col)   # 앞머리 번호와 겹치지 않게


def proof_key(pg, cx, x, y, size=7.6):
    """교정부호 읽는 법: 실제 지면과 같은 부호를 견본 글자 위에 그려 보인다."""
    col, f = cx.accent("고침"), cx.font["R"]
    cx.text(pg, x, y - 12.5, "교정부호", 7.2, "B", cx.sub)
    for chars, gap, ops, label in (("가나", 3.6, [("join", 1)], "붙임"), ("가나", 1.4, [("split", 1)], "띄움"),
                                   ("가", 0, [("del", 0, 1)], "삭제"), ("가", 0, [("rep", 0, 1, "나")], "교체")):
        crs = []
        for i, ch in enumerate(chars):
            w = f.text_length(ch, fontsize=size)
            cx.text(pg, x, y, ch, size, "R", cx.ink)
            crs.append((pymupdf.Rect(x, y - size * 0.88, x + w, y + size * 0.12), 0))
            x += w + (gap if i < len(chars) - 1 else 0)
        draw_proof(pg, cx, crs, ops, col)
        x += 3.5
        x += cx.text(pg, x, y, label, 7.2, "R", cx.sub) + 11


# ── 레일 ────────────────────────────────────────────────────────────────
def entry_height(c):
    return PT + HEADH + 3 + (c["fac"].height + 5 if c.get("fac") else 0) + c["bh"] + PB

def draw_entry(pg, cx, src, pno, x0, x1, c):
    it, top = c["it"], c["top"]
    col = cx.accent(it["kind"])
    pg.draw_line((x0, top), (x1, top), color=cx.rule, width=0.35)
    sq = pymupdf.Rect(x0, top + PT - 0.5, x0 + NUM, top + PT - 0.5 + NUM)
    pg.draw_rect(sq, color=None, fill=col)
    ns = str(c["n"]); size = 7.4 if c["n"] < 10 else 6.6
    cx.text(pg, sq.x0 + NUM / 2 - cx.font["B"].text_length(ns, fontsize=size) / 2, sq.y1 - (NUM - size * 0.72) / 2,
            ns, size, "B", (1, 1, 1))
    x, by = x0 + HANG, top + PT + 8.6
    x += cx.text(pg, x, by, it["kind"], 8, "B", col if cx.s["label"] == "accent" else cx.ink) + 6
    if it.get("why"):
        cx.text(pg, x, by, str(it["why"]), 7.6, "R", cx.dim)
    y = top + PT + HEADH + 3
    if c.get("fac"):
        clip, tgt = c["fac"], pymupdf.Rect(x0 + HANG, y, x0 + HANG + c["fac"].width, y + c["fac"].height)
        pg.draw_rect(tgt, color=None, fill=(1, 1, 1))
        pg.show_pdf_page(tgt, src, pno - 1, clip=clip)
        for r in c["anchors"][0]["rects"]:
            rr = ((r - (R, 0, R, 0)) & clip) + (tgt.x0 - clip.x0, tgt.y0 - clip.y0, tgt.x0 - clip.x0, tgt.y0 - clip.y0)
            if not rr.is_empty:
                c["hl"].append((rr, it["kind"]))
                pg.draw_line((rr.x0, rr.y1 + 1.6), (rr.x1, rr.y1 + 1.6), color=col, width=0.9)
        y += clip.height + 5
    pg.insert_htmlbox(pymupdf.Rect(x0 + HANG, y, x1, y + c["bh"] + 2), c["html"], css=cx.css, archive=ARCH)

def stack(blocks, lo, hi, gap=0):
    """blocks: dicts with want/h → sets top. Push down, then back up from the bottom."""
    y = lo
    for b in blocks:
        b["top"] = max(b["want"], y); y = b["top"] + b["h"] + gap
    lim = hi
    for b in reversed(blocks):
        if b["top"] + b["h"] > lim:
            b["top"] = lim - b["h"]
        lim = b["top"] - gap

def resolve(pt, it):
    qs = it["at"] if isinstance(it["at"], list) else [it["at"]]
    spans = []
    for q in qs:
        spans += pt.find_all(q) if it.get("all") else [pt.find(q, ctx=it.get("ctx"), n=it.get("n", 1))]
    return spans

def columns(pt):
    """Left edges of body-text columns, for reading order."""
    xs = sorted(round(r.x0) for r in pt.lines.values() if r.width > 60)
    cols = []
    for x in xs:
        if not cols or x - cols[-1] > 40:
            cols.append(x)
    return cols


def render(ledger_path, src_path, out_path, pages=None, style="B", font="NotoSansKR",
           layout="article", excerpt=True, marks="proof", tag=""):
    L = yaml.safe_load(open(ledger_path))
    cx = Ctx(style, font)
    src, out = pymupdf.open(src_path), pymupdf.open()
    index, byp, art = {}, {}, None
    for i, it in enumerate(L["items"]):
        if "at" not in it:                      # {art: 제목} 한 줄은 뒤따르는 건들의 기사 제목
            art = it.get("art"); continue
        byp.setdefault(it["p"], []).append((i, dict(it, art=it.get("art", art))))
    for pno in pages or sorted(byp):
        sp = src[pno - 1]
        PW, PH = sp.rect.width, sp.rect.height
        W, mid = PW + 2 * R, R + PW / 2
        pg = out.new_page(width=W, height=PH)
        for x in (0, R + PW):
            pg.draw_rect(pymupdf.Rect(x, 0, x + R, PH), color=None, fill=cx.rail)
        pg.show_pdf_page(pymupdf.Rect(R, 0, R + PW, PH), src, pno - 1)
        if cx.s["edge"]:
            for x in (R, R + PW):
                pg.draw_line((x, 0), (x, PH), color=hx(cx.s["edge"]), width=0.35)
        pt = PageText(sp)
        cols = columns(pt)
        off = (R, 0, R, 0)
        xl = dict(L=(OUT, R - IN), R=(R + PW + IN, W - OUT))
        bw = xl["L"][1] - xl["L"][0] - HANG
        cards = []
        for i, it in byp.get(pno, []):
            try:
                spans = resolve(pt, it)
            except LookupError as e:
                print(f"[{pno}면 장부 {i}행] {e}", file=sys.stderr); continue
            anchors = [dict(rects=[r + off for r in pt.rects(a, b)],
                            chars=[(r + off, k) for r, k in pt.char_rects(a, b)]) for a, b in spans]
            f = anchors[0]["rects"][0]
            c = dict(i=i, it=it, anchors=anchors, hl=[], ly=f.y1 + 1.95,
                     side="L" if (f.x0 + f.x1) / 2 < mid else "R",
                     order=(max([k for k, x in enumerate(cols) if x <= f.x0 - R + 3] or [0]), f.y0))
            if excerpt:
                box = pt.line_box(*spans[0]) + (-1.5, -2, 1.5, 2)
                if box.width > bw:                # 넓은 단은 대상 주변만 잘라 보인다
                    cxm = (f.x0 + f.x1) / 2 - R
                    x0 = min(max(cxm - bw / 2, box.x0), box.x1 - bw)
                    box = pymupdf.Rect(x0, box.y0, x0 + bw, box.y1)
                c["fac"] = box
            c["html"] = body_html(it, quote_at=not excerpt)
            c["bh"] = cx.html_h(c["html"], bw)
            if "to" not in it and not excerpt and c["bh"] > cx.html_h(body_html(it, False), bw):
                c["html"] = c["html"].replace(' <span class="ar">—</span> ', "<br>", 1)
                c["bh"] = cx.html_h(c["html"], bw)
            c["h"] = entry_height(c)
            cards.append(c)

        groups = []
        if layout == "article":                  # 기사별로 묶고, 읽는 순서대로 번호
            names = []
            for c in cards:
                if c["it"]["art"] not in names:
                    names.append(c["it"]["art"])
            for nm in names:
                cs = sorted((c for c in cards if c["it"]["art"] == nm), key=lambda c: c["order"])
                xsm = sorted((c["anchors"][0]["rects"][0].x0 for c in cs))[len(cs) // 2]
                g = dict(name=nm, cards=cs, side="L" if xsm < mid else "R",
                         want=min(c["ly"] for c in cs) - GH - 12, h=GH + sum(c["h"] for c in cs))
                for c in cs:
                    c["side"] = g["side"]
                groups.append(g)
            # 넘침 처리: ① 묶음 사이 여백 축소 ② 맨 아래 묶음을 반대쪽 레일로 ③ 줄 발췌 생략 ④ 경고
            room, gap = BOT - TOP, 16
            def need(side, gap):
                gs = [g for g in groups if g["side"] == side]
                return sum(g["h"] for g in gs) + gap * (len(gs) - 1)
            if max(need("L", gap), need("R", gap)) > room:
                gap = 6
            for side, other in ("LR", "RL"):
                while need(side, gap) > room:
                    g = max((g for g in groups if g["side"] == side), key=lambda g: g["want"])
                    if need(other, gap) + g["h"] + gap > room:
                        break
                    g["side"] = other
                    for c in g["cards"]:
                        c["side"] = other
            if max(need("L", gap), need("R", gap)) > room and excerpt:
                for g in groups:
                    for c in g["cards"]:
                        c.pop("fac", None); c["h"] = entry_height(c)
                    g["h"] = GH + sum(c["h"] for c in g["cards"])
                print(f"[{pno}면] 레일이 넘쳐 줄 발췌를 생략했습니다", file=sys.stderr)
            if max(need("L", gap), need("R", gap)) > room:
                print(f"[{pno}면] 지적이 너무 많아 레일에 다 들어가지 않습니다. 장부를 줄이거나 면을 나눠 주세요", file=sys.stderr)
            groups.sort(key=lambda g: (g["side"] != "L", g["want"]))
            cards = [c for g in groups for c in g["cards"]]
            for side in "LR":
                stack([g for g in groups if g["side"] == side], TOP, BOT, gap=gap)
            for g in groups:
                y = g["top"] + GH
                for c in g["cards"]:
                    c["top"] = y; y += c["h"]
        else:
            cards.sort(key=lambda c: (c["side"] != "L", c["ly"]))
            for c in cards:
                c["want"] = c["ly"]
            for side in "LR":
                stack([c for c in cards if c["side"] == side], TOP, BOT)
        for n, c in enumerate(cards, 1):
            c["n"] = n; index[f"{pno}-{n}"] = c["i"]

        # 지면 위 표시
        for c in cards:
            it = c["it"]; col = cx.accent(it["kind"])
            at = it["at"] if isinstance(it["at"], str) else ""
            frm = it.get("from", at)
            ops = proof_ops(frm, it["to"]) if marks == "proof" and "to" in it and frm else None
            o = norm(at).find(norm(frm)) if ops else -1
            for k, a in enumerate(c["anchors"]):
                c["hl"] += [(pymupdf.Rect(r.x0, r.y0 + 0.5, r.x1, r.y1 - 0.3), it["kind"]) for r in a["rects"]]
                if ops and o >= 0:
                    draw_proof(pg, cx, a["chars"][o:o + len(norm(frm))], ops, col)
                else:
                    for r in a["rects"]:
                        pg.draw_line((r.x0, r.y1 + 1.95), (r.x1, r.y1 + 1.95), color=col, width=0.9)
                r0, last = a["rects"][0], a["rects"][-1]
                # 번호: 범주 색 사각형. 교정부호 모드에선 행간 글자와 겹치지 않게 앞머리에 둔다
                px, py = (r0.x0 - 2.8, r0.y0 - 0.6) if marks == "proof" else (last.x1 + 2.8, last.y0 - 0.6)
                pg.draw_rect(pymupdf.Rect(px - 3.6, py - 3.6, px + 3.6, py + 3.6), color=(1, 1, 1), fill=col, width=0.4)
                ns = str(c["n"]); size = 5.2 if c["n"] < 10 else 4.5
                cx.text(pg, px - cx.font["B"].text_length(ns, fontsize=size) / 2, py + size * 0.36, ns, size, "B", (1, 1, 1))
                if layout == "aligned":           # 가장자리 눈금 + 레일 안 연결선(첫 위치만)
                    ly = r0.y1 + 1.95
                    aside = "L" if (r0.x0 + r0.x1) / 2 < mid else "R"
                    e, d = (R, 1) if aside == "L" else (R + PW, -1)
                    pg.draw_line((e + 3 * d, ly), (e + 11 * d, ly), color=col, width=0.6)
                    if k == 0 and aside == c["side"]:
                        pg.draw_polyline([(e + 3 * d, ly), (e - 4 * d, ly), (e - IN * d, c["top"])], color=col, width=0.45)

        for g in groups:
            x0, x1 = xl[g["side"]]
            pg.draw_line((x0, g["top"]), (x1, g["top"]), color=cx.ink, width=0.9)
            cx.text(pg, x0, g["top"] + 13.2, str(g["name"]), 8.8, "B")
            cx.text(pg, x1, g["top"] + 13.2, f'{len(g["cards"])}건', 7.6, "R", cx.dim, right=True)
        for c in cards:
            draw_entry(pg, cx, src, pno, *xl[c["side"]], c)
        for c in cards:                          # 형광 표시는 곱하기 합성 주석: 글자를 가리지 않는다
            for kind in ORDER:
                qs = [r.quad for r, k in c["hl"] if k == kind]
                if qs:
                    an = pg.add_highlight_annot(qs)
                    an.set_colors(stroke=cx.tint(kind))
                    an.set_info(title="교열", content=f'{c["n"]} {kind}'); an.update()

        # 레일 머리: 왼쪽은 문서 이름과 면, 오른쪽은 일러두기(범주 · 건수 · 할 일)
        (lx0, lx1), (rx0, rx1) = xl["L"], xl["R"]
        for x0, x1 in (xl["L"], xl["R"]):
            pg.draw_line((x0, HEAD_Y), (x1, HEAD_Y), color=cx.ink, width=1.2)
            pg.draw_line((x0, 1280.1), (x1, 1280.1), color=cx.ink, width=0.6)
        by = HEAD_Y - 8
        cx.text(pg, lx0, by - 20, "포항공대신문 기자 교열", 7.6, "M", cx.sub)
        tw = cx.text(pg, lx0, by, f'제{L["issue"]}호 {pno}면', 12, "B")
        cx.text(pg, lx0 + tw + 6, by, str(L.get("pages", {}).get(pno, "")), 12, "R", cx.sub)
        cx.text(pg, lx1, by, f"{len(cards)}건", 12, "R", cx.sub, right=True)
        for k, kind in enumerate(ORDER):
            y, col = by - 0.4 - (len(ORDER) - 1 - k) * 11.8, cx.accent(kind)
            n = sum(1 for c in cards if c["it"]["kind"] == kind)
            pg.draw_rect(pymupdf.Rect(rx0, y - 6.9, rx0 + 7.2, y + 0.3), color=None, fill=col)
            cx.text(pg, rx0 + 11.5, y, kind, 8.2, "B", col if cx.s["label"] == "accent" else cx.ink)
            cx.text(pg, rx0 + 47, y, str(n), 8.2, "M", cx.ink if n else cx.dim, right=True)
            cx.text(pg, rx0 + 57, y, KEY[kind], 7.8, "R", cx.sub)
        # 레일 꼬리: 왼쪽은 날짜와 판, 오른쪽은 교정부호 읽는 법
        d = L.get("date", "")
        d = f"{d.year}. {d.month}. {d.day}." if hasattr(d, "year") else str(d)
        cx.text(pg, lx0, 1293, " · ".join(v for v in (d, tag or str(L.get("version", ""))) if v), 7.2, "R", cx.dim)
        if marks == "proof":
            proof_key(pg, cx, rx0, 1305)
    out.subset_fonts()
    out.save(out_path, garbage=4, deflate=True)
    json.dump(index, open(os.path.splitext(out_path)[0] + ".index.json", "w"), ensure_ascii=False)
    return out_path


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("ledger"); ap.add_argument("src"); ap.add_argument("out")
    ap.add_argument("--pages", default=None)
    ap.add_argument("--style", default="B", choices=list(STYLES))
    ap.add_argument("--font", default="NotoSansKR")
    ap.add_argument("--layout", default="article", choices=["aligned", "article"])
    ap.add_argument("--no-excerpt", action="store_true")
    ap.add_argument("--marks", default="proof", choices=["hl", "proof"])
    ap.add_argument("--tag", default="")
    a = ap.parse_args()
    render(a.ledger, a.src, a.out, [int(x) for x in a.pages.split(",")] if a.pages else None,
           a.style, a.font, a.layout, not a.no_excerpt, a.marks, a.tag)
