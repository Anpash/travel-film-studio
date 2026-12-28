"""Rebuild the offline user manual from the skill references with Python-Markdown."""
from html.parser import HTMLParser
from pathlib import Path
import markdown

root = Path(__file__).resolve().parents[1]
refs = root / "skills/pashkevich-travel-film/references"
guide = (refs / "user-guide.md").read_text("utf8").replace("(tools.md)", "(#tools)")
tools = (refs / "tools.md").read_text("utf8").replace("(user-guide.md)", "(#install)")
text = guide + '\n\n<a id="tools"></a>\n\n' + tools
body = markdown.markdown(text, extensions=["tables", "fenced_code", "sane_lists"])
page = """<!doctype html>
<html lang="ru"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Рассказы · Руководство пользователя</title>
<style>
:root{color-scheme:light;--green:#115450;--ink:#172e31}
*{box-sizing:border-box}
body{margin:0;background:#f8f6f0;color:var(--ink);font:17px/1.62 system-ui,sans-serif}
header{background:#113b3a;color:#fff;padding:1.6rem 0}
header div,main{max-width:880px;padding:0 6vw;margin:auto;box-sizing:content-box}
header div{display:flex;justify-content:space-between;align-items:center;gap:1em;flex-wrap:wrap}
header strong{letter-spacing:.13em;font-size:.9em}
header span{font-size:.92em;color:#bce5d8}
main{padding-bottom:5em}
h1,h2,h3{line-height:1.18;text-wrap:balance}
h1{font:normal clamp(2.2rem,4.7vw,3.8rem)/1.07 Georgia,serif;letter-spacing:-.03em;margin:1.1em 0 .65em}
h2{border-top:1px solid #b5c5bf;color:var(--green);padding-top:1.2em;margin:2.1em 0 .8em}
h3{margin:1.6em 0 .7em}
a{color:#00635e;text-underline-offset:.2em}
a:hover{color:#9e4b22}
li{margin-bottom:.55em}
code{font:90%/1.55 ui-monospace,Consolas,monospace;background:#e6ede8;padding:.15em .28em;border-radius:4px;overflow-wrap:anywhere}
pre{background:#143537;color:#f9f8ee;border-radius:.5em;padding:1em;white-space:pre-wrap;overflow-wrap:anywhere}
pre code,blockquote code{background:transparent;padding:0}
blockquote{border-left:.22em solid #bd6b39;margin:1em 0;padding:.1em 1.3em;background:#f1eade}
table{width:100%;border-collapse:collapse;font-size:.93em;overflow-wrap:anywhere}
th,td{text-align:left;vertical-align:top;padding:.65rem;border-bottom:1px solid #cfdbd6}
th{background:#dde9e3}
td:first-child{width:32%;font-weight:550}
@media(max-width:600px){body{font-size:16px}ol,ul{padding-left:1.4em}th,td{padding:.45rem}}
@media print{body{background:white;font:11pt/1.45 Arial,sans-serif}main{padding:0}header{background:white;color:#123}header span{color:#123}h1{break-before:page;font-size:26pt}h1:first-child{break-before:auto}h2,h3{break-after:avoid}tr,pre,blockquote{break-inside:avoid}pre{color:#123;border:1px solid #bbb}}
</style></head>
<body><header><div><strong>РАССКАЗЫ</strong><span>Андрей Пашкевич · Windows и macOS</span></div></header>
<main>""" + body + """
<p><a href="#install">К началу руководства ↑</a></p>
</main></body></html>
"""


class Check(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()
        self.links = set()

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if "id" in values:
            self.ids.add(values["id"])
        target = values.get("href", "")
        if target and not target.startswith("https://"):
            assert target.startswith("#"), target
            self.links.add(target[1:])


check = Check()
check.feed(page)
assert not check.links - check.ids
assert len(check.links) >= 9
(root / "Руководство.html").write_text(page, encoding="utf8")
