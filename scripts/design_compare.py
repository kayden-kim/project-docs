"""Compare the working design with a catalog recorded in Git."""

import json
import re


PAGES = {'index': '개요', 'foundations': '기초 스타일', 'components': '컴포넌트',
         'patterns': '패턴', 'layouts': '페이지 템플릿'}


def script_data(data):
    return json.dumps(data, ensure_ascii=False, separators=(',', ':')).replace('<', r'\u003c')


def checked_page(page, text, expected):
    # Verify the projection, not the historical viewer's scripts or styling.
    match = re.search(r'^\s*const data = (\{.*\});$', text, re.M)
    if not match:
        raise ValueError(f'{page}.html: 채택본의 카탈로그 데이터를 찾을 수 없습니다.')
    stored = json.loads(match[1])
    if stored.get('page') != page or stored.get('status') != 'Accepted':
        raise ValueError(f'{page}.html: 해당 페이지의 채택본이 아닙니다.')
    if stored != expected:
        # Older catalogs did not store rules. Only that omission is allowed.
        expected['sections'] = {kind: [{k: v for k, v in item.items() if k != 'rules'} for item in items]
                                for kind, items in expected['sections'].items()}
        if stored != expected:
            raise ValueError(f'{page}.html: 기준 커밋의 카탈로그와 당시 원본이 다릅니다.')
    return stored['sections'].get(page)


def visual(item):
    # Links depend on the output directory. Descriptions and state lists come from rules.
    return (item["name"], item["html"], item.get("tokens")) if item else None


def comparison(before, after):
    changes = []
    pages = []
    missing_rules = False

    def change(page, key, label, old, new, theme=None):
        if old != new:
            kind = '추가' if old is None else '삭제' if new is None else '변경'
            changes.append({'name': label, 'kind': kind, 'page': page, 'id': key, 'theme': theme})

    def themes(data):
        return {t['name']: t['tokens'] for t in data['themes']}

    def items(data, page):
        return {item['id']: item for item in data['sections'].get(page, [])}

    old_themes, new_themes = themes(before), themes(after)
    theme_names = new_themes | old_themes
    choices = [{'name': name, 'before': name in old_themes, 'after': name in new_themes}
               for name in theme_names]
    change('index', '', '프로젝트 이름', before['name'], after['name'])
    change('components', '', '공통 표현 스타일', before['css'], after['css'])
    for name in theme_names:
        old, new = old_themes.get(name, {}), new_themes.get(name, {})
        if not old or not new:
            change('foundations', '', f'{name} 테마', old or None, new or None, name)
            continue
        for token in sorted(old.keys() | new.keys()):
            change('foundations', '', f'{name} · {token}', old.get(token), new.get(token), name)
    for page, label in PAGES.items():
        old, new = items(before, page), items(after, page)
        entries = []
        for key, item in (old | new).items():
            entries.append({'id': key, 'name': item['name'], 'before': key in old, 'after': key in new})
            title = f"{label} · {item['name']}"
            change(page, key, title, visual(old.get(key)), visual(new.get(key)))
            if key not in old or key not in new:
                continue
            if "rules" not in old[key]:
                missing_rules = True
                continue
            prev, proposed = old[key]["rules"], new[key]["rules"]
            fields = [{"name": name, "before": prev.get(name), "after": proposed.get(name)}
                      for name in prev | proposed if prev.get(name) != proposed.get(name)]
            if fields:
                changes.append({"name": title, "kind": "변경", "page": page, "id": key, "rules": fields})
        if entries or page in ('index', 'foundations'):
            pages.append({'id': page, 'name': label, 'items': entries})
    return {'pages': pages, 'themes': choices, 'changes': changes, 'missingRules': missing_rules}


def document_changes(before, after):
    # Rules are compared from the definitions themselves, so older catalogs need no stored copy.
    groups = []
    for group, prev in before['rules'].items():
        proposed = after['rules'][group]
        rules = [{'name': name, 'before': prev.get(name), 'after': proposed.get(name)}
                 for name in prev | proposed if prev.get(name) != proposed.get(name)]
        if rules:
            groups.append({'name': group, 'rules': rules})
    return {'documentRules': groups, 'reviewSource': before['source'] != after['source']}


def render_comparison(template, commit, before, after, documents):
    summary = comparison(before, after) | document_changes(*documents)
    summary['commit'] = commit
    summary['status'] = after['status']
    return template.replace('__COMPARE_DATA__', script_data(summary))
