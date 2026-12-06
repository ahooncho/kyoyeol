"""일괄 교열 취합기: 최종 원고(.hwpx 또는 구 .hwp) 1개 이상과 feedback.yaml을 받아
필요 시 .hwp → .hwpx 자동 변환 후 네이티브 한글 메모가 주입된 취합 .hwpx를 일괄 생성한다.

usage:
  python src/merge_all.py --orig data/480/480_조판본_원본.pdf --feedback data/480/feedback.yaml \
      --out-dir out/merged/ 최종원고1.hwpx 최종원고2.hwp ...
"""
import argparse
import os
import sys
import tempfile
import unicodedata
import zipfile

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from align import align_feedback
from collect import collect_hwpx
from hwp_to_hwpx import DEFAULT_TEMPLATE, convert_hwp_to_hwpx
from inject_hwpx import inject_hwpx


def merge_one(manuscript_path, orig_pdf, feedback_items, out_hwpx, template_path=DEFAULT_TEMPLATE, forced_page=None):
    tmp_hwpx = None
    work_hwpx = manuscript_path
    if manuscript_path.lower().endswith(".hwp"):
        fd, tmp_hwpx = tempfile.mkstemp(suffix=".hwpx")
        os.close(fd)
        convert_hwp_to_hwpx(manuscript_path, tmp_hwpx, template_path=template_path)
        work_hwpx = tmp_hwpx

    try:
        aligned = align_feedback(work_hwpx, orig_pdf, feedback_items, forced_page=forced_page)
        n_injected = inject_hwpx(work_hwpx, aligned, out_hwpx)
        # Strict validation: namespaces + round-trip memo count
        with zipfile.ZipFile(out_hwpx) as z:
            sec = z.read("Contents/section0.xml").decode("utf-8")
            assert "ns0:" not in sec and "ns1:" not in sec, "Namespace corruption"
        rt = collect_hwpx(out_hwpx)
        expected = len(aligned["merged_memos"]) + (
            1 if aligned["unanchored_memos"] and not any(m["para"] == 0 for m in aligned["merged_memos"]) else 0
        )
        assert len(rt) == expected, f"Round-trip mismatch: {len(rt)} != {expected}"
        return aligned, n_injected, len(rt)
    finally:
        if tmp_hwpx and os.path.exists(tmp_hwpx):
            os.remove(tmp_hwpx)


def main():
    ap = argparse.ArgumentParser(description="최종 원고(.hwp/.hwpx) 일괄 교열 메모 취합기")
    ap.add_argument("--orig", required=True, help="인디자인 원본 조판본 PDF")
    ap.add_argument("--feedback", required=True, help="collect.py 출력 feedback.yaml")
    ap.add_argument("--out-dir", required=True, help="취합 .hwpx 저장 폴더")
    ap.add_argument("--template", default=DEFAULT_TEMPLATE, help=".hwp 변환용 본지 양식 .hwpx")
    ap.add_argument("--prefix", default="취합-", help="출력 파일명 접두사")
    ap.add_argument("manuscripts", nargs="+", help="최종 원고 .hwpx/.hwp 파일들")
    args = ap.parse_args()

    fb = yaml.safe_load(open(args.feedback, encoding="utf-8")) or {}
    items = fb.get("items", fb) if isinstance(fb, dict) else fb
    os.makedirs(args.out_dir, exist_ok=True)

    ok = 0
    for mpath in args.manuscripts:
        base = unicodedata.normalize("NFC", os.path.basename(mpath))
        stem = os.path.splitext(base)[0]
        stem = stem[3:] if stem.startswith("최종-") else stem
        out_path = os.path.join(args.out_dir, f"{args.prefix}{stem}.hwpx")
        try:
            aligned, n_inj, n_rt = merge_one(mpath, args.orig, items, out_path, template_path=args.template)
            ok += 1
            print(
                f"[OK] {aligned['article_page']:2d}면 | 메모 {n_rt:2d}개 "
                f"(본문 {len(aligned['merged_memos'])}, 지면 {len(aligned['unanchored_memos'])}) | {os.path.basename(out_path)}"
            )
        except Exception as e:
            print(f"[ERR] {base}: {e}", file=sys.stderr)
    print(f"\n총 {ok}/{len(args.manuscripts)}건 취합 완료 → {args.out_dir}")


if __name__ == "__main__":
    main()
