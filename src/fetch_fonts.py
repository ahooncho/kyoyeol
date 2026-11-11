"""fonts/에 본고딕·본명조 TTF를 만든다(한 번만). google/fonts의 가변 글꼴에서 굵기별로 뽑는다."""
import os, urllib.request
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

FD = os.environ.get("KYOYEOL_FONTS", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "fonts"))
BASE = "https://raw.githubusercontent.com/google/fonts/main/ofl/"
os.makedirs(FD, exist_ok=True)
for path, fam in (("notosanskr/NotoSansKR%5Bwght%5D.ttf", "NotoSansKR"), ("notoserifkr/NotoSerifKR%5Bwght%5D.ttf", "NotoSerifKR")):
    want = [(n, w) for n, w in (("Regular", 400), ("Medium", 500), ("Bold", 700))
            if not os.path.exists(os.path.join(FD, f"{fam}-{n}.ttf"))]
    if not want:
        continue
    tmp = os.path.join(FD, fam + "-var.ttf")
    urllib.request.urlretrieve(BASE + path, tmp)
    for n, w in want:
        instantiateVariableFont(TTFont(tmp), {"wght": w}).save(os.path.join(FD, f"{fam}-{n}.ttf"))
        print(fam, n)
    os.remove(tmp)
