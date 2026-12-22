"""Read design inputs from the working tree and assemble shared HTML fragments."""

from base64 import b64encode
from hashlib import sha256
from html import escape, unescape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
from urllib.parse import quote

from design_check import Scenes, image_version
from docs_check import local_target


INCLUDE = re.compile(r"<!--\s*include:\s*(\S+?)(?:\s+(\{[^\r\n]*?\}))?\s*-->")
PARAM = re.compile(r"\[\[([a-zA-Z0-9_-]+)\]\]")
PAIR = re.compile(r"[A-Za-z0-9_-]+:[A-Za-z0-9_-]+")
IMAGE = re.compile(r"""(<img\b[^>]*?\ssrc\s*=\s*)(["'])(.*?)\2([^>]*)""", re.I | re.S)
CAPTURE = re.compile(r"<img\b[^>]*?\sdata-capture\s*=", re.I)
IMAGE_TYPES = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".webp": "webp", ".svg": "svg+xml"}


def read_text(path):
    return path.read_text(encoding="utf-8-sig")


def relative_url(folder, path):
    return quote(Path(os.path.relpath(path, folder)).as_posix())


class Sources:
    def __init__(self, root, read=read_text, read_bytes=Path.read_bytes):
        self.root = root
        self.read = read
        self.read_bytes = read_bytes
        self._fragments = {}

    def source(self, owner, url, extensions):
        target = local_target(self.root, owner, url)
        if (not target or target[1] or not target[0].is_relative_to(self.root)
                or target[0].suffix.lower() not in extensions):
            raise ValueError(f"{owner.name}: 저장소 안의 원본 파일을 연결하세요: {url}")
        path = target[0]
        design_dir = self.root / 'docs/design'
        if any(path.is_relative_to(folder) for folder in
               (design_dir / 'catalog', design_dir / 'mockups', self.root / '.work')):
            raise ValueError(f"생성한 파일이나 임시 파일을 원본으로 쓸 수 없습니다: {url}")
        return path

    def image(self, owner, match, output):
        url = unescape(match[3])
        if url.startswith("data:"):
            return match[0]
        image = self.source(owner, url, IMAGE_TYPES)
        data = self.read_bytes(image)
        if output and CAPTURE.match(match[0]):
            # The version makes this HTML change with the image, so scene checks notice a new capture.
            url = f"{relative_url(output, image)}?v={image_version(data)}"
        else:
            url = f"data:image/{IMAGE_TYPES[image.suffix.lower()]};base64,{b64encode(data).decode()}"
        return f"{match[1]}{match[2]}{url}{match[2]}{match[4]}"

    def fragment(self, path, params=None, stack=(), output=None):
        """Assemble a body fragment; captures are linked from the output folder, or embedded without one."""
        if path in stack:
            chain = ' → '.join(file.name for file in (*stack, path))
            raise ValueError(f"HTML 조각 순환 참조: {chain}")
        if path not in self._fragments:
            text = self.read(path).strip()
            if not text or re.search(r"<(?:script|style|link|iframe|base|meta|html|body)\b", text, re.I):
                raise ValueError(f"{path.name}: 스크립트와 스타일을 제외한 본문 HTML 조각이 필요합니다.")
            self._fragments[path] = text
        text = self._fragments[path]
        values = params or {}

        def substitute(match):
            if match[1] not in values:
                raise ValueError(f"{path.name}: HTML 조각의 입력값 누락: {match[1]}")
            return escape(values[match[1]])

        def literal(part):
            if re.search(r"<!--\s*include\b", part):
                raise ValueError(f"{path.name}: include 경로와 JSON 형식을 확인하세요.")
            return IMAGE.sub(lambda match: self.image(path, match, output), PARAM.sub(substitute, part))

        # Only expand directives in the original text. Parameter values are inert.
        chunks = []
        start = 0
        for match in INCLUDE.finditer(text):
            chunks.append(literal(text[start:match.start()]))
            child = self.source(path, match[1], {'.html'})
            args = json.loads(match[2]) if match[2] else {}
            if not isinstance(args, dict) or not all(isinstance(v, str) for v in args.values()):
                raise ValueError(f"{path.name}: include 입력값은 문자열이어야 합니다.")
            chunks.append(self.fragment(child, values | args, (*stack, path), output))
            start = match.end()
        chunks.append(literal(text[start:]))
        return ''.join(chunks)


class SpecimenStates(HTMLParser):
    def __init__(self):
        super().__init__()
        self.pairs = set()

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if 'data-variant' in values or 'data-state' in values:
            pair = f"{values.get('data-variant') or ''}:{values.get('data-state') or ''}"
            if not PAIR.fullmatch(pair):
                raise ValueError(f"data-variant와 data-state를 같은 요소에 표시하세요: {pair}")
            self.pairs.add(pair)


def check_states(item, component):
    key = item['id']
    required = component.get('필수 조합')
    if not required:
        raise ValueError(f"{key}: '필수 조합'에 지원하는 변형:상태를 지정하세요.")
    pairs = list(required.ids('기준'))
    if not all(PAIR.fullmatch(pair) for pair in pairs) or len(set(pairs)) != len(pairs):
        raise ValueError(f"{key}: 필수 조합의 형식이나 중복을 확인하세요: {required.text('기준')}")
    parser = SpecimenStates()
    parser.feed(item['html'])
    parser.close()
    missing = set(pairs) - parser.pairs
    if missing:
        raise ValueError(f"{key}: 시각 예시 조합 누락: {', '.join(sorted(missing))}")
    item['pairs'] = pairs


def mockup_html(body, themes, css, title):
    def invalid(path, line, message):
        raise ValueError(f"{title}:{line}: {message}")

    scenes = Scenes(title, invalid)
    scenes.feed(body)
    scenes.close()
    if not scenes.anchors:
        raise ValueError(f"{title}: 시안 원본에 data-screen 장면이 없습니다.")
    navigation = ''
    if len(scenes.anchors) > 1:
        links = []
        for anchor, (screen, state, region) in scenes.anchors.items():
            label = ' · '.join(filter(None, (screen, state, region)))
            links.append(f'<a href="#{quote(anchor)}">{escape(label)}</a>')
        navigation = '<nav aria-label="시안 목차">' + ' | '.join(links) + '</nav>'
    switcher = ''
    if len(themes) > 1:
        options = ''.join(f'<option value="{i}">{escape(t["name"])}</option>' for i, t in enumerate(themes))
        switcher = f'<label>시안 테마 <select id="mockup.theme">{options}</select></label>'
    controls = ''
    if navigation or switcher:
        controls = f'<div class="mockup-tools">{navigation}{switcher}</div>'
        css += """
.mockup-tools {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: 0.75rem; padding: 0.6rem 1rem; border-bottom: 1px solid GrayText;
  background: Canvas; color: CanvasText; color-scheme: light dark; font: 0.875rem/1.5 system-ui;
}
.mockup-tools select {
  padding: 0.25rem 0.5rem; background: Field; color: FieldText; border: 1px solid GrayText;
}
.mockup-tools a { color: LinkText; }
"""
    tokens = json.dumps([t['tokens'] for t in themes], ensure_ascii=False).replace('<', r'\u003c')
    css = re.sub(r'<(?=/style)', lambda _: r'\3c ', css, flags=re.I)
    script = f'''const themes = {tokens};
function apply(index) {{
  for (const [name, value] of Object.entries(themes[index]))
    document.documentElement.style.setProperty('--' + name.replaceAll('.', '-'), value);
}}
const select = document.getElementById('mockup.theme');
select?.addEventListener('change', () => apply(select.value));
apply(0);'''
    digest = b64encode(sha256(script.encode()).digest()).decode()
    images = "data: 'self'" if CAPTURE.search(body) else 'data:'
    return f'''<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{digest}'; img-src {images}; font-src data:; base-uri 'none'; form-action 'none'">
<title>{escape(title)}</title><style>{css}</style></head><body>
{controls}
<script>{script}</script>
{body}
</body></html>
'''
