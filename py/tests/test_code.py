"""
自测：代码查看那一块（wp/code 和 wp/ui/code_view.py、code_colors.py）。不开窗口（Qt 的 offscreen），数据放在临时文件夹。

    python py/tests/test_code.py

照 C# 版的 tools/codetest 来：
- expect：一批样本，名字里带 .ok. 的应当没错、带 .bad. 的应当有错（.bad.L7. 还要求错在第 7 行），每个样本用 \\n 和 \\r\\n 各查一遍；
- scan：扫一批（应当都是好的）文件，不能报错——只用这个项目自己的文件（C#、XAML、xshd、JSON、自己这块的 Python），不碰别的文件夹；
- mutate：把好文件故意改坏一处（删一个右括号、一个引号、一个 fi/done/esac、一个行末冒号），看查出多少；
- fuzz：每种检查都跑一遍每个样本，不能出意外、位置不能越界；
- rules / tokens：每份上色规则都能读、每种颜色都能归类，每种语言的样本都能上色（还要够快，不能卡住）；
- netregex：没有 regex 模块时跑 .NET 正则的退路（\\G、不定长的后顾、字符集里的 \\p{L}）；
再加上 CodeView 的设置、检查、显示和「配色和显示」对话框。
"""
import importlib
import json
import os
import random
import re
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]            # py/
REPO = SRC.parent
DEPS = Path(os.environ.get("WORKPANEL_PY_PACKAGES") or Path.home() / ".workpanel" / "py-packages")
os.environ["QT_QPA_PLATFORM"] = "offscreen"
work = Path(tempfile.mkdtemp(prefix="wp-code-"))
os.environ["WORKPANEL_PY_DATA"] = str(work / "data")
sys.path[:0] = [str(SRC), str(DEPS)]

from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

from wp.code import checks, issues, languages, theme, xshd  # noqa: E402

failed = 0
passed = 0


def check(ok, what):
    global failed, passed
    if ok:
        passed += 1
    else:
        failed += 1
    print(("PASS  " if ok else "FAIL  ") + what)


def pump(seconds=0.2, until=None):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        if until is not None and until():
            return True
        time.sleep(0.01)
    return until() if until is not None else True


def lang(name):
    return languages.by_id(name)


# ═════════════════════════ 认语言 ═════════════════════════

DETECT = [
    ("/etc/nginx/nginx.conf", "", "nginx"), ("/etc/nginx/conf.d/site", "server {\n}\n", "nginx"),
    ("/srv/app/site.conf", "server {\n  listen 80;\n}\n", "nginx"), ("/etc/my.conf", "[mysqld]\nport=3306\n", "ini"),
    ("/root/.bashrc", "", "shell"), ("/usr/local/bin/run", "#!/usr/bin/env bash\necho hi\n", "shell"),
    ("/usr/local/bin/tool", "#!/usr/bin/env python3\nprint(1)\n", "python"), ("/x/y.py", "", "python"),
    ("/x/app.json", "{}", "json"), ("/x/tsconfig.json", "{}", "jsonc"), ("/x/tsconfig.base.json", "{}", "jsonc"),
    ("/x/.vscode/settings.json", "{}", "jsonc"), ("/x/.eslintrc.json", "{}", "jsonc"), ("/x/events.jsonl", "{}", "jsonl"),
    ("/x/docker-compose.yml", "", "yaml"), ("/x/docker-compose", "", "yaml"), ("/x/Dockerfile", "", "dockerfile"),
    ("/x/Dockerfile.prod", "", "dockerfile"), ("/x/.env.local", "", "ini"), ("/x/nginx.conf.bak", "", "nginx"),
    ("/x/config.json.example", "{}", "json"), ("/var/log/syslog", "", "log"), ("/var/log/nginx/access.log.1", "", "log"),
    ("/x/app.service", "", "ini"), ("/x/main.go", "", "go"), ("/x/lib.rs", "", "rust"), ("/x/a.c", "", "c"),
    ("/x/a.cs", "", "csharp"), ("/x/A.java", "", "java"), ("/x/a.lua", "", "lua"), ("/x/a.php", "", "php"),
    ("/x/a.inc", "no php here", "text"), ("/x/a.inc", "<?php echo 1;", "php"), ("/x/web.config", "<configuration/>", "xml"),
    ("/x/app.config", "key=value", "ini"), ("/x/a.sql", "", "sql"), ("/x/a.ts", "", "typescript"), ("/x/a.tsx", "", "jsx"),
    ("/x/a.js", "", "javascript"), ("/x/a.mjs", "", "javascript"), ("/x/a.md", "", "markdown"), ("/x/a.patch", "", "diff"),
    ("/x/data", "{\"a\": 1}", "json"), ("/x/.prettierrc", "{\n  // c\n  \"a\": 1,\n}", "jsonc"), ("/x/page", "<?xml version=\"1.0\"?><a/>", "xml"),
    ("/x/index", "<!DOCTYPE html><html></html>", "html"), ("/etc/cron.d/backup", "0 5 * * * root x\n", "crontab"),
    ("/var/spool/cron/crontabs/root", "", "crontab"), ("/x/notes", "hello", "text"), ("/x/a.unknown", "hello", "text"),
    ("/x/gitk", "#!/bin/sh\n# the next line restarts using wish \\\nexec wish \"$0\" -- \"$@\"\n", "text"),
    ("/x/script", "#!/usr/bin/node\nconsole.log(1)\n", "javascript"), ("C:\\work\\a.yaml", "", "yaml"),
    ("/x/requirements.txt", "", "text"), ("/x/Makefile", "", "makefile"), ("/x/a.ps1", "", "powershell"),
]


def test_detect():
    bad = [(p, want, languages.detect(p, t)["id"]) for p, t, want in DETECT if languages.detect(p, t)["id"] != want]
    check(not bad, f"detect: {len(DETECT)} paths get the right language {bad[:5]}")
    check(all(l["highlight"] == "" or xshd.get(l["highlight"]) is not None for l in languages.ALL),
          "detect: every language's highlight rules can be loaded")


# ═════════════════════════ expect 样本 ═════════════════════════
# (名字, 文字[, 语言]) —— 名字里 .ok. 没错，.bad. 有错，.bad.L7. 错在第 7 行；语言不给就按去掉标记的名字认

SAMPLES = [
    # ───── Python ─────
    ("basic.ok.py", 'import os\n\n\nclass A(object):\n    """文档\n    字符串"""\n\n    def f(self, x: int = 1) -> int:\n        if x == 1 and (x\n                       > 0):\n            return x\n        elif x:\n            pass\n        else:\n            return -x\n\n\n@decorator(1)\nasync def g():\n    async with a as b:\n        await b\n    return [i for i in range(3) if i]\n'),
    ("fstrings.ok.py", 'name = "x"\nprint(f"{name!r:>{10}}")\nprint(f"{name["a"]}")\nprint(f"{{literal}} {name}")\nprint(rf"\\d{name}")\nprint(f"""\n{name}\n""")\nx = f"{\'a\' if name else \'b\'}"\n'),
    ("match.ok.py", 'match command:\n    case ["go", direction]:\n        pass\n    case _:\n        pass\nmatch = 1\ncase = 2\nprint(match, case)\n'),
    ("walrus.ok.py", 'if (n := len(a)) > 10:\n    print(n)\nwhile chunk := f.read(10):\n    pass\nf = lambda x=1: x\nif all(x == 1 for x in y):\n    pass\n'),
    ("continuation.ok.py", 'x = 1 + \\\n    2\nif a and \\\n        b:\n    pass\nd = {\n    "a": 1,\n}\ns = """a\n    b"""\n'),
    ("semicolons.ok.py", 'import sys; print(sys.argv)\nfor i in range(3): print(i)\nclass E(Exception): pass\ntry:\n    x = 1\nexcept (ValueError, TypeError) as e:\n    raise\nfinally:\n    pass\n'),
    ("missing_colon.bad.L1.py", 'def f(x)\n    return x\n'),
    ("missing_colon_if.bad.L2.py", 'x = 1\nif x > 1\n    print(x)\n'),
    ("unclosed_paren.bad.L2.py", 'def f(x):\n    return (x + 1\n\nprint(f(2))\n'),
    ("unclosed_string.bad.L2.py", 'x = 1\ny = "abc\nz = 2\n'),
    ("unclosed_triple.bad.L2.py", 'x = 1\ny = """abc\nz = 2\n'),
    ("bad_indent.bad.L4.py", 'def f():\n    if x:\n        return 1\n  return 2\n'),
    ("unexpected_indent.bad.L2.py", 'x = 1\n    y = 2\n'),
    ("expected_indent.bad.L1.py", 'def f():\nreturn 1\n'),
    ("tab_mix.bad.L3.py", 'if x:\n        a = 1\n\tb = 2\n'),
    ("bare_equals.bad.L1.py", 'if x = 1:\n    pass\n'),
    ("else_if.bad.L3.py", 'if x:\n    pass\nelse if y:\n    pass\n'),
    ("fstring_brace.bad.L1.py", 'x = f"{name"\n'),
    ("backslash_space.bad.L1.py", 'x = 1 + \\ \n    2\n'),
    ("extra_paren.bad.L1.py", 'print(1))\n'),
    ("mismatch.bad.L1.py", 'x = [1, 2)\n'),
    # ───── Shell ─────
    ("basic.ok.sh", '#!/bin/bash\nset -euo pipefail\nif [ -n "${1:-}" ]; then\n  echo "arg: $1"\nelif [[ "$2" == a* && -f x ]]; then\n  echo two\nelse\n  echo none\nfi\nfor i in 1 2 3; do echo "$i"; done\nwhile read -r line; do\n  echo "$line"\ndone < file.txt\nuntil false; do break; done\n'),
    ("case.ok.sh", 'case "$1" in\n  start|run)\n    echo start\n    ;;\n  stop) echo stop ;;\n  (restart) echo r ;&\n  *) echo "usage: $0 {start|stop}" ;;\nesac\n'),
    ("functions.ok.sh", 'f() {\n  local x=$(( 1 + 2 ))\n  echo "$x" "$(date +%F)" `uname`\n}\nfunction g {\n  arr=(a b "c d")\n  echo "${arr[@]}" "${#arr[@]}" "${x:-default}" "${y//a/b}"\n}\n( cd /tmp && ls )\n{ echo a; echo b; } > out\ndiff <(ls a) <(ls b)\n'),
    ("heredoc.ok.sh", 'cat <<EOF\nhello $USER\nit\'s "quoted"\nEOF\ncat <<-\'END\'\n\tno $expansion here\n\tEND\ncat << "X"\n(unbalanced\nX\necho done\n'),
    ("quotes.ok.sh", "echo 'single \"double\" inside'\necho \"double 'single' inside\"\necho $'tab\\there'\necho \"nested $(echo \"inner\")\"\n# don't count this apostrophe\necho a\\'b\n"),
    ("misc.ok.sh", 'time -p sleep 1\ncoproc worker { sleep 1; }\nshopt -s extglob\nls !(*.txt)\nx=$[1 + 2]\n[[ $a =~ ^[0-9]+$ ]] && echo num\nfor ((i = 0; i < 3; i++)); do echo $i; done\nselect opt in a b; do break; done\n'),
    ("missing_fi.bad.L2.sh", '#!/bin/bash\nif [ -n "$a" ]; then\n  echo hi\n'),
    ("missing_done.bad.L1.sh", 'for i in 1 2; do\n  echo "$i"\n'),
    ("missing_esac.bad.L1.sh", 'case "$1" in\n  a) echo a ;;\n'),
    ("unclosed_double.bad.L2.sh", 'echo ok\necho "abc\necho done\n'),
    ("unclosed_single.bad.L2.sh", "echo ok\necho 'abc\necho done\n"),
    ("unclosed_subst.bad.L1.sh", 'x=$(echo a\necho b\n'),
    ("heredoc_end.bad.L1.sh", 'cat <<EOF\nhello\n  EOF\n'),
    ("stray_fi.bad.L2.sh", 'echo a\nfi\n'),
    ("missing_then.bad.L3.sh",'if [ -f x ]\n  echo a\nfi\n'),
    ("missing_do.bad.L3.sh",'while true\n  echo a\ndone\n'),
    ("case_missing_semis.bad.L3.sh", 'case "$1" in\n  a) echo a\n  b) echo b ;;\nesac\n'),
    ("wrong_closer.bad.L1.sh", 'if true; then\n  echo a\ndone\n'),
    # ───── JSON ─────
    ("config.ok.json", '{\n  "name": "workpanel",\n  "version": 2,\n  "pi": -3.14e-2,\n  "list": [1, 2, {"a": null}],\n  "esc": "\\u4f60\\n\\t\\"",\n  "ok": true\n}\n'),
    ("empty.ok.json", '  \n'),
    ("missing_comma.bad.L3.json", '{\n  "a": 1,\n  "b": 2\n  "c": 3\n}\n'),
    ("trailing_comma.bad.L3.json", '{\n  "a": 1,\n  "b": 2,\n}\n'),
    ("comment.bad.L2.json", '{\n  // note\n  "a": 1\n}\n'),
    ("single_quotes.bad.L2.json", "{\n  'a': 1\n}\n"),
    ("unclosed.bad.L1.json", '{\n  "a": [1, 2]\n'),
    ("leading_zero.bad.L1.json", '{"a": 07}\n'),
    ("nan.bad.L1.json", '{"a": NaN}\n'),
    ("capital_true.bad.L2.json", '[\n  True\n]\n'),
    ("unquoted_key.bad.L2.json", '{\n  name: "x"\n}\n'),
    ("extra_brace.bad.L1.json", '{"a": {"b": 1}}, "c": 2}\n'),
    ("bad_escape.bad.L1.json", '{"path": "C:\\program"}\n'),
    ("newline_in_string.bad.L1.json", '{"a": "x\ny"}\n'),
    ("tsconfig.ok.json", '{\n  // comment\n  "compilerOptions": {\n    "strict": true, /* block */\n  },\n}\n', "jsonc"),
    ("lines.ok.jsonl", '{"a": 1}\n{"b": [2, 3]}\n\n'),
    ("lines.bad.L2.jsonl", '{"a": 1}\n{"b": [2, 3}\n'),
    # ───── YAML ─────
    ("compose.ok.yml", '# docker-compose\nversion: "3.8"\nservices:\n  web:\n    image: nginx:1.27\n    ports:\n      - "80:80"\n      - 443:443\n    environment:\n      - KEY=value\n      - URL=http://example.com:8080/path?a=1\n    command: ["npm", "run", "start"]\n    healthcheck:\n      test: [ "CMD", "curl", "-f",\n              "http://localhost" ]\n      interval: 30s\n    volumes:\n    - ./data:/data:ro\n  db:\n    image: postgres\n'),
    ("k8s.ok.yaml", 'apiVersion: v1\nkind: ConfigMap\nmetadata:\n  name: app\n  labels: {app: web, tier: "front"}\ndata:\n  script.sh: |\n    #!/bin/bash\n    echo "hi: there"\n\n    exit 0\n  folded: >-\n    one\n    two\n---\napiVersion: v1\nkind: Service\nspec:\n  ports:\n  - port: 80\n    targetPort: 8080\n...\n'),
    ("anchors.ok.yaml", 'defaults: &defaults\n  adapter: postgres\n  host: localhost\ndev:\n  <<: *defaults\n  database: dev\ntest:\n  <<: [*defaults]\n  database: test\nlist: &l [1, 2]\nagain: *l\n'),
    ("scalars.ok.yaml", 'plain: this is:not a key because no space after colon:x\nurl: http://a:b@c\nwin: \'C:\\path\\to\'\nesc: "tab\\there \\u4f60 \\x41"\nmulti: "line one\n  line two"\nplain_multi: first\n  second\n  third\nempty:\nnull_val: ~\ntagged: !!str 123\naws: !Ref MyBucket\nquote_in: it\'s fine\nhash: a#b\n? complex key\n: complex value\n'),
    ("actions.ok.yml", 'on: [push]\njobs:\n  build:\n    runs-on: ubuntu-latest\n    if: ${{ github.event_name == \'push\' }}\n    steps:\n      - uses: actions/checkout@v4\n      - name: Run\n        run: |\n          echo "${{ secrets.TOKEN }}"\n          make test\n'),
    ("comments.ok.yaml", '# top\nkey: value # trailing\n  # indented comment\nlist:\n  # inside\n  - a\n  -\tb\n'),
    ("tab_comment.bad.L2.yaml", 'a: 1\n\t# a tab in the indentation is an error even before a comment (libyaml, YamlDotNet)\nb: 2\n'),
    ("template.ok.yaml", 'name: {{ .Values.name }}\nreplicas: {{ .Values.count }}\n'),
    ("bad_indent.bad.L4.yaml", 'a: 1\nb:\n  c: 2\n d: 3\n'),
    ("tab_indent.bad.L2.yaml", 'key:\n\tchild: 1\n'),
    ("unclosed_quote.bad.L1.yaml", 'a: "abc\nb: 1\n'),
    ("unclosed_quote_eof.bad.L2.yaml", 'a: 1\nb: \'abc\n'),
    ("value_colon.bad.L1.yaml", 'key: value: x\n'),
    ("missing_colon.bad.L2.yaml", 'a: 1\nb\nc: 2\n'),
    ("indented_more.bad.L2.yaml",'key: value\n  other: 1\n'),
    ("unclosed_flow.bad.L4.yaml", 'a:\n  - x\n  - y\nb: [1, 2\nc: 3\n'),
    ("flow_missing_comma.bad.L1.yaml", 'a: ["x" "y"]\n'),
    ("undefined_alias.bad.L3.yaml", 'a: &x 1\nb: *x\nc: *y\n'),
    ("duplicate_key.bad.L2.yaml", 'a: 1\na: 2\n'),
    ("at_sign.bad.L1.yaml", 'user: @admin\n'),
    ("block_header.bad.L1.yaml", 'a: |x\n  text\n'),
    ("unknown_escape.bad.L1.yaml", 'path: "C:\\program files"\n'),
    ("list_indent.bad.L3.yaml", 'a:\n  - x\n  y: 1\n'),
    ("unquoted_template.bad.L1.yaml", 'path: {{ x }}/app\n', "yaml"),
    # ───── XML ─────
    ("doc.ok.xml", '<?xml version="1.0" encoding="GBK"?>\n<!DOCTYPE note [\n  <!ENTITY nbsp "&#160;">\n]>\n<note xmlns:x="urn:x" x:id="1">\n  <!-- 注释 -->\n  <to>Tove&nbsp;&amp;&lt;&#x41;</to>\n  <x:body><![CDATA[ a < b && c ]]></x:body>\n  <?pi data?>\n  <empty/>\n</note>\n'),
    ("svg.ok.svg", '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" width="10">\n  <use xlink:href="#a"/>\n</svg>\n'),
    ("external.ok.xml", '<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN" "http://www.w3.org/TR/xhtml1/DTD/xhtml1-strict.dtd">\n<html><body>&nbsp;</body></html>\n'),
    ("mismatch.bad.L2.xml", '<a>\n  <b>text</c>\n</a>\n'),
    ("unclosed.bad.L2.xml", '<a>\n<b>\n'),
    ("lt_in_text.bad.L1.xml", '<a>1 < 2</a>'),
    ("amp.bad.L1.xml", '<a href="?a=1&b=2"/>'),
    ("dup_attr.bad.L2.xml", '<a>\n  <b x="1" x="2"/>\n</a>'),
    ("unquoted_attr.bad.L1.xml", '<a b=1/>'),
    ("unbound_prefix.bad.L1.xml", '<x:a/>'),
    ("two_roots.bad.L2.xml", '<a/>\n<b/>\n'),
    ("text_after_root.bad.L2.xml", '<a/>\ntext\n'),
    ("comment_dashes.bad.L1.xml", '<a><!-- a -- b --></a>'),
    ("undefined_entity.bad.L1.xml", '<a>&nbsp;</a>'),
    ("unclosed_comment.bad.L2.xml", '<a>\n<!-- never closed\n</a>\n'),
    # ───── JavaScript / TypeScript ─────
    ("app.ok.js", "#!/usr/bin/env node\nconst express = require('express');\nconst re = /\\d+\\/[a-z]+/gi;\nconst t = `a ${b + `nested ${c}`} d`;\nlet x = a / b / c;\nx = y++ / 2;\nif (/^x/.test(s)) { x = 1 }\n// don't break on quotes in comments\n/* also \" here */\nclass A extends B { #p = 1; get v() { return this.#p } }\nconst f = async (a = {}) => ({ ...a, k: [1, 2] });\n"),
    ("module.ok.mjs", "import fs from 'fs';\nexport default function () { return fs }\nconst s = 'it\\'s';\nconst d = \"say \\\"hi\\\"\";\n"),
    ("missing_brace.bad.L1.js", 'function f() {\n  return 1;\n'),
    ("unclosed_string.bad.L2.js", 'let a = 1;\nlet s = "abc;\nlet b = 2;\n'),
    ("unclosed_template.bad.L1.js", 'let s = `abc\n'),
    ("unclosed_comment.bad.L2.js", 'let a = 1;\n/* never\n'),
    ("bracket_mismatch.bad.L2.js", 'function f() {\n  return [1, 2);\n}\n'),
    ("types.ok.ts", 'interface A<T> { x: T[]; }\nconst a = [1, 2] as const;\n@Component({ selector: "x" })\nclass C implements A<string> {\n  x: string[] = [];\n  private f(y?: number): void { const z = y! / 2; }\n}\ntype U = `prefix-${string}`;\n'),
    ("unclosed.bad.L1.ts", 'class C {\n  f() {}\n'),
    # ───── 其他（按括号、引号推断） ─────
    ("main.ok.c", '#include <stdio.h>\n#define MAX(a, b) ((a) > (b) ? \\\n    (a) : (b))\n#if 0\n{ unbalanced\n#endif\nint main(void) {\n  char c = \'"\';\n  const char *s = "a { b";\n  int n = 1\'000\'000;\n  printf(R"(raw " ( )");\n  return 0;\n}\n'),
    ("unclosed.bad.L1.c", 'int main() {\n  printf("hi");\n'),
    ("ifdef.bad.L1.c", '#ifdef X\nint a;\n'),
    ("app.ok.cs", 'namespace A\n{\n    class B\n    {\n        string s = $"x {y:N2} {{z}}";\n        string v = @"C:\\path ""q""";\n        string r = """\n            raw " { text\n            """;\n        char c = \'{\';\n    }\n}\n'),
    ("region.bad.L1.cs", '#region X\nclass A { }\n'),
    ("Main.ok.java", 'public class Main {\n  String t = """\n    text block "{"\n    """;\n  char c = \'}\';\n}\n'),
    ("main.ok.go", 'package main\n\nimport "fmt"\n\nfunc main() {\n\tr := `raw { string`\n\tfmt.Println(r, \'}\')\n}\n'),
    ("unclosed_raw.bad.L2.go", 'package main\nvar s = `abc\n'),
    ("lib.ok.rs", 'fn main<\'a>(x: &\'a str) {\n    let r = r#"raw " } "#;\n    /* nested /* comment */ still */\n    let c = \'}\';\n    println!("{}", x);\n}\n'),
    ("style.ok.css", '.md\\:w-1\\/2 { width: 50%; }\na { background: url(//cdn.example.com/x.png); content: "}"; }\n@media (max-width: 600px) { a { color: red; } }\n'),
    ("unclosed.bad.L1.css", 'a { color: red;\n'),
    ("slash_comment.bad.L1.css", '// "not a comment\na { color: red; }\n'),
    ("style.ok.scss", '// scss comment with "quote\n$x: 1px;\n.a { .b { margin: $x; } }\n'),
    ("query.ok.sql", "-- comment with 'quote\nSELECT 'it''s', \"name\" FROM t WHERE a = 1;\nCREATE FUNCTION f() RETURNS int AS $$\nBEGIN\n  RETURN 1;\nEND;\n$$ LANGUAGE plpgsql;\n"),
    ("unclosed.bad.L1.sql", "SELECT 'abc FROM t;\n"),
    ("page.ok.php", '<html>\n<?php if ($a): ?>\n  <p><?= $b ?></p>\n<?php endif; ?>\n<?php\n$s = "x {$a[\'k\']} y";\n$h = <<<EOT\n  text { here\n  EOT;\n# comment\necho $s;\n'),
    ("unclosed.bad.L2.php", '<?php\nif ($a) {\n  echo "x";\n'),
    ("alt_syntax.bad.L2.php", '<?php\nif ($a):\n  echo 1;\n'),
    ("site.ok.conf", 'server {\n    listen 80;\n    server_name example.com; # 注释\n    location ~ "^/img/\\d{3}\\.png$" {\n        root /var/www;\n    }\n    set $x "${host}a";\n    content_by_lua_block {\n        local t = { a = 1 }\n        ngx.say("}")\n    }\n}\n', "nginx"),
    ("missing_brace.bad.L1.conf", 'server {\n    listen 80;\n', "nginx"),
    ("missing_semicolon.bad.L3.conf", 'server {\n    root /var/www;\n    listen 80\n}\n', "nginx"),
    ("script.ok.lua", 'local function f(x)\n  if x then\n    return [[long { string]]\n  elseif y then\n    for i = 1, 3 do print(i) end\n  end\n  repeat x = x - 1 until x < 0\n  local t = { ["k"] = 1 }\n  return t.end_\nend\n'),
    ("missing_end.bad.L1.lua", 'function f()\n  if x then\n    return 1\n  end\n'),
    ("missing_then.bad.L1.lua", 'if x\n  print(1)\nend\n'),
    # ───── crontab、bats ─────
    ("root.ok", '# m h dom mon dow command\n0 5 * * * /usr/bin/backup.sh > /dev/null 2>&1\n*/10 * * * * root date +\\%F\n@reboot sleep 10 && start.sh\n0 0 * * * echo "100\\%" | mail -s hi me\n', "crontab"),
    ("root.bad.L2", '# x\n0 5 * * * echo "today is $(date +%F)"\n', "crontab"),
    ("tests.ok.bats", '#!/usr/bin/env bats\n@test "addition works" {\n  result="$((2 + 2))"\n  [ "$result" -eq 4 ]\n}\n'),
]


def _clean_name(name):
    return re.sub(r"\.(ok|bad(\.L\d+)?)(\.\d+)?(?=\.)", "", name)


def _lang_of(sample):
    name, text = sample[0], sample[1]
    if len(sample) > 2:
        return lang(sample[2])
    return languages.detect("/samples/" + _clean_name(name), text)


def test_expect():
    passed_here = 0
    for sample in SAMPLES:
        name, text = sample[0], sample[1]
        ok = ".ok." in name or name.endswith(".ok")
        bad = ".bad." in name or re.search(r"\.bad(\.L\d+)?$", name) is not None
        language = _lang_of(sample)
        want_line = re.search(r"\.bad\.L(\d+)(?:\.|$)", name)
        verdict = None
        result = None
        for variant, body in (("LF", text), ("CRLF", text.replace("\n", "\r\n"))):
            result = checks.run(language, body, budget=None)
            found = result["issues"]
            if ok and found:
                verdict = f"expected no error, got {issues.describe(found[0])} ({variant})"
            elif bad and not found:
                verdict = f"expected an error, got none {result['note']} ({variant})"
            elif bad and want_line and found[0]["line"] != int(want_line.group(1)):
                verdict = f"expected the error on line {want_line.group(1)}, got {issues.describe(found[0])} ({variant})"
            if verdict:
                break
        if verdict:
            check(False, f"expect {name} [{language['id']}] {verdict}")
        else:
            passed_here += 1
    check(passed_here == len(SAMPLES), f"expect: {passed_here}/{len(SAMPLES)} samples behave as named (each with \\n and \\r\\n)")


def test_messages():
    """几处说法、位置和 sure 跟 C# 版一致。"""
    def first(lid, text):
        r = checks.run(lang(lid), text, budget=None)
        return r["issues"][0] if r["issues"] else None

    i = first("json", '{\n  "a": 1\n  "b": 2\n}')
    check(i and i["sure"] and i["message"] == "这里少了逗号 ,（或者少了 }）" and i["line"] == 2, f"message: JSON missing comma ({i})")
    i = first("python", "def f(x)\n    return x\n")
    check(i and not i["sure"] and i["message"] == "def 这一行末尾少了冒号 :", f"message: Python missing colon is a 'maybe' ({i})")
    i = first("shell", 'if true; then\n  echo\n')
    check(i and i["message"] == "这个 if 一直到最后都没有对应的 fi" and i["column"] == 1, f"message: shell missing fi ({i})")
    i = first("yaml", "a: 1\na: 2\n")
    check(i and not i["sure"] and "写了两次" in i["message"], f"message: YAML duplicate key is a 'maybe' ({i})")
    i = first("yaml", "key:\n\tchild: 1\n")
    check(i and i["sure"] and "Tab" in i["message"] and i["line"] == 2, f"message: YAML tab indentation ({i})")
    i = first("crontab", '0 5 * * * echo "today is $(date +%F)"\n')
    check(i and "crontab 里没加 \\ 的 %" in i["message"], f"message: crontab explains the % ({i})")
    i = first("xml", "<a>\n<b>\n")
    check(i and i["message"].startswith("这个 <b> 一直到文件结束都没有关上") and i["line"] == 2, f"message: XML unclosed tag points at it ({i})")
    r = checks.run(lang("yaml"), "a: {{ b }}\n{% if x %}\n", budget=None)
    check(not r["issues"] and "模板文件" in r["note"], "note: YAML templates are skipped with a note")
    r = checks.run(lang("json"), "[" * 1200 + "]" * 1200, budget=None)
    check(not r["issues"] and "嵌套太深" in r["note"], f"note: very deep JSON is skipped, not reported ({r['note']})")
    r = checks.run(lang("json"), "\ufeff\ufeff{\"a\": 1,}", budget=None)
    check(r["issues"] and r["issues"][0]["offset"] == 9, "BOM: positions are moved back past leading BOMs")
    r = checks.run(lang("json"), "x" * (checks.MAX_LENGTH + 1), budget=None)
    check(r["note"] == "文件太大，没有检查语法", "size: very large text is not checked")
    event = threading.Event()
    event.set()
    r = checks.run(lang("python"), "x = 1\n" * 50000, event=event)
    check(r == issues.clean(), "cancel: a cancelled check returns a clean result")
    r = checks.run(lang("shell"), "echo $(" * 3000, budget=None)
    check(not r["issues"] or r["note"], f"deep: very deep shell nesting does not crash ({r['note'][:30]})")
    big = 'if x:\n    y = "a"\n' * 60000
    r = checks.run(lang("python"), big, budget=0.05)
    check("太慢" in r["note"] or not r["issues"], f"budget: a check that takes too long gives up with a note ({r['note'][:40]})")
    check(issues.line_column("a\r\nb\rc\nd", 7) == (4, 1) and issues.offset_of("a\r\nb\rc\nd", 3, 1) == 5,
          "positions: \\r\\n and a lone \\r both count as line breaks")


# ═════════════════════════ scan：这个项目自己的文件 ═════════════════════════

# 以前的 C# 版放在 legacy-csharp/ 里（2026-12-07 起只有 Python 版），它的文件照样拿来当各种语言的样本
L = "legacy-csharp/"
SCAN = [L + "*.cs", L + "Code/*.cs", L + "Core/*.cs", L + "Views/*.cs", L + "Agents/*.cs", L + "Connect/*.cs", L + "Servers/*.cs",
        L + "launcher/*.cs", L + "tools/codetest/*.cs", "Highlighting/*.xshd", L + "Views/*.xaml", L + "*.xaml", L + "*.csproj",
        L + "tools/codetest/*.csproj", L + "tools/*.json", L + "tools/codetest/obj/*.json", "tools/*.py", "py/wp/code/*.py",
        "py/wp/ui/code_*.py", "py/tests/test_code.py"]


def scan_files():
    files = []
    for pattern in SCAN:
        for path in sorted(REPO.glob(pattern)):
            if path.is_file() and path.stat().st_size < 2_000_000:
                files.append(path)
    return files


def test_scan():
    counts = {}
    flagged = []
    for path in scan_files():
        try:
            text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
        except (OSError, UnicodeDecodeError):
            continue
        language = languages.detect(str(path).replace("\\", "/"), text)
        if language["checker"] == "None":
            continue
        result = checks.run(language, text, budget=None)
        c = counts.setdefault(language["id"], [0, 0])
        c[0] += 1
        if result["issues"]:
            c[1] += 1
            flagged.append(f"{path.relative_to(REPO)} [{language['id']}] {issues.describe(result['issues'][0])}")
    for line in flagged[:10]:
        print("      " + line)
    summary = ", ".join(f"{k}: {v[0]} files" for k, v in sorted(counts.items()))
    check(not flagged and sum(v[0] for v in counts.values()) > 50, f"scan: no false alarm on the project's own files ({summary})")


# ═════════════════════════ mutate：故意改坏 ═════════════════════════

def mutants(text, language, rnd):
    def code_line(at):
        start = text.rfind("\n", 0, max(0, at)) + 1
        line = text[start:at].lstrip()
        return not (line.startswith("#") or line.startswith("//") or line.startswith("*") or line.startswith("--"))

    def delete(kind, where, count):
        spots = [i for i in range(len(text)) if where(i)]
        for _ in range(count):
            if not spots:
                return
            at = spots.pop(rnd.randrange(len(spots)))
            yield kind, text[:at] + text[at + 1:]

    yield from delete("close-bracket", lambda i: text[i] in ")]}" and code_line(i), 2)
    yield from delete("quote", lambda i: text[i] == '"' and code_line(i), 2)
    if language["checker"] == "Shell":
        words = [m for m in re.finditer(r"(?<=[\s;])(fi|done|esac)(?=$|[\s;)|&])", text, re.MULTILINE) if code_line(m.start())]
        for _ in range(2):
            if not words:
                break
            m = words.pop(rnd.randrange(len(words)))
            yield "shell-ender", text[:m.start()] + text[m.end():]
    if language["checker"] == "Python":
        colons = list(re.finditer(r"^[ \t]*(?:def|class|if|elif|else|for|while|try|except|finally|with)\b[^\n#]*?(:)[ \t]*$", text, re.MULTILINE))
        for _ in range(2):
            if not colons:
                break
            m = colons.pop(rnd.randrange(len(colons)))
            yield "python-colon", text[:m.start(1)] + text[m.end(1):]


def test_mutate():
    rnd = random.Random(12345)
    per_kind = {}
    sources = [(_lang_of(s), s[1]) for s in SAMPLES if ".ok." in s[0] or s[0].endswith(".ok")]
    for path in scan_files():
        if path.suffix in (".py", ".json", ".xml", ".xshd", ".xaml"):
            text = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
            sources.append((languages.detect(str(path).replace("\\", "/"), text), text))
    for language, text in sources:
        if language["checker"] == "None" or checks.run(language, text, budget=None)["issues"]:
            continue
        for kind, mutant in mutants(text, language, rnd):
            found = bool(checks.run(language, mutant, budget=None)["issues"])
            t, c = per_kind.get(kind, (0, 0))
            per_kind[kind] = (t + 1, c + (1 if found else 0))
    tried = sum(t for t, _ in per_kind.values())
    caught = sum(c for _, c in per_kind.values())
    detail = ", ".join(f"{k} {c}/{t}" for k, (t, c) in sorted(per_kind.items()))
    check(tried > 50 and caught >= tried * 0.6, f"mutate: caught {caught}/{tried} broken copies ({detail})")


# ═════════════════════════ fuzz：每种检查跑每个样本 ═════════════════════════

def test_fuzz():
    checkers = {}
    for l in languages.ALL:
        if l["checker"] != "None":
            checkers.setdefault(l["checker"], l)
    texts = [s[1] for s in SAMPLES]
    rnd = random.Random(7)
    alphabet = "{}[]()<>\"'`$#;:,\\/*-=|&!?%@ \t\nabcxyz0123456789你"
    texts += ["".join(rnd.choice(alphabet) for _ in range(rnd.randint(1, 300))) for _ in range(60)]
    problems = []
    slow = []
    for text in texts:
        for body in (text, text.replace("\n", "\r\n")):
            for language in checkers.values():
                t0 = time.time()
                result = checks.run(language, body, budget=None)
                if time.time() - t0 > 2:
                    slow.append(language["id"])
                if result["note"].startswith("这次没能检查语法"):
                    problems.append(f"{language['id']}: {result['note']} in {body[:40]!r}")
                for x in result["issues"]:
                    if x["offset"] < 0 or x["offset"] + x["length"] > len(body) or x["line"] < 1 or x["column"] < 1:
                        problems.append(f"{language['id']}: bad position {x}")
    for p in problems[:8]:
        print("      " + p)
    check(not problems and not slow, f"fuzz: {len(checkers)} checkers × {len(texts) * 2} texts: no crash, no bad position, nothing slow {slow[:3]}")


# ═════════════════════════ 上色规则 ═════════════════════════

TOKEN_SAMPLES = {
    "Python": ('def f(x):\n    # note\n    return "s" + 42\n', [("def", "Keyword"), ("# note", "Comment"), ("s", "String"), ("42", "Number")]),
    "Shell": ('#!/bin/bash\nif [ -n "$HOME" ]; then echo hi; fi # c\n', [("if", "Keyword"), ("$HOME", "Variable"), ("# c", "Comment")]),
    "Json": ('{"key": "value", "n": 1, "b": true}\n', [("key", "Attribute"), ("value", "String"), ("1", "Number")]),
    "Yaml": ('# c\nkey: value\nlist:\n  - 1\n', [("# c", "Comment"), ("key", "Attribute")]),
    "XML": ('<a href="x">t &amp; <!-- c --></a>\n', [("<a", "Tag"), ("href", "Attribute"), ("&amp;", "Constant"), ("<!-- c -->", "Comment")]),
    "C#": ('// c\npublic class A { string s = "x"; }\n', [("// c", "Comment"), ("public", "Keyword"), ('"x"', "String")]),
    "Nginx": ('server {\n  listen 80; # c\n}\n', [("# c", "Comment")]),
    "Sql": ("SELECT * FROM t WHERE a = 'x'; -- c\n", [("SELECT", "Keyword"), ("'x'", "String"), ("-- c", "Comment")]),
    "Patch": ('--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new\n', [("-old", "Bad"), ("+new", "String"), ("--- a/x", "Heading")]),
}


def _category_at(definition, text, needle):
    lines = text.split("\n")
    for number, line in enumerate(lines):
        at = line.find(needle)
        if at < 0:
            continue
        stack = ()
        for previous in lines[:number]:
            _, stack = xshd.highlight_line(definition, previous, stack)
        sections, _ = xshd.highlight_line(definition, line, stack)
        cats = xshd.flatten(sections, len(line))
        return cats[at + len(needle) // 2]
    return None


BENCH_UNITS = ["\\u4f60", "\\x41", "1", "a.", "(", "[", "{", "${", "$(", "\"a\" ", "a: ", "// a", "/*", "# a", "<<EOF ", "\"$a", "&&",
               "a = b ", "\"\"\"", "@\"", "%q(", "[[", " \t", "你好", "f\"{a}\\n"]
BENCH_PREFIXES = ["", "x = ", "key: ", "  - ", "echo ", "\"", "# ", "<a ", "{", "// "]


def test_rules():
    names = sorted(set(xshd.own_names()) | {l["highlight"] for l in languages.ALL if l["highlight"]})
    broken, unmapped = [], []
    for name in names:
        d = xshd.get(name)
        if d is None or d.problems:
            broken.append(f"{name}: {d.problems[:2] if d else 'cannot load'}")
            continue
        for cname in d.color_names:
            if theme.category_of(cname) == "Text" and cname not in ("Text", "UnchangedText", "Emphasis", "StrongEmphasis"):
                unmapped.append(f"{name}/{cname}")
    check(not broken, f"rules: all {len(names)} highlighting rule sets load without problems {broken[:3]}")
    check(not unmapped, f"rules: every color name maps to a color class {unmapped[:5]}")

    # 每种语言的样本都能上色，而且够快
    slow = []
    errors = []
    texts = {s[0]: s[1] for s in SAMPLES}
    for l in languages.ALL:
        if not l["highlight"]:
            continue
        d = xshd.get(l["highlight"])
        sample = next((t for n, t in texts.items() if _lang_of((n, t))["id"] == l["id"]), "x = 1\n# c\n\"s\"\n")
        try:
            t0 = time.time()
            xshd.highlight_text(d, sample * 3)
            if time.time() - t0 > 1:
                slow.append(l["id"])
        except Exception as ex:
            errors.append(f"{l['id']}: {ex}")
    check(not errors and not slow, f"tokens: every language's sample is colored without error and quickly {errors[:2]} {slow[:3]}")

    wrong = []
    for name, (text, expected) in TOKEN_SAMPLES.items():
        d = xshd.get(name)
        for needle, want in expected:
            got = _category_at(d, text, needle)
            if got != want:
                wrong.append(f"{name} {needle!r}: {got} (want {want})")
    check(not wrong, f"tokens: keywords, strings, comments, numbers… get their color classes {wrong[:4]}")

    # hlbench：很长、很难的行不能卡住（规则写得不好会回溯爆炸）
    worst = (0.0, "")
    for name in names:
        d = xshd.get(name)
        for unit in BENCH_UNITS[::2]:
            for prefix in BENCH_PREFIXES[::3]:
                line = prefix + unit * (3000 // len(unit))
                t0 = time.time()
                xshd.highlight_line(d, line)
                dt = time.time() - t0
                if dt > worst[0]:
                    worst = (dt, f"{name} {prefix!r}+{unit!r}")
    check(worst[0] < 3, f"hlbench: long hostile lines (3000 chars) stay fast; worst {worst[0]:.2f}s {worst[1]}")
    sections, _ = xshd.highlight_line(xshd.get("Python"), "x" * (xshd.LONG_LINE + 1))
    check(sections == [], "long line: a line over 20000 characters is not colored")


def test_netregex():
    """没有 regex 模块时用的 netregex：.NET 的写法要和 .NET 一样（不管这台电脑装没装 regex，都直接测它）。"""
    import warnings
    from wp.code import netregex

    def found(pattern, text, pos=0, verbose=False, ignore_case=False):
        m = netregex.compile(pattern, verbose, ignore_case).search(text, pos)
        return None if m is None else (m.start(), m.end())

    bold = r"\*\*(?<=\G(?:[^*]|\*(?!\*))*\*\*).*\*\*"           # MarkDown：从开始的位置往后第一个 **
    name = r"(?<=(?<!\w)def[ \t]+)[\p{L}_]\w*"                    # Python：def 后面的名字（不定长的后顾）
    heredoc = r"\G[~-]?(?'q'[\"'`]?)EOS\k'q'(?!\w)"                 # Ruby：\G 加反向引用
    cases = [
        (r'\G"', 'a"b"', 1, (1, 2)), (r'\G"', 'a"b"', 0, None),
        (r"($|\G)", "abc", 2, (2, 2)),
        (name, "undef  foo; def  bar(x)", 0, (17, 20)),
        (r"$(?<!\\[ \t]*)", "abc \\  ", 0, None), (r"$(?<!\\[ \t]*)", "abc", 0, (3, 3)),
        (bold, "a **b** c", 0, (2, 7)), (bold, "a **b** c", 3, None), (bold, "x **y** **z**", 7, (8, 13)),
        (heredoc, '<<~"EOS"', 2, (2, 8)), (heredoc, '<<~"EOS', 2, None),
        (r"[\p{L}_$\[\#]+", "1 é_$[#x]", 0, (2, 8)),
    ]
    wrong = []
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        for pattern, text, pos, want in cases:
            got = found(pattern, text, pos)
            if got != want:
                wrong.append(f"{pattern!r} on {text!r} from {pos}: {got} (want {want})")
        if found(" a  b # c\n", "xAB", 0, True, True) != (1, 3):
            wrong.append("verbose + ignore case")
    check(not wrong and not caught, f"netregex: \\G, variable lookbehinds, \\p{{L}} in sets behave like .NET {wrong[:3]} {[str(w.message) for w in caught][:2]}")
    line = "x " * 1500 + "def  foo"
    t0 = time.time()
    got = found(name, line)
    check(got == (len(line) - 3, len(line)) and time.time() - t0 < 1, f"netregex: a lookbehind rule on a 3000-char line ({got}, {time.time() - t0:.2f}s)")
    try:
        netregex.compile(r"[a-[b]]")
        refused = False
    except re.error:
        refused = True
    check(refused, "netregex: unsupported .NET syntax (class subtraction) is an error, not a silent mismatch")


# ═════════════════════════ 配色 ═════════════════════════

def test_theme():
    check(theme.resolve("深色")["Background"] == "#1E1E1E" and theme.resolve("不存在")["Background"] == "#FFFFFF",
          "theme: presets resolve; an unknown preset falls back to 浅色")
    r = theme.resolve("浅色", {"Keyword": "#abc", "String": "nope", "Bogus": "#000000"})
    check(r["Keyword"] == "#AABBCC" and r["String"] == "#A31515", "theme: user overrides (#RGB ok) cover the preset, broken ones are ignored")
    s = theme.settings_of({"Theme": "x", "Colors": {"Keyword": "#123456", "Nope": "#000000", "Text": "zz"}, "FontSize": 99})
    check(s["Theme"] == "浅色" and s["Colors"] == {"Keyword": "#123456"} and s["FontSize"] == 13 and s["CheckSyntax"] is True,
          "theme: settings are repaired like C# CodeEditorSettings.Repair")
    check(theme.category_of("DocComment") == "Comment" and theme.category_of("MyStringThing") == "String"
          and theme.category_of("Whatever") == "Text", "theme: color names map to classes like C# CodeTheme.CategoryOf")


# ═════════════════════════ CodeView ═════════════════════════

def make_kernel():
    from wp import kernel
    from wp.core import store
    k = kernel.Kernel(app)
    store.load(k)
    k.runtime["auto_answer"] = lambda title, text, buttons: buttons[0]
    return k


def wait_check(view, seconds=8):
    return pump(seconds, until=lambda: not view.is_checking())


def test_code_view(k):
    from wp.ui import code_view
    from wp.core import model, store

    view = code_view.CodeView(k)
    view.resize(800, 500)
    view.show()
    pump(0.1)
    check(view.editor.objectName() == "CodeEditor" and view.is_read_only(), "view: editor objectName is CodeEditor, read-only by default")
    view.editor_id = "ViewText"
    check(view.findChild(QtWidgets.QPlainTextEdit, "ViewText") is view.editor, "view: editor_id renames the editor (C# EditorId)")

    changes = []
    view.textChanged.connect(lambda: changes.append(1))
    view.set_text('{\n  "name": "x",\n  "port": 80\n  "debug": true\n}\n', "/srv/site.json")
    check(view.language()["id"] == "json" and "lang=json" in view.status(), f"view: language picked from the file name ({view.status()})")
    check(wait_check(view), "view: the check finishes in the background")
    found = view.issues()
    check(len(found) == 1 and found[0]["line"] == 3 and found[0]["sure"], f"view: the missing comma is reported on line 3 ({found})")
    check(view.issue_list.isVisible() and view.issue_list.count() == 1 and view.issue_list.item(0).text().startswith("第 3 行"),
          "view: the issue is listed under the editor")
    check(view.check_text.text().startswith("✖ JSON：有语法错误"), f"view: the bar says there is an error ({view.check_text.text()})")
    waves = [s for s in view.editor.extraSelections() if s.format.underlineStyle() == QtGui.QTextCharFormat.UnderlineStyle.WaveUnderline]
    check(len(waves) == 1 and waves[0].cursor.blockNumber() == 2, "view: a wavy red line is drawn under the error")
    check(bool(changes) and not view.is_modified(), "view: textChanged fires, a fresh text is not 'modified'")

    view.set_read_only(False)
    cursor = view.editor.textCursor()
    block = view.editor.document().findBlockByNumber(2)
    cursor.setPosition(block.position() + block.length() - 1)
    view.editor.setTextCursor(cursor)
    view.editor.insertPlainText(",")
    check(view.is_modified() and view.is_checking(), "view: typing marks it modified and schedules a check")
    check(wait_check(view) and not view.issues() and not view.issue_list.isVisible(), "view: fixing the error clears it after the pause")
    check(view.check_text.text() == "✔ JSON：没有发现语法错误", f"view: the bar says no error ({view.check_text.text()})")

    # 跳到错误
    view.set_text("def f(x)\n    return x\n", "a.py")
    wait_check(view)
    check(view.check_text.text().startswith("⚠ Python：可能有语法错误"), f"view: inferred checks only say 'maybe' ({view.check_text.text()})")
    view._issue_clicked(view.issue_list.item(0))
    check(view.editor.textCursor().blockNumber() == 0 and view.editor.textCursor().hasSelection(), "view: clicking an issue jumps there")

    # CRLF 来回
    view.set_text("a: 1\r\nb: 2\r\n", "x.yaml")
    check(view.text() == "a: 1\r\nb: 2\r\n" and view.language()["id"] == "yaml", "view: \\r\\n text comes back with \\r\\n")
    wait_check(view)
    view.set_text("x\n" * 5, "notes.txt")
    check(view.check_text.text() == "纯文字：不检查语法" and not view.issues(), "view: plain text is not checked")

    # 只显示了开头的大文件：不查
    view.set_partial(True)
    view.set_text("{ not json", "big.json")
    check(not view.is_checking() and "只显示了开头" in view.check_text.text(), "view: a partial file is not checked")
    view.set_partial(False)
    wait_check(view)
    check(len(view.issues()) == 1, "view: turning partial off checks it")

    # 换语言
    view.set_language("python")
    check("lang=python" in view.status() and view.highlight_definition() is xshd.get("Python"), "view: changing the language re-colors")
    wait_check(view)
    r = view.check_now("x = (1,\n")
    check(r["issues"] and r["issues"][0]["line"] == 1, "view: check_now checks the given text right away")

    # 设置：字号、换行、行号、当前行、配色、语法检查
    ce = model.cfg(k)["CodeEditor"]
    ce.update({"FontSize": 20, "WordWrap": True, "LineNumbers": False, "HighlightLine": False, "Theme": "深色", "Colors": {"Keyword": "#FF0000"}})
    k.bus.emit("code-settings-changed")
    pump(0.1)
    st = view.status()
    check("theme=深色" in st and "bg=#1E1E1E" in st and "keyword=#FF0000" in st and "size=20" in st and "wrap=True" in st,
          f"settings: theme, user colors, size and wrap are applied on code-settings-changed ({st})")
    check(view.editor.font().pixelSize() == 20 and view.editor.lineWrapMode() == QtWidgets.QPlainTextEdit.LineWrapMode.WidgetWidth,
          "settings: font size and word wrap on the editor")
    check(not view.editor.gutter.isVisible() and view.editor.viewportMargins().left() == 0, "settings: line numbers can be hidden")
    check(not any(s.format.property(QtGui.QTextFormat.Property.FullWidthSelection) and not s.format.underlineStyle()
                  and s.cursor.block() == view.editor.textCursor().block() and s.format.background().color().name().upper() == "#2A2D2E"
                  for s in view.editor.extraSelections()), "settings: the current-line background can be turned off")
    check("#1E1E1E".lower() in view.editor.styleSheet().lower(), "settings: the editor background follows the theme")

    view.set_text("def f():\n    return 1  # c\n", "a.py")
    view.finish_highlighting()
    layout = view.editor.document().findBlockByNumber(0).layout()
    fmts = {(r.start, r.length): r.format.foreground().color().name().upper() for r in layout.formats()}
    check(fmts.get((0, 3)) == "#FF0000", f"highlight: 'def' gets the user's keyword color ({fmts})")
    comment = view.editor.document().findBlockByNumber(1).layout().formats()
    check(any(r.format.foreground().color().name().upper() == "#6A9955" for r in comment), "highlight: comments get the dark theme's comment color")

    ce.update({"CheckSyntax": False})
    k.bus.emit("code-settings-changed")
    pump(0.1)
    view.set_text("def f(x)\n", "a.py")
    check(not view.issues() and "没有检查语法" in view.check_text.text(), "settings: syntax check can be turned off")
    ce.update({"CheckSyntax": True, "FontSize": 13, "WordWrap": False, "LineNumbers": True, "HighlightLine": True, "Theme": "浅色", "Colors": {}})
    k.bus.emit("code-settings-changed")
    wait_check(view)
    check(view.issues() and view.editor.gutter.isVisible(), "settings: turning the check back on re-checks the text")

    # Ctrl + 滚轮：存进设置，所有框跟着变
    other = code_view.CodeView(k)
    view.change_font_size(+1)
    pump(0.1)
    saved = json.loads((work / "data" / "config.json").read_text(encoding="utf-8"))
    check(model.cfg(k)["CodeEditor"]["FontSize"] == 14 and saved["CodeEditor"]["FontSize"] == 14 and "size=14" in other.status(),
          "ctrl+wheel: the font size is saved and every code view follows")
    view.change_font_size(-1)
    pump(0.1)

    # emoji、长行、大文件
    view.set_text('x = "😀😀" + "b"  # 😀\nprint(1)\n', "a.py")
    view.finish_highlighting()
    fm = {r.start: r.format.foreground().color().name().upper() for r in view.editor.document().firstBlock().layout().formats()}
    check(any(start >= 14 for start in fm), "highlight: positions after emoji are converted to UTF-16 (no crash, later tokens colored)")
    view.set_text("var a = 1;" * 3000, "min.js")
    wait_check(view)
    check(view.highlight_definition() is None and "没有上色" in view.check_text.text(), "long line: a minified file is shown without colors")
    big = "".join(f"def f{i}(x):\n    return x + {i}  # c\n" for i in range(15000))
    t0 = time.time()
    view.set_text(big, "big.py")
    dt = time.time() - t0
    check(dt < 3, f"big file: setting 30000 lines returns quickly ({dt:.2f}s)")
    pump(20, until=view.highlighting_done)
    check(view.highlighting_done(), "big file: coloring finishes in the background")
    last = view.editor.document().lastBlock().previous()
    check(len(last.layout().formats()) > 0, "big file: the last lines get colored too")
    wait_check(view, 15)
    check(not view.issues(), f"big file: no false alarm on a big valid file ({view.check_text.text()})")

    # 查找
    view.set_text("alpha\nbeta\nALPHA\n", "x.txt")
    view.show_find()
    view.find_box.setText("alpha")
    check(view.find_next() and view.find_next() and view.editor.textCursor().blockNumber() == 2, "find: finds the next match (case-insensitive)")
    view.find_case.setChecked(True)
    view.find_next()
    check(view.editor.textCursor().blockNumber() == 0, "find: case-sensitive wraps around to the first match")
    view.find_box.setText("nothing")
    check(not view.find_next() and view.find_note.text() == "没有找到", "find: says 没有找到")
    view.hide_find()

    view.close()
    other.deleteLater()
    view.deleteLater()
    pump(0.1)


def test_colors_dialog(k):
    from wp.ui import code_colors, code_view
    from wp.core import model

    watcher = code_view.CodeView(k)
    dlg = code_colors.CodeColorsDialog(k)
    dlg.show()
    pump(0.1)
    check(dlg.preview.editor.objectName() == "CodePreview" and dlg.preview.language()["id"] == "python", "dialog: preview shows the first sample")
    wait_check(dlg.preview)
    check(dlg.preview.issues(), "dialog: the Python sample shows its deliberate error")
    dlg.preset_box.setCurrentText("护眼")
    check(dlg.working["Theme"] == "护眼" and "theme=护眼" in dlg.preview.status() and "theme=浅色" in watcher.status(),
          "dialog: picking a preset changes the preview only")
    box = dlg.findChild(QtWidgets.QLineEdit, "CodeColor_Keyword")
    box.setText("#123456")
    box.textEdited.emit("#123456")
    check(dlg.working["Colors"] == {"Keyword": "#123456"} and "keyword=#123456" in dlg.preview.status()
          and dlg.mine_note.text().startswith("在「护眼」的基础上，自己改了 1 种颜色"), "dialog: typing a color overrides that class")
    box.setText("#zz")
    box.textEdited.emit("#zz")
    check(dlg.working["Colors"] == {"Keyword": "#123456"} and "border" in box.styleSheet(), "dialog: a broken color is marked and ignored")
    box.editingFinished.emit()
    check(box.text() == "#123456", "dialog: leaving a broken color restores the one in use")
    box.setText(theme.preset("护眼")["String"])
    sbox = dlg.findChild(QtWidgets.QLineEdit, "CodeColor_String")
    sbox.setText(theme.preset("护眼")["String"].lower())
    sbox.textEdited.emit(sbox.text())
    check("String" not in dlg.working["Colors"], "dialog: a color equal to the preset is not stored")
    dlg.size_slider.setValue(18)
    dlg.findChild(QtWidgets.QCheckBox, "CodeWordWrap").setChecked(True)
    dlg.findChild(QtWidgets.QCheckBox, "CodeCheckSyntax").setChecked(False)
    check(not dlg.ask_box.isEnabled() and "size=18" in dlg.preview.status() and "wrap=True" in dlg.preview.status(),
          "dialog: size, wrap and the check switches apply to the preview")
    dlg.findChild(QtWidgets.QCheckBox, "CodeCheckSyntax").setChecked(True)
    dlg.preview.change_font_size(+1)
    check(dlg.size_slider.value() == 19, "dialog: ctrl+wheel in the preview moves the size slider")
    dlg.sample_box.setCurrentIndex(9)
    check(dlg.preview.language()["id"] == "diff", "dialog: the sample picker changes the preview language")
    dlg.reset_btn.click()
    check(dlg.working["Colors"] == {} and not dlg.reset_btn.isEnabled(), "dialog: reset drops the user's colors")
    box.setText("#ABCDEF")
    box.textEdited.emit("#ABCDEF")
    events = []
    k.bus.on("code-settings-changed", lambda: events.append(1), owner=watcher)
    dlg.ok_btn.click()
    pump(0.1)
    ce = model.cfg(k)["CodeEditor"]
    saved = json.loads((work / "data" / "config.json").read_text(encoding="utf-8"))["CodeEditor"]
    check(ce["Theme"] == "护眼" and ce["Colors"] == {"Keyword": "#ABCDEF"} and ce["FontSize"] == 19 and ce["WordWrap"] is True
          and saved["Colors"] == {"Keyword": "#ABCDEF"} and saved["Theme"] == "护眼", "dialog: OK saves into CodeEditor and config.json")
    check(events and "theme=护眼" in watcher.status() and "keyword=#ABCDEF" in watcher.status(),
          "dialog: OK emits code-settings-changed and open code views follow")
    dlg2 = code_colors.CodeColorsDialog(k)
    dlg2.preset_box.setCurrentText("深色")
    dlg2.cancel_btn.click()
    check(model.cfg(k)["CodeEditor"]["Theme"] == "护眼", "dialog: cancel changes nothing")
    model.cfg(k)["CodeEditor"].update({"Theme": "浅色", "Colors": {}, "FontSize": 13, "WordWrap": False})
    k.bus.emit("code-settings-changed")
    for w in (dlg, dlg2, watcher):
        w.deleteLater()
    pump(0.1)


def test_reload(k):
    """改了代码重新载入（内核会把 wp.* 整体 reload）：模块里没有会丢的状态，旧的框照样能用，新的框能建。"""
    from wp.ui import code_view
    old = code_view.CodeView(k)
    old.set_text("a: [1\n", "x.yaml")
    wait_check(old)
    names = [n for n in sorted(sys.modules) if n.startswith("wp.code") or n in ("wp.ui.code_view", "wp.ui.code_colors")]
    for name in names:
        importlib.reload(sys.modules[name])
    from wp.ui import code_view as cv2
    new = cv2.CodeView(k)
    new.set_text('{"a": 1,}', "x.json")
    check(wait_check(new) and new.issues(), "reload: after reloading the modules a new code view works")
    old.set_text("a: [1\n", "y.yaml")
    check(wait_check(old) and old.issues(), "reload: a code view made before the reload keeps working")
    k.bus.emit("code-settings-changed")
    pump(0.1)
    check("lang=yaml" in old.status(), "reload: settings events still reach the old view")
    for w in (old, new):
        w.deleteLater()
    pump(0.1)


def main():
    t0 = time.time()
    try:
        test_detect()
        test_expect()
        test_messages()
        test_scan()
        test_mutate()
        test_fuzz()
        test_theme()
        test_rules()
        test_netregex()
        k = make_kernel()
        test_code_view(k)
        test_colors_dialog(k)
        test_reload(k)
    finally:
        print(f"passed: {passed}  failed: {failed}  ({time.time() - t0:.1f}s)")
        shutil.rmtree(work, ignore_errors=True)
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
