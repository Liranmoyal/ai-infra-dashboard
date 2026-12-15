#!/usr/bin/env bash
# Check that every relative link and #anchor in README.md and docs/*.md resolves (GitHub heading-anchor rules).
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -I - README.md docs/*.md <<'EOF'
import os, re, sys

def slug(text):
    text = re.sub(r'\[([^\]]*)\]\([^)]*\)', r'\1', text)        # [text](url) -> text
    text = re.sub(r'<[^>]+>', '', text).strip().lower()
    return re.sub(r'[^\w\- ]', '', text).replace(' ', '-')

assert slug('install.sh') == 'installsh'
assert slug('DCGM profiling (recommended)') == 'dcgm-profiling-recommended'
assert slug('Alertmanager inhibit rules (recommended)') == 'alertmanager-inhibit-rules-recommended'

def body(path):
    """Lines outside fenced code blocks."""
    out, fence = [], None
    for line in open(path, encoding='utf-8'):
        m = re.match(r'\s*(```|~~~)', line)
        if m:
            fence = None if fence == m.group(1) else (fence or m.group(1))
            continue
        if not fence:
            out.append(line)
    return out

cache = {}
def anchors(path):
    if path not in cache:
        seen, found = {}, set()
        for line in body(path):
            found.update(re.findall(r'<a\s+(?:id|name)="([^"]+)"', line))
            m = re.match(r'#{1,6}\s+(.*?)\s*#*\s*$', line)
            if m:
                s = slug(m.group(1))
                n = seen.get(s, 0)
                seen[s] = n + 1
                found.add(s if n == 0 else f'{s}-{n}')
        cache[path] = found
    return cache[path]

bad = 0
for src in sys.argv[1:]:
    for line in body(src):
        line = re.sub(r'`[^`]*`', '', line)
        targets = re.findall(r'\]\(([^)\s]+)\)', line) + re.findall(r'(?:src|href)="([^"]+)"', line)
        for t in targets:
            if re.match(r'[a-z]+:', t):
                continue
            path, _, frag = t.partition('#')
            dest = os.path.normpath(os.path.join(os.path.dirname(src), path)) if path else src
            if not os.path.exists(dest):
                print(f'{src}: broken link {t}'); bad += 1
            elif frag and dest.endswith('.md') and frag not in anchors(dest):
                print(f'{src}: missing anchor {t}'); bad += 1
if bad:
    sys.exit(1)
print(f'doc links ok: {len(sys.argv) - 1} files')
EOF
