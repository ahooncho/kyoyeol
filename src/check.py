"""렌더러가 확정 시안과 똑같이 그리는지 확인한다.  usage: python src/check.py
479호 2면을 새로 그려 ref/확정시안_479_2면.pdf와 픽셀 단위로 비교한다.
디자인을 일부러 바꿨다면(사용자 컨펌 후) 새 결과물로 ref/확정시안_479_2면.pdf를 갈아 끼운다."""
import os, sys, tempfile
import numpy as np, pymupdf
ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from render import render

out = os.path.join(tempfile.mkdtemp(), "check.pdf")
render(os.path.join(ROOT, "data/479/ledger_p2.yaml"), os.path.join(ROOT, "data/479/479_조판본_원본.pdf"), out, [2])
a = pymupdf.open(out)[0].get_pixmap(dpi=100)
b = pymupdf.open(os.path.join(ROOT, "ref/확정시안_479_2면.pdf"))[0].get_pixmap(dpi=100)
if (a.width, a.height) != (b.width, b.height):
    sys.exit(f"다름: 크기 {a.width}x{a.height} ≠ {b.width}x{b.height}")
d = np.abs(np.frombuffer(a.samples, np.uint8).astype(int) - np.frombuffer(b.samples, np.uint8).astype(int)) > 8
n = int(d.sum())
print("같음: 확정 시안과 일치합니다" if n == 0 else f"다름: {n}개 값이 다릅니다. 디자인이 확정 시안에서 벗어났습니다")
sys.exit(1 if n else 0)
