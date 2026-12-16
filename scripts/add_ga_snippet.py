#!/usr/bin/env python3
"""모든 HTML 페이지 <head>에 GA4 gtag.js 스니펫을 넣는다.

한 번 넣은 뒤에는 다시 넣지 않는다(이미 있으면 건너뜀).
data/*.html 은 scripts/update_daily_data.py 의 HEAD 틀로 매일 새로 만들어지므로,
이 스크립트는 그 파일은 건드리지 않고 update_daily_data.py 쪽 틀에 따로 넣는다.
"""
from pathlib import Path

MEASUREMENT_ID = "G-GY7LCYFGV1"

SNIPPET = """<script async src="https://www.googletagmanager.com/gtag/js?id={mid}"></script>
<script>
window.dataLayer = window.dataLayer || [];
function gtag(){{dataLayer.push(arguments);}}
gtag('js', new Date());
gtag('config', '{mid}');
</script>
""".format(mid=MEASUREMENT_ID)

ROOT = Path(__file__).resolve().parent.parent
TARGETS = [
    ROOT / "index.html",
    ROOT / "about.html",
    ROOT / "privacy.html",
    ROOT / "404.html",
] + sorted((ROOT / "tools").glob("*.html"))


def main() -> None:
    done, skipped = [], []
    for path in TARGETS:
        text = path.read_text(encoding="utf-8")
        if "googletagmanager.com/gtag/js" in text:
            skipped.append(path.name)
            continue
        if "</head>" not in text:
            print(f"건너뜀(</head> 없음): {path.name}")
            continue
        text = text.replace("</head>", SNIPPET + "</head>", 1)
        path.write_text(text, encoding="utf-8")
        done.append(path.name)
    print(f"삽입 {len(done)}개: {', '.join(done)}")
    if skipped:
        print(f"이미 있음 {len(skipped)}개: {', '.join(skipped)}")


if __name__ == "__main__":
    main()
