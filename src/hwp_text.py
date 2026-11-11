"""원고 파일(hwp/hwpx)에서 본문 텍스트를 뽑는다.  usage: python hwp_text.py 원고.hwp [...]"""
import re, struct, sys, zipfile, zlib


def hwpx_text(path):
    out = []
    with zipfile.ZipFile(path) as z:
        for name in sorted(n for n in z.namelist() if re.match(r"Contents/section\d+\.xml", n)):
            xml = z.read(name).decode("utf-8")
            for para in re.findall(r"<hp:p[ >].*?</hp:p>", xml, re.S):
                out.append("".join(re.findall(r"<hp:t[^>]*>([^<]*)</hp:t>", para)))
    return "\n".join(out).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def hwp_text(path):
    import olefile
    ole = olefile.OleFileIO(path)
    packed = ole.openstream("FileHeader").read()[36] & 1
    out = []
    for sec in sorted((s for s in ole.listdir() if s[0] == "BodyText"), key=lambda s: int(s[1][7:])):
        data = ole.openstream(sec).read()
        if packed:
            data = zlib.decompress(data, -15)
        i = 0
        while i < len(data):
            h, = struct.unpack_from("<I", data, i)
            tag, size = h & 0x3FF, h >> 20
            i += 4
            if size == 0xFFF:
                size, = struct.unpack_from("<I", data, i); i += 4
            if tag == 67:                                   # HWPTAG_PARA_TEXT
                rec, j, t = data[i:i + size], 0, []
                while j + 1 < len(rec):
                    c, = struct.unpack_from("<H", rec, j)
                    if c < 32 and c not in (0, 10, 13) and c < 24:        # 8글자짜리 제어 문자(탭 포함)
                        if c == 9:
                            t.append("\t")
                        j += 16; continue
                    if c == 10 or c >= 32:
                        t.append("\n" if c == 10 else chr(c))
                    j += 2
                out.append("".join(t))
            i += size
    return "\n".join(out)


def read(path):
    return hwpx_text(path) if path.lower().endswith(".hwpx") else hwp_text(path)


if __name__ == "__main__":
    for p in sys.argv[1:]:
        print(f"===== {p} =====")
        print(read(p))
