"""apps_script/front/Calview.html 만들기: 캘리 확인 3D 화면 코드를 front(Apps Script)용 한 파일로 묶는다.

    .venv/bin/python scripts/build_front_calview.py

- 원본은 apps_script/front/src/calview.js · calview.css. 화면을 고칠 때는 여기를 고친다.
- Apps Script에는 정적 파일을 둘 수 없어 three.js·pdf-lib은 jsDelivr에서 받는다. src/vendor에 둔 npm 원본과
  같은 버전이고, 그 파일로 계산한 무결성 해시(SRI)를 붙여 내용이 바뀌면 브라우저가 거부한다.
- OrbitControls는 'three' 이름으로 불러오는데 Apps Script에서는 import map을 쓸 수 없어서,
  그 코드를 이 파일 안에 넣고 불러오는 주소만 jsDelivr로 바꾼다.
- tests/test_calview.py가 이 파일이 최신인지 검사한다. calview.js를 고치면 다시 실행한다.
"""

import base64
import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "apps_script" / "front" / "src"
OUT = ROOT / "apps_script" / "front" / "Calview.html"

THREE_VERSION = "0.170.0"
PDFLIB_VERSION = "1.17.1"
THREE_URL = f"https://cdn.jsdelivr.net/npm/three@{THREE_VERSION}/build/three.module.min.js"
PDFLIB_URL = f"https://cdn.jsdelivr.net/npm/pdf-lib@{PDFLIB_VERSION}/dist/pdf-lib.min.js"


def sri(path: Path) -> str:
    return "sha384-" + base64.b64encode(hashlib.sha384(path.read_bytes()).digest()).decode()


def build() -> str:
    css = (STATIC / "calview.css").read_text(encoding="utf-8")
    view = (STATIC / "calview.js").read_text(encoding="utf-8")
    orbit = (STATIC / "vendor" / "three" / "OrbitControls.js").read_text(encoding="utf-8")
    orbit, n = re.subn(r"from '\./three\.module\.min\.js';", f"from '{THREE_URL}';", orbit)
    if n != 1:
        raise SystemExit("OrbitControls.js의 import 줄을 찾지 못했습니다")
    orbit = orbit.replace("export { OrbitControls };", "")
    view, n = re.subn(r"^export function mountCalview", "function mountCalview", view, flags=re.M)
    if n != 1:
        raise SystemExit("calview.js에서 mountCalview를 찾지 못했습니다")
    three_sri = sri(STATIC / "vendor" / "three" / "three.module.min.js")
    pdflib_sri = sri(STATIC / "vendor" / "pdf-lib" / "pdf-lib.min.js")
    return f"""<!-- 자동 생성 파일: 직접 고치지 말고 apps_script/front/src/calview.js·calview.css를 고친 뒤
     .venv/bin/python scripts/build_front_calview.py 를 실행한다. Index.html이 include_('Calview')로 넣는다. -->
<style>
{css}</style>
<link rel="modulepreload" href="{THREE_URL}" integrity="{three_sri}" crossorigin="anonymous">
<script src="{PDFLIB_URL}" integrity="{pdflib_sri}" crossorigin="anonymous"></script>
<script type="module">
import * as THREE from '{THREE_URL}';

// ── OrbitControls (three.js r{THREE_VERSION.split('.')[1]}, MIT 라이선스, examples/jsm/controls/OrbitControls.js) ──
{orbit}
// ── 캘리 확인 화면 (apps_script/front/src/calview.js) ──
{view}
window.mountCalview = function (o) {{
  return mountCalview(Object.assign({{ THREE: THREE, OrbitControls: OrbitControls, PDFLib: window.PDFLib }}, o));
}};
</script>
"""


if __name__ == "__main__":
    OUT.write_text(build(), encoding="utf-8")
    print(f"wrote {OUT.relative_to(ROOT)}", file=sys.stderr)
