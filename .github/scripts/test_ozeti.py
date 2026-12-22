"""pytest JUnit XML'inden işletim sistemi başına özet (GitHub iş özeti). Atlanan testler gerekçesiyle listelenir;
çalıştırılamayan testler başarılı gibi gösterilmez."""
import os
import sys
import xml.etree.ElementTree as ET

if hasattr(sys.stdout, "reconfigure"):          # Windows konsolu (cp1252) emoji/Türkçe yazamaz
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
path, label = sys.argv[1], sys.argv[2]
out = os.environ.get("GITHUB_STEP_SUMMARY")
try:
    root = ET.parse(path).getroot()
except (OSError, ET.ParseError) as e:
    text = f"### {label}: test sonucu okunamadı ({e}) — testler ÇALIŞMADI\n"
else:
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    n = sum(int(s.get("tests", 0)) for s in suites)
    f = sum(int(s.get("failures", 0)) for s in suites)
    e = sum(int(s.get("errors", 0)) for s in suites)
    sk = sum(int(s.get("skipped", 0)) for s in suites)
    ok = n - f - e - sk
    icon = "✅" if f == e == 0 and n > 0 else "❌"
    lines = [f"### {icon} {label}: {ok} geçti, {f} başarısız, {e} hata, {sk} atlandı (toplam {n})"]
    for tc in root.iter("testcase"):
        for kind in ("failure", "error", "skipped"):
            el = tc.find(kind)
            if el is not None:
                msg = (el.get("message") or "").replace("\n", " ")[:200]
                lines.append(f"- **{kind}** `{tc.get('classname')}::{tc.get('name')}` — {msg}")
    text = "\n".join(lines) + "\n"
print(text)
if out:
    with open(out, "a", encoding="utf-8") as fh:
        fh.write(text + "\n")
