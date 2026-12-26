# /// script
# requires-python = ">=3.11"
# dependencies = ["markdown-it-py==4.0.0", "mdurl==0.1.2"]
# ///
"""Cross-check design decisions, per-screen selections, source links or HTML mockups and approved scopes."""

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import date
from functools import cached_property
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path

if __name__ == "__main__":
    sys.dont_write_bytecode = True

from docs_check import design_modes, design_source, direct_spec, is_project_doc, local_target, project_files, rows


def design_rules(root, path, error):
    choices, exceptions, retired = {}, {}, set()
    pattern_lines = {}
    status = None
    for row in rows(path):
        if row.text("항목") == "상태":
            status = row.text("값")
        elif "선택 ID" in row.cells:
            key = row.text("선택 ID")
            if not re.fullmatch(r"(?:LAY|PAT)-[0-9]{3,}", key) or key in choices:
                error(path, row.line, f"선택 ID 형식 오류 또는 중복: {key}")
            row.require(error, "이름", "적용 범위", "대표 화면·원본")
            if key.startswith("PAT-"):
                row.require(error, "허용 배치", "기본 조합")
                if row.text("전환 조건") != "없음":
                    row.require(error, "전환 조건")
                pattern_lines[key] = row.line
                choices[key] = set(row.ids("허용 배치"))
            else:
                choices[key] = None
        elif "이전 ID" in row.cells and "대체 ID" in row.cells:
            retired.add(row.text("이전 ID"))
        elif "예외 기준" in row.cells:
            key = row.text("ID")
            if not re.fullmatch(r"DESIGN-EX-[0-9]{3,}", key) or key in exceptions:
                error(path, row.line, f"예외 ID 형식 오류 또는 중복: {key}")
            row.require(error, "화면 ID", "대상과 범위", "예외 기준", "이유·채택 근거", "재검토 조건")
            exceptions[key] = (row.link(root, "대상 스펙"), row.text("화면 ID"), row.line)
    if status == "Accepted" and not any(key.startswith("LAY-") for key in choices):
        error(path, 1, "채택된 디자인에 현행 페이지 템플릿 ID가 없습니다.")
    for pattern, line in pattern_lines.items():
        for layout in choices[pattern]:
            if not layout.startswith("LAY-") or layout not in choices:
                error(path, line, f"{pattern}의 허용 배치가 현행 페이지 템플릿이 아닙니다: {layout}")
    for key in retired & choices.keys():
        error(path, 1, f"이전 ID를 현행 기준으로 재사용했습니다: {key}")
    return status, choices, exceptions


def read_spec(root, path, error, text=None, *, direct=False):
    """Collect the linked source, screen states and per-screen selections of a spec file or revision."""
    scenes, selected = set(), {}
    mockup = None
    for row in rows(path, text=text):
        field = row.text("항목")
        if direct and field in {"HTML 시안", "HTML 시안 원본"} and row.text("값") != "없음":
            error(path, row.line, f"원본 직접 대조에서는 '{field}' 항목을 생략하거나 '없음'으로 둡니다.")
        elif direct and field == "디자인 원본" and row.text("값") != "없음":
            if mockup:
                error(path, row.line, "한 스펙에는 디자인 원본 하나만 연결합니다.")
            else:
                mockup = design_source(root, row, "값")
                if not mockup:
                    error(path, row.line, "디자인 원본에 HTTPS 링크 또는 로컬 디자인 파일 링크 하나가 필요합니다.")
        elif field == "HTML 시안" and row.text("값") != "없음":
            if mockup:
                error(path, row.line, "한 스펙에는 시안 하나만 연결합니다.")
            mockup = row.link(root, "값")
            relative = path.relative_to(root / "docs/specs").with_suffix(".html")
            if mockup != root / "docs/design/mockups" / relative:
                error(path, row.line, f"HTML 시안은 mockups/{relative.as_posix()} 파일을 링크해야 합니다.")
        if "화면 ID" not in row.cells:
            continue
        screen = row.text("화면 ID")
        if "상태" in row.cells and "진입 조건" in row.cells:
            scene = (screen, row.text("상태"))
            if scene in scenes:
                error(path, row.line, f"화면 상태 중복: {scene}")
            scenes.add(scene)
        if "페이지 템플릿" in row.cells:
            if screen in selected:
                error(path, row.line, f"디자인 선택 중복: {screen}")
            selected[screen] = row
    return mockup, scenes, selected


def check_spec(root, path, choices, exceptions, error, direct):
    mockup, scenes, selected = read_spec(root, path, error, direct=direct)
    used_exceptions = set()
    screens = {screen for screen, _ in scenes}
    if mockup:
        if not scenes:
            error(path, 1, "시안에 대응하는 화면 상태 표가 없습니다.")
        for screen in screens - selected.keys():
            error(path, 1, f"디자인 선택이 없습니다: {screen}")
    for screen, row in selected.items():
        layout = row.text("페이지 템플릿")
        if not mockup and (not layout or "{{" in layout):
            continue  # F1: the behavior spec can precede design selection.
        row.require(error, "선택 근거")
        if screen not in screens:
            error(path, row.line, f"화면 상태 표에 없는 화면 ID: {screen}")
        if not layout.startswith("LAY-") or layout not in choices:
            error(path, row.line, f"현행 페이지 템플릿이 아닙니다: {layout}")
        for key in ("패턴", "예외"):
            if row.text(key) == "없음":
                continue
            for ref in row.ids(key):
                if key == "패턴":
                    if not ref.startswith("PAT-") or ref not in choices:
                        error(path, row.line, f"현행 패턴이 아닙니다: {ref}")
                    elif layout not in choices[ref]:
                        error(path, row.line, f"{ref}에 허용되지 않은 배치: {layout}")
                elif ref not in exceptions or exceptions[ref][:2] != (path, screen):
                    error(path, row.line, f"이 스펙·화면에 허용되지 않은 예외: {ref}")
                else:
                    used_exceptions.add(ref)
    return mockup, scenes, used_exceptions


VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input",
                  "link", "meta", "param", "source", "track", "wbr"})
DOCUMENT = frozenset({"html", "head", "body"})  # Their content (e.g. the scene contents list) is not a shell.
PRESENTATION = frozenset({"style", "script"})  # Shared CSS and generated theme tokens.
# design_sources adds these rules once a mockup has a contents list or theme switcher; they style no scene.
TOOLS_CSS = re.compile(r"\.mockup-tools\b[^{}]*\{[^{}]*\}")


PNG = "data:image/png;base64,"
PNG_SIGNATURE = b"\x89PNG"


def image_version(data):
    return sha256(data).hexdigest()[:12]


@dataclass
class Scene:
    line: int
    anchor: str
    digest: bytes | None = None
    shell: bytes | None = None  # Start tags and outside-scene content of enclosing elements.


@dataclass(eq=False)
class Element:
    tag: str
    start: str
    scene: bool
    shell: object = None


class Scenes(HTMLParser):
    def __init__(self, path, error):
        super().__init__()
        self.path = path
        self.error = error
        self.ids = set()
        self.anchors = {}
        self.frames = {}
        self.captures = []
        self.style = None
        self._open = {}
        self._source = None

    def snapshot(self, text):
        # Only the checker needs source spans and context. The generator just collects anchors.
        self._source = text
        self._lines = [0]
        self._lines.extend(m.end() for m in re.finditer("\n", text))
        self._stack, self._scenes, self._style = [], [], sha256()
        self.feed(text)
        self.close()
        for scene, ancestors in self._scenes:
            scene.shell = sha256(b"\0".join(element.start.encode() + (element.shell.digest() if element.shell else b"")
                                            for element in ancestors)).digest()
        self.style = self._style.digest()
        return self.frames

    def _shell(self, token):
        """Add a token to each enclosing element up to the innermost scene, so sibling scenes stay out."""
        for element in reversed(self._stack):
            if element.shell:
                element.shell.update(token.encode() + b"\0")
            if element.scene:
                break

    def _enter(self, tag, scene):
        ancestors = list(self._stack)
        start = self.get_starttag_text()
        if tag == "link":
            self._style.update(start.encode() + b"\0")
        if not scene:
            self._shell(start)
        if tag not in VOID:
            self._stack.append(Element(tag, start, scene, None if tag in DOCUMENT else sha256()))
        return ancestors

    def _leave(self, tag):
        if tag in VOID:
            return
        for depth in range(len(self._stack) - 1, -1, -1):
            if self._stack[depth].tag == tag:
                scene = self._stack[depth].scene
                del self._stack[depth:]
                if scene:
                    return
                break
        self._shell(f"</{tag}>")

    def handle_data(self, data):
        if self._source is None:
            return
        if self._stack and self._stack[-1].tag in PRESENTATION:
            tag = self._stack[-1].tag
            if tag == "style":
                data = " ".join(TOOLS_CSS.sub("", data).split())
            self._style.update(tag.encode() + b"\0" + data.encode() + b"\0")
        elif text := " ".join(data.split()):
            self._shell(text)

    def _position(self):
        line, column = self.getpos()
        return self._lines[line - 1] + column

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        line = self.getpos()[0]
        ancestors = self._enter(tag, "data-screen" in values) if self._source is not None else None
        if tag == "img" and values.get("data-capture"):
            self.captures.append((line, values.get("src") or ""))
        anchor = values.get("id")
        if anchor:
            if anchor in self.ids:
                self.error(self.path, line, f"HTML id 중복: {anchor}")
            self.ids.add(anchor)
        if "data-screen" not in values:
            if tag in self._open:
                self._open[tag].append(None)  # A nested element with the same tag.
            return
        frame = tuple((values.get(f"data-{key}") or "").strip()
                      for key in ("screen", "state", "region"))
        if frame in self.frames:
            self.error(self.path, line, f"시안 장면 중복: {frame} (첫 위치 {self.frames[frame].line}행)")
        scene = self.frames[frame] = Scene(line, anchor)
        if self._source is not None:
            self._scenes.append((scene, ancestors))
            if tag in VOID:
                scene.digest = sha256(self.get_starttag_text().encode()).digest()
            else:
                self._open.setdefault(tag, []).append((scene, self._position()))
        if not anchor or any(char.isspace() for char in anchor):
            self.error(self.path, line, f"장면에 공백 없는 HTML id가 필요합니다: {frame}")
        else:
            self.anchors[anchor] = frame

    def handle_endtag(self, tag):
        if self._source is not None:
            self._leave(tag)
        if tag not in self._open:
            return
        entry = self._open[tag].pop()
        if not self._open[tag]:
            del self._open[tag]
        if entry:
            scene, start = entry
            end = self._position()
            # HTMLParser calls both handlers at the same position for <element />.
            markup = self._source[start:end] if end != start else self.get_starttag_text()
            scene.digest = sha256(markup.encode()).digest()


def check_capture(root, path, line, source, error):
    """A linked capture is part of the mockup, so the file must still be the one the mockup was made with."""
    if source.startswith(PNG):
        return
    target = local_target(root, path, source)
    if not target or not target[0].is_relative_to(root):
        error(path, line, f"저장소 안의 PNG 캡처를 연결하세요: {source[:80]}")
        return
    try:
        data = target[0].read_bytes()
    except OSError:
        error(path, line, f"시안에 연결한 캡처를 읽을 수 없습니다: {source}")
        return
    if not data.startswith(PNG_SIGNATURE):
        error(path, line, f"시안에 연결한 캡처가 PNG가 아닙니다: {source}")
        return
    version = image_version(data)
    if source.partition("?")[2] != f"v={version}":
        error(path, line, f"시안에 연결한 캡처가 바뀌었습니다: {source} (현재 v={version}). "
              "이미지를 되돌리거나 시안을 다시 만드세요.")


def check_html(root, path, expected, error):
    parser = Scenes(path, error)
    try:
        parser.snapshot(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError) as exc:
        error(path, 1, f"시안을 읽을 수 없습니다: {exc}")
    for line, source in parser.captures:
        check_capture(root, path, line, source, error)
    for frame, scene in parser.frames.items():
        if not all(frame[:2]) or "전체" in frame or frame[:2] not in expected:
            error(path, scene.line, f"스펙과 다른 시안 화면·상태: {frame[:2]}")
    for scene in expected - {frame[:2] for frame in parser.frames}:
        error(path, 1, f"시안에 빠진 화면·상태: {scene}")
    return parser


def adopted_scenes(root, mockup, spec, commit, current, history, error, notice, *, direct=False):
    """Return the spec states a kept mockup was adopted with; later spec edits wait for the new design."""
    short = commit.decode()[:12]
    problems = []
    try:
        text = history.text_at(commit, spec)
    except ValueError as exc:
        problems.append(str(exc))
    else:
        linked, before, _ = read_spec(root, spec, lambda _, line, message: problems.append(f"{line}행 {message}"),
                                      text, direct=direct)
        if linked != mockup:
            problems.append("디자인 원본이 이전 채택 커밋과 다릅니다." if direct else
                            f"HTML 시안이 {mockup.relative_to(root).as_posix()}가 아닙니다.")
        elif not before:
            problems.append("화면 상태 표가 없습니다.")
    if problems:
        error(spec, 1, f"이전 채택 커밋 {short}의 스펙으로 기존 시안을 대조할 수 없습니다: {problems[0]}")
        return current
    added, removed = sorted(current - before), sorted(before - current)
    renamed = []
    for screen in sorted({name for name, _ in added} & {name for name, _ in removed}):
        new = [scene for scene in added if scene[0] == screen]
        old = [scene for scene in removed if scene[0] == screen]
        if len(new) == len(old) == 1:
            renamed.append(f"{screen} / {old[0][1]} → {new[0][1]}")
            added.remove(new[0])
            removed.remove(old[0])
    parts = [f"{label} {', '.join(items)}" for label, items in (
        ("추가", [" / ".join(scene) for scene in added]), ("삭제", [" / ".join(scene) for scene in removed]),
        ("이름 변경(추정)", renamed)) if items]
    if parts:
        notice(spec if direct else mockup, 1, f"채택 후 시안 갱신 필요: {spec.relative_to(root).as_posix()}의 화면 상태가 "
               f"이전 채택 커밋 {short}와 다릅니다({'; '.join(parts)}). DESIGN.md 채택 전에는 기존 시안을 "
               "당시 스펙 상태로 대조하며, 바뀐 상태는 구현이나 새 시안 승인의 근거가 아닙니다.")
    return before


def scope_size(scope):
    """Count the leading scope parts that must match; '전체' covers everything below it."""
    return scope.index("전체") if "전체" in scope else len(scope)


def check_shortcuts(root, row, target, anchors, matched, error):
    missing = {frame[:2] for frame in matched}
    for url in row.urls("화면·상태 바로가기"):
        link = local_target(root, row.source, url)
        if not link or link[0] != target or link[1] not in anchors:
            error(row.source, row.line, f"시안 장면을 찾을 수 없는 바로가기: {url}")
            continue
        frame = anchors[link[1]]
        if frame not in matched:
            error(row.source, row.line, f"목록 행의 범위와 다른 장면 바로가기: {url}")
        else:
            missing.discard(frame[:2])
    for scene in missing:
        error(row.source, row.line, f"화면·상태 바로가기 누락: {scene}")


# Exact Git tag names only: no revision syntax such as `..`, `@{`, `^`, `~` or `:`.
TAG = re.compile(r"tag:(?![-./])(?!.*(?:\.\.|@\{|//|/\.|\.lock/))(?!.*(?:[/.]|\.lock)$)"
                 r"[^\s~^:?*\[\\{}\x00-\x1f\x7f]+")
EVIDENCE = re.compile(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+(?:\s*,\s*[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+)*")
GIT_STATUS = {"missing", "ambiguous", "unavailable"}


class History:
    """Read design and mockup revisions from local Git objects."""

    def __init__(self, root):
        self.root = root
        self.batch = None
        self.commits, self.snapshots = {}, {}

    def git(self, *args):
        try:
            done = subprocess.run(["git", *args], cwd=self.root, capture_output=True,
                                  env={**os.environ, "GIT_NO_LAZY_FETCH": "1"})
        except OSError:
            return None
        return done.stdout if done.returncode == 0 else None

    @cached_property
    def prefix(self):
        output = self.git("rev-parse", "--show-prefix")
        return None if output is None else output.rstrip(b"\r\n")

    @cached_property
    def tags(self):
        output = self.git("for-each-ref", "--format=%(objectname) %(refname)", "refs/tags/")
        if output is None:
            return None
        return {ref: oid for oid, ref in (line.split(b" ", 1) for line in output.splitlines())}

    def object(self, name):
        """Return (type or status, object ID, content) from one shared `git cat-file --batch`."""
        if self.batch is None:
            try:
                self.batch = subprocess.Popen(["git", "cat-file", "--batch"], cwd=self.root,
                                              env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
                                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            except OSError:
                self.batch = False
        if not self.batch or b"\n" in name:
            return "unavailable", b"", b""
        try:
            self.batch.stdin.write(name + b"\n")
            self.batch.stdin.flush()
            header = self.batch.stdout.readline().split()
            if header and header[-1] in {b"missing", b"ambiguous"}:
                return header[-1].decode(), b"", b""
            oid, kind, size = header
            content = self.batch.stdout.read(int(size))
            self.batch.stdout.read(1)
            return kind.decode(), oid, content
        except (OSError, ValueError):
            self.close()
            return "unavailable", b"", b""

    def close(self):
        if self.batch:
            try:
                self.batch.stdin.close()
            except OSError:
                self.batch.kill()
            self.batch.wait()
            self.batch.stdout.close()
        self.batch = False

    def commit(self, version):
        if version not in self.commits:
            self.commits[version] = self.resolve(version)
        return self.commits[version]

    def resolve(self, version):
        """Map `tag:<exact tag>` or a hexadecimal commit ID to ("commit", ID), ("manual", why) or ("error", why)."""
        unreadable = ("manual", "로컬 Git 기록을 읽을 수 없습니다")
        if version.startswith("tag:"):
            if self.tags is None:
                return unreadable
            target = self.tags.get(b"refs/tags/" + version[4:].encode())
            if not target:
                return "manual", f"로컬 Git에 태그 {version[4:]}가 없습니다"
            kind, oid, _ = self.object(target + b"^{commit}")
            if kind == "commit":
                return "commit", oid
            if kind == "unavailable":
                return unreadable
            return "error", f"시안 버전 태그가 커밋을 가리키지 않습니다: {version}"
        name = version.lower().encode()
        kind, oid, _ = self.object(name + b"^{commit}")
        if kind == "commit" and oid.startswith(name):
            return "commit", oid
        if kind == "unavailable":
            return unreadable
        if kind == "ambiguous":
            return "error", f"시안 버전 해시가 여러 커밋과 겹칩니다. 더 긴 해시를 쓰세요: {version}"
        bare, bare_oid, _ = self.object(name)
        if bare not in GIT_STATUS and bare_oid.startswith(name):
            return "error", f"시안 버전 해시가 커밋이 아닌 Git 개체입니다: {version}"
        if kind == "commit":
            return "error", f"시안 버전 해시와 같은 이름의 Git 참조가 있습니다. 전체 커밋 해시를 쓰세요: {version}"
        return "manual", f"로컬 Git 기록에 커밋 {version}이 없습니다(얕은 복제일 수 있습니다)"

    def bytes_at(self, commit, path):
        if self.prefix is None:
            raise ValueError("로컬 Git 기록을 읽을 수 없습니다.")
        kind, _, content = self.object(commit + b":" + self.prefix + path.relative_to(self.root).as_posix().encode())
        if kind != "blob":
            raise ValueError(f"기준 커밋 {commit.decode()[:12]}에 {path.relative_to(self.root)} 파일이 없습니다.")
        return content

    def text_at(self, commit, path):
        return self.bytes_at(commit, path).decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")

    def design_commit(self, ref):
        commit = self.git("rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}")
        if not commit:
            raise ValueError(f"로컬 Git에서 기준 커밋을 찾을 수 없습니다: {ref}")
        commit = commit.strip()
        design = self.root / "docs/design/DESIGN.md"
        states = [r.text("값") for r in rows(design, text=self.text_at(commit, design))
                  if "값" in r.cells and r.text("항목") == "상태"]
        if states != ["Accepted"]:
            raise ValueError(f"기준 커밋 {commit.decode()[:12]}의 DESIGN.md가 Accepted가 아닙니다.")
        return commit

    def frames(self, version, path):
        """Return ("frames", scenes at the recorded revision) or a manual/error classification."""
        status, value = self.commit(version)
        if status != "commit":
            return status, value
        key = (value, path)
        if key not in self.snapshots:
            self.snapshots[key] = self.read_frames(value, path)
        return self.snapshots[key]

    def read_frames(self, commit, path):
        if self.prefix is None:
            return "manual", "로컬 Git 기록을 읽을 수 없습니다"
        kind, _, content = self.object(commit + b":" + self.prefix + path.encode())
        short = commit.decode()[:12]
        if kind != "blob":
            return "manual", f"커밋 {short}에 {path} 파일이 없습니다(경로가 옮겨졌을 수 있습니다)"
        problems = []
        parser = Scenes(path, lambda _, line, message: problems.append(f"{line}행 {message}"))
        try:
            text = content.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
            frames = parser.snapshot(text)
        except UnicodeError:
            return "manual", f"커밋 {short}의 {path}를 UTF-8로 읽을 수 없습니다"
        return "frames", (frames, parser.style, f"커밋 {short}의 장면 식별 불가: {problems[0]}" if problems else None)


def check_scope_history(root, row, target, scope, matched, parser, history, error, notice):
    """Reject scenes approved now that the recorded version did not have, or require manual evidence."""
    path = target.relative_to(root).as_posix()
    urls = row.urls("시안 버전")
    version = urls[0] if urls else row.text("시안 버전")
    if urls:
        status, value = "manual", "고정 버전 링크는 자동으로 대조하지 않습니다"
    else:
        status, value = history.frames(version, path)
    if status == "error":
        error(row.source, row.line, value)
        return
    if status == "frames":
        recorded, style, problem = value
        frames = parser.frames
        if grown := sorted(matched - recorded.keys()):
            error(row.source, row.line, f"채택 당시 시안({version})에 없던 장면을 채택 범위에 넣었습니다: "
                  + ", ".join(" / ".join(part or "-" for part in frame) for frame in grown))
            return
        for key in matched:
            before, current = recorded[key], frames[key]
            label = f"{path} ({version}) {' / '.join(part or '-' for part in key)}"
            if before.anchor != current.anchor:
                error(target, current.line, f"채택 장면 주소 변경: {label} #{before.anchor} → #{current.anchor}")
            elif before.digest is None or current.digest is None:
                notice(target, current.line, f"장면 검토 필요: {label} #{current.anchor}의 끝을 확인할 수 없습니다.")
            elif before.digest != current.digest:
                notice(target, current.line, f"장면 검토 필요: {label} #{current.anchor}의 HTML이 채택 당시와 다릅니다.")
            if before.anchor == current.anchor and before.shell != current.shell:
                notice(target, current.line, f"장면 검토 필요: {label} #{current.anchor}를 감싼 상위 배치·셸"
                       "(장면 밖 상위 요소)이 채택 당시와 다릅니다.")
        if parser.style is not None and style != parser.style:
            scenes = ", ".join(sorted(f"#{frames[key].anchor}" for key in matched))
            notice(target, 1, f"장면 검토 필요: {path} ({version}) 공통 스타일·토큰(<style>·<script>)이 "
                   f"채택 당시와 다릅니다: {scenes}")
        if not problem:
            return
        value = problem
    label = f"수동 확인 필요: {path} 범위 {' / '.join(scope)}, 시안 버전 {version} ({value})"
    require_scope_evidence(row, label, error, notice)


def require_scope_evidence(row, label, error, notice):
    evidence = row.text("범위 대조 근거")
    if "{{" not in evidence and (row.urls("범위 대조 근거") or EVIDENCE.fullmatch(evidence)):
        notice(row.source, row.line, f"{label}, 범위 대조 근거 {evidence}")
    else:
        error(row.source, row.line, f"{label}. '범위 대조 근거'에 결정 ID나 링크를 남겨야 합니다.")


def check_mockup_decision(row, error):
    day = row.text("결정일")
    try:
        valid_day = date.fromisoformat(day).isoformat() == day
    except ValueError:
        valid_day = False
    if not valid_day:
        error(row.source, row.line, "결정일은 유효한 날짜(YYYY-MM-DD)여야 합니다.")

    version = row.text("시안 버전")
    urls = row.urls("시안 버전")
    revision = re.fullmatch(r"[0-9a-fA-F]{7,40}|[0-9a-fA-F]{64}", version) or TAG.fullmatch(version)
    link = len(urls) == 1 and re.match(r"https?://[^/]+/.+", urls[0])
    if "{{" in version or not (revision or link):
        error(row.source, row.line, "시안 버전에 당시 커밋 해시, tag:태그 또는 고정 버전 링크가 필요합니다.")
        return False
    return True


def previous_design(tables):
    return next((r.text("값") for r in tables if r.text("항목") == "이전 채택 커밋"), "없음")


def approval(row, direct):
    fields = ("문서", "대상 화면 스펙", "화면 ID", "화면 상태", "영역", "채택 근거", "결정일", "시안 버전")
    if direct:
        fields += ("화면·상태 바로가기", "범위 대조 근거")
    # Reference-style Markdown links can change destinations without changing the visible cell.
    return tuple((row.text(key), tuple(row.urls(key))) for key in fields)


def previous_commit(design, status, history):
    """Return the adopted commit a Draft DESIGN.md changes, or None for a first draft or an adopted design."""
    if status != "Draft" or (base := previous_design(rows(design))) == "없음":
        return None
    if not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", base):
        raise ValueError("이전 채택 커밋에는 전체 커밋 해시가 필요합니다.")
    commit = history.design_commit(base)
    if commit.decode() != base.lower():
        raise ValueError("이전 채택 커밋과 Git에서 찾은 커밋이 다릅니다.")
    return commit


def check_source_scope(root, row, scope, sources, regions, error, notice):
    spec = row.link(root, "대상 화면 스펙")
    if spec not in sources:
        error(row.source, row.line, "디자인 원본을 연결한 대상 화면 스펙이 필요합니다.")
        return
    source, scenes = sources[spec]
    if design_source(root, row, "문서") != source:
        error(row.source, row.line, "문서 링크가 대상 화면 스펙의 디자인 원본과 다릅니다.")
    shortcut = design_source(root, row, "화면·상태 바로가기")
    if source.startswith("file:"):
        valid_node = shortcut and shortcut.startswith(source.partition("#")[0] + "#")
    else:
        valid_node = shortcut and not shortcut.startswith("file:")
    if not valid_node:
        error(row.source, row.line, "화면·상태 바로가기에 디자인 원본의 노드 링크 하나가 필요합니다.")
    row.require(error, "화면 ID", "화면 상태", "영역")
    scene, region = scope[:2], scope[2]
    if "전체" in scene or scene not in scenes:
        error(row.source, row.line, f"스펙에 있는 화면 ID와 화면 상태를 각각 명시하세요: {scene}")
    else:
        listed = regions.setdefault((spec, scene), set())
        if region in listed or "전체" in listed or (region == "전체" and listed):
            error(row.source, row.line, f"디자인 원본 채택 범위 중복: {scope}")
        listed.add(region)
    if row.text("상태") == "Accepted":
        check_mockup_decision(row, error)
        label = f"수동 확인 필요: {' / '.join(scope)}, 시안 버전 {row.text('시안 버전')}의 원본 노드와 채택 범위"
        require_scope_evidence(row, label, error, notice)


def check_index(root, design, status, base, owners, mockups, sources, history, error, notice):
    index = design.parent / "README.md"
    if not index.is_file():
        error(index, 1, "디자인 목록이 없습니다.")
        return
    regions = {}
    registered = set()
    covered = {path: set() for path in mockups}
    previous = set()
    if base:
        try:
            adopted_modes = design_modes(root, design, text=history.text_at(base, design))
            kept = set()
            for row in rows(index, text=history.text_at(base, index)):
                spec = row.link(root, "대상 화면 스펙")
                if not spec:
                    continue
                direct = direct_spec(adopted_modes, spec)
                if direct and spec in sources:
                    kept.add(spec)
                if row.text("상태") == "Accepted":
                    previous.add(approval(row, direct))
            # Only previously listed originals are frozen. A new Draft has no adopted spec yet.
            for spec in kept:
                source, current = sources[spec]
                sources[spec] = source, adopted_scenes(root, source, spec, base, current, history, error, notice,
                                                      direct=True)
        except ValueError as exc:
            error(design, 1, str(exc))
        for path in mockups:
            try:
                if history.text_at(base, path) != path.read_text(encoding="utf-8-sig"):
                    error(path, 1, "기존 시안은 공통 디자인 채택 후에 갱신하세요.")
            except (OSError, ValueError) as exc:
                error(path, 1, str(exc))
    for row in rows(index):
        if "문서" not in row.cells and "대상 화면 스펙" not in row.cells:
            continue
        target = row.link(root, "문서")
        if (target != design and target not in mockups and
                row.cells.keys().isdisjoint(("대상 화면 스펙", "화면·상태 바로가기", "시안 버전"))):
            continue  # Other tables, such as component definitions, are not approvals.
        spec = row.link(root, "대상 화면 스펙")
        direct = spec in sources
        decision = row.text("상태")
        if decision not in {"Accepted", "Draft"}:
            error(index, row.line, "시안과 디자인 상태는 Accepted 또는 Draft여야 합니다.")
        if decision == "Accepted":
            row.require(error, "채택 근거")
            if status != "Accepted" and approval(row, direct) not in previous:
                error(index, row.line, "공통 디자인 채택 전에는 이전 채택 커밋의 시안 승인만 유지할 수 있습니다.")
        scope = tuple(row.text(key) for key in ("화면 ID", "화면 상태", "영역"))
        if target == design:
            if target in registered or decision != status:
                error(index, row.line, "DESIGN.md의 등록이 중복되거나 문서와 상태가 다릅니다.")
            if scope != ("없음",) * 3 or row.text("대상 화면 스펙") != "없음":
                error(index, row.line, "DESIGN.md의 대상 스펙과 범위에는 '없음'을 씁니다.")
        elif direct:
            check_source_scope(root, row, scope, sources, regions, error, notice)
            continue
        elif target not in mockups or spec != owners[target]:
            error(index, row.line, "시안을 연결한 스펙과 대상 화면 스펙이 다릅니다. "
                  "직접 대조하려면 디자인 원본을 연결한 대상 화면 스펙이 필요합니다.")
            continue
        else:
            versioned = decision == "Accepted" and check_mockup_decision(row, error)
            size = scope_size(scope)
            parser = mockups[target]
            matched = {frame for frame in parser.frames if frame[:size] == scope[:size]}
            if not all(scope) or any(x != "전체" for x in scope[size:]) or not matched:
                error(index, row.line, f"시안에 없는 범위 또는 잘못된 '전체' 범위: {scope}")
            elif covered[target] & matched:
                error(index, row.line, f"시안 채택 범위 중복: {scope}")
            else:
                check_shortcuts(root, row, target, parser.anchors, matched, error)
                if versioned:
                    check_scope_history(root, row, target, scope, matched, parser, history, error, notice)
            covered[target].update(matched)
        registered.add(target)
    if sources:
        for spec, (_, scenes) in sources.items():
            for scene in scenes:
                if (spec, scene) not in regions:
                    error(index, 1, f"목록에 없는 디자인 원본 장면: {spec.relative_to(root)} {' / '.join(scene)}")
        notice(design, 1, "원본 직접 대조: 링크와 목록만 검사합니다. 카탈로그와 장면은 실제 원본을 열어 확인하세요.")
    for path, parser in mockups.items():
        missing = {frame[:2] for frame in parser.frames}
        missing.difference_update(frame[:2] for frame in covered[path])
        for screen, state in missing:
            error(index, 1, f"목록에 없는 시안 장면: {path.relative_to(design.parent).as_posix()} {screen} / {state}")
    required = set(mockups)
    if design.is_file() or mockups or sources:
        required.add(design)
    for path in required - registered:
        error(index, 1, f"디자인 목록에 등록해야 합니다: {path.name}")


def main(root):
    markdown, html = project_files(root)
    design = root / "docs/design/DESIGN.md"
    mockups = {path for path in html if path.is_relative_to(design.parent / "mockups")}
    errors, notices = set(), set()

    def error(path, line, message):
        errors.add((path.relative_to(root).as_posix(), line, message))

    def notice(path, line, message):
        notices.add((path.relative_to(root).as_posix(), line, message))

    status, choices, exceptions = design_rules(root, design, error) if design in markdown else (None, {}, {})
    try:
        modes = design_modes(root, design)
    except ValueError as exc:
        print(f"{design.relative_to(root).as_posix()}: {exc}", file=sys.stderr)
        return 1
    sources = {}
    owners, scenes, used_exceptions = {}, {}, set()
    for path in markdown:
        if not path.is_relative_to(root / "docs/specs") or not is_project_doc(path):
            continue
        direct = direct_spec(modes, path)
        mockup, scenes[path], used = check_spec(root, path, choices, exceptions, error, direct)
        used_exceptions.update(used)
        if mockup and direct:
            sources[path] = (mockup, scenes[path])
        elif mockup:
            if mockup not in mockups or mockup in owners:
                error(path, 1, "등록할 수 없는 시안이거나 다른 스펙과 시안이 중복됩니다.")
            owners[mockup] = path
    for key, (spec, screen, line) in exceptions.items():
        if spec not in scenes or not any(name == screen for name, _ in scenes[spec]):
            error(design, line, f"예외 대상 스펙·화면이 없습니다: {key}")
        elif (spec in sources or spec in owners.values()) and key not in used_exceptions:
            error(design, line, f"대상 화면의 디자인 선택에 예외가 없습니다: {key}")
    history = History(root)
    try:
        base = None
        try:
            base = previous_commit(design, status, history)
        except ValueError as exc:
            error(design, 1, str(exc))
        parsed = {}
        for path in mockups:
            if path not in owners:
                error(path, 1, "시안을 연결한 스펙 헤더가 없습니다.")
                continue
            expected = scenes[owners[path]]
            if base:
                # A Draft keeps mockups as adopted, so they still show the spec states of that commit.
                expected = adopted_scenes(root, path, owners[path], base, expected, history, error, notice)
            parsed[path] = check_html(root, path, expected, error)
        if design in markdown or mockups or design.with_name("README.md") in markdown:
            check_index(root, design, status, base, owners, parsed, sources, history, error, notice)
    finally:
        history.close()
    for path, line, message in sorted(notices):
        print(f"{path}:{line}: {message}")
    for path, line, message in sorted(errors):
        print(f"{path}:{line}: {message}", file=sys.stderr)
    count = f"시안 {len(mockups)}개"
    if sources:
        count += f", 원본 연결 스펙 {len(sources)}개"
    print(f"design-check: 현행 선택 {len(choices)}개, {count}, "
          f"수동 확인 {len(notices)}개, 오류 {len(errors)}개")
    return int(bool(errors))


if __name__ == "__main__":
    sys.exit(main(Path(__file__).resolve().parents[1]))
