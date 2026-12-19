import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit


class Document(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()
        self.hrefs = []
        self.h1_count = 0
        self.adjacent = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get('id'):
            self.ids.add(attrs['id'])
        if tag == 'a' and attrs.get('href'):
            self.hrefs.append(attrs['href'])
            if attrs.get('rel') in ('prev', 'next'):
                self.adjacent.append((attrs['rel'], attrs['href'].rstrip('/')))
        if tag == 'h1':
            self.h1_count += 1


out = Path(__file__).resolve().parents[1] / 'out'
base = sys.argv[1].rstrip('/') if len(sys.argv) > 1 else ''
files = list((out / 'docs').rglob('index.html'))
documents = {}
for file in files:
    parser = Document()
    parser.feed(file.read_text())
    documents[file] = parser

errors = []
for file, document in documents.items():
    if document.h1_count != 1:
        errors.append(f'{file}: expected one h1, got {document.h1_count}')
    for href in document.hrefs:
        url = urlsplit(href)
        if url.scheme or url.netloc:
            continue
        pathname = unquote(url.path)
        if base and pathname.startswith(base + '/'):
            pathname = pathname[len(base):]
        if not pathname:
            target = file
        elif pathname.startswith('/docs'):
            target = out / pathname.lstrip('/') / 'index.html'
        else:
            continue
        if target not in documents:
            errors.append(f'{file}: missing page {href}')
        elif url.fragment and unquote(url.fragment) not in documents[target].ids:
            errors.append(f'{file}: missing anchor {href}')

routes = {f'{base}/{file.parent.relative_to(out)}': doc for file, doc in documents.items()}
visited = set()
previous = None
route = f'{base}/docs'
while route:
    if route in visited or route not in routes:
        errors.append(f'Invalid or repeated documentation page: {route}')
        break
    visited.add(route)
    links = routes[route].adjacent
    prev_links = [href for rel, href in links if rel == 'prev']
    next_links = [href for rel, href in links if rel == 'next']
    if prev_links != ([previous] if previous else []) or len(next_links) > 1:
        errors.append(f'{route}: inconsistent page navigation {links}')
    previous, route = route, next_links[0] if next_links else None

for missing in routes.keys() - visited:
    errors.append(f'{missing}: unreachable from the documentation pager')

if errors:
    print('\n'.join(errors))
    sys.exit(1)
print(f'Checked {len(files)} documentation pages and their local links and anchors.')
