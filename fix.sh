
#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

python - <<'PY'
from pathlib import Path
from datetime import datetime

base = Path("templates/base.html")
css = Path("static/app.css")
js = Path("static/bidi.js")

if not base.exists() or not css.exists():
    raise SystemExit("ERROR: Run this script from the Manual34 project.")

stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

def backup(path):
    target = path.with_name(path.name + ".bak-" + stamp)
    target.write_bytes(path.read_bytes())
    print("Backup:", target)

# Automatic bidirectional text styling.
style = """
/* Automatic Persian/English text direction */
[dir="auto"] {
    unicode-bidi: plaintext;
}
input[dir="auto"],
textarea[dir="auto"] {
    text-align: start;
}
input[type="password"],
input[type="email"],
input[type="url"],
input[type="tel"] {
    direction: ltr;
    text-align: left;
}
"""

old_css = css.read_text(encoding="utf-8")
if "Automatic Persian/English text direction" not in old_css:
    backup(css)
    css.write_text(old_css.rstrip() + "\n\n" + style, encoding="utf-8")

# Detect the direction from the first strong character.
script = r"""
(() => {
    'use strict';

    const selector = [
        'p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
        'label', 'td', 'th', 'li', 'a', 'button',
        'summary', 'small', 'strong', 'b', 'em',
        'dd', 'dt', 'legend', 'option',
        '.alert', '.cap', '.ttl', '.nm', '.ds',
        '.kv dd', '.kv dt', '.foot',
        'input:not([type=password]):not([type=email]):not([type=url]):not([type=tel])',
        'textarea'
    ].join(',');

    function apply(root) {
        if (!root || root.nodeType !== 1) return;

        if (root.matches(selector)) {
            if (!root.closest('.ltr, .log, pre, code')) {
                root.setAttribute('dir', 'auto');
            }
        }

        root.querySelectorAll(selector).forEach(el => {
            if (!el.closest('.ltr, .log, pre, code')) {
                el.setAttribute('dir', 'auto');
            }
        });
    }

    function start() {
        apply(document.documentElement);

        const observer = new MutationObserver(records => {
            for (const record of records) {
                for (const node of record.addedNodes) {
                    apply(node);
                }
            }
        });

        observer.observe(document.body, {
            childList: true,
            subtree: true
        });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', start, {once:true});
    } else {
        start();
    }
})();
"""

if not js.exists() or js.read_text(encoding="utf-8") != script:
    if js.exists():
        backup(js)
    js.write_text(script, encoding="utf-8")
    print("Created:", js)

# Load the direction detector once in the shared template.
html = base.read_text(encoding="utf-8")
tag = '<script src="/static/bidi.js" defer></script>'

if tag not in html:
    backup(base)
    if "</head>" not in html:
        raise SystemExit("ERROR: Could not find </head> in base.html")
    html = html.replace("</head>", tag + "</head>", 1)
    base.write_text(html, encoding="utf-8")

print("SUCCESS: Persian RTL / English LTR patch installed.")
PY

echo
echo "Restart Flask to apply the changes."
