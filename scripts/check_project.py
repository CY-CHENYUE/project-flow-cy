#!/usr/bin/env python3
"""Read-only checks for project-flow structure and local Markdown references.

Business accuracy, instruction compliance and remote access require actual reading
and execution. This helper never rewrites a project or contacts a remote service.
"""

import argparse
from collections import deque
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
from urllib.parse import unquote, urlsplit


SPEC_PATH = Path(__file__).resolve().parent.parent / "assets" / "flow-spec.json"


def outside_fences(text):
    """Return visible Markdown outside backtick and tilde fenced examples."""
    lines = []
    fence = None
    for line in text.splitlines():
        marker = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if marker:
            value = marker.group(1)
            if fence is None:
                fence = value
            elif value[0] == fence[0] and len(value) >= len(fence):
                fence = None
            continue
        if fence is None:
            lines.append(line)
    return "\n".join(lines)


def markdown_links(text, undefined=None):
    """Extract inline/image links and referenced links outside fenced code."""
    body = re.sub(r'(`+)(.*?)\1', '', outside_fences(text), flags=re.S)
    definitions = {}
    target_pattern = r'(<[^>\n]+>|(?:[^\s()\\]|\\.)+(?:\([^\n)]*\)[^\s()]*)*)'
    for match in re.finditer(r'^\s{0,3}\[([^\]]+)\]:\s*' + target_pattern, body, re.M):
        key = match.group(1).strip().casefold()
        if not key.startswith('^'):
            definitions[key] = match.group(2)
    links = [m.group(1) for m in re.finditer(r'\[[^\]\n]*\]\(\s*' + target_pattern, body)]
    # Footnote labels and adjacent markers are not reference-style links.
    # Keep the note contents so real links inside a footnote are still checked.
    references = re.sub(r'\[\^[^\]\n]+\](?!\()', '', body)
    for match in re.finditer(r'\[([^\]\n]+)\]\[([^\]\n]*)\]', references):
        key = (match.group(2) or match.group(1)).strip().casefold()
        if key in definitions:
            links.append(definitions[key])
        elif undefined is not None:
            undefined.append(key)
    for match in re.finditer(r'(?<!!)\[([^\]\n]+)\](?![\[(:])', references):
        key = match.group(1).strip().casefold()
        if key in definitions:
            links.append(definitions[key])
    return [re.sub(r'\\([() ])', r'\1', value.strip('<>')) for value in links]


def headings(text):
    text = outside_fences(text)
    result = set(re.findall(r'\bid=["\']([^"\']+)["\']', text))
    counts = {}
    for title in re.findall(r'^ {0,3}#{1,6}\s+(.+?)\s*#*$', text, re.M):
        title = re.sub(r'\[([^]]+)\]\([^)]*\)', r'\1', title)
        slug = re.sub(r'[^\w\- ]', '', title.lower()).replace(' ', '-')
        count = counts.get(slug, 0)
        counts[slug] = count + 1
        result.add(slug + (f'-{count}' if count else ''))
    return result


class TemplateBundle:
    """Map declared templates to a separate, virtual deployment namespace."""

    def __init__(self, manifest):
        self.manifest = manifest
        self.root = manifest.parent.parent
        data = json.loads(manifest.read_text(encoding='utf-8'))
        if (not isinstance(data, dict) or data.get('schema_version') != 1
                or not isinstance(data.get('templates'), list)
                or not isinstance(data.get('references'), list)):
            raise ValueError('Expected a supported flow-spec template manifest')
        self.files, self.targets, self.unbound = {}, {}, set()
        self.directories = {PurePosixPath('.')}

        def relative(value):
            if not isinstance(value, str) or not value.strip():
                raise ValueError('Template paths must be nonempty relative paths')
            parsed = urlsplit(value)
            path = PurePosixPath(value)
            if (parsed.scheme or parsed.netloc or parsed.query or parsed.fragment
                    or path.is_absolute() or '..' in path.parts or '\\' in value
                    or path == PurePosixPath('.')):
                raise ValueError(f'Invalid template path: {value}')
            return path

        def source(base, value):
            path = (self.root / base / relative(value)).resolve()
            if not path.is_relative_to(self.root):
                raise ValueError(f'Template source leaves its bundle: {value}')
            return path

        def add(target, path):
            if target in self.files:
                raise ValueError(f'Duplicate deployment target: {target}')
            self.files[target] = path
            self.directories.update(target.parents)

        for item in data['templates']:
            if not isinstance(item, dict):
                raise ValueError('Each template declaration must be an object')
            path = source('assets/templates', item.get('source'))
            if path in self.targets or path in self.unbound:
                raise ValueError(f'Duplicate template source: {item.get("source")}')
            if item.get('target') is None:
                self.unbound.add(path)
            else:
                target = relative(item['target'])
                add(target, path)
                self.targets[path] = target
        registry = relative(data.get('registry', 'flow/project.json'))
        registry_source = self.files.get(registry)
        if registry_source is None:
            raise ValueError('The deployment registry needs a declared template')
        bindings = json.loads(registry_source.read_text(encoding='utf-8'))['documents']
        rules = relative(bindings['workflow']).parent
        for name in data['references']:
            add(rules / relative(name), source('references', name))
        for item in data.get('directories', []):
            if not isinstance(item, dict):
                raise ValueError('Each directory declaration must be an object')
            path = relative(item.get('target'))
            self.directories.add(path)
            self.directories.update(path.parents)
        if self.directories.intersection(self.files):
            raise ValueError('A deployment path cannot be both a file and a directory')

    def node(self, target):
        return ('template', self.manifest, target)


def check_project(project, spec=None):
    root = Path(project).resolve()
    spec = spec or json.loads(SPEC_PATH.read_text(encoding='utf-8'))
    errors, warnings = [], []
    documents, graph, seen = {}, {}, set()
    markdown_sources = set()

    def issue(code, path, detail):
        errors.append({'code': code, 'path': str(path), 'detail': detail})

    bundles = {}

    def document_node(path):
        # Only manifest-declared sources get a virtual deployment context.
        # Unrelated files under a templates directory remain normal documents.
        for parent in path.parents:
            if parent.name != 'templates' or parent.parent.name != 'assets':
                continue
            manifest = parent.parent / 'flow-spec.json'
            if not manifest.is_relative_to(root) or not manifest.is_file():
                continue
            if manifest not in bundles:
                try:
                    bundles[manifest] = TemplateBundle(manifest)
                except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
                    bundles[manifest] = None
                    issue('invalid_template_manifest', manifest.relative_to(root), str(exc))
            bundle = bundles[manifest]
            if bundle and path in bundle.targets:
                return bundle.node(bundle.targets[path])
            break
        return path

    def local(value, label, directory=False):
        if not isinstance(value, str) or not value.strip():
            issue('missing_path', label, 'A nonempty document path is required')
            return None
        try:
            parsed = urlsplit(value)
        except ValueError as exc:
            issue('invalid_path', label, str(exc))
            return None
        if parsed.scheme in ('http', 'https'):
            warnings.append({'code': 'remote_unverified', 'path': value,
                             'detail': 'Read the remote source and verify access and status separately'})
            return None
        if parsed.scheme or Path(unquote(parsed.path)).is_absolute():
            issue('nonportable_path', label, value)
            return None
        try:
            path = (root / unquote(parsed.path)).resolve()
        except (OSError, RuntimeError) as exc:
            issue('invalid_path', label, str(exc))
            return None
        if not path.is_relative_to(root):
            issue('outside_project', label, value)
            return None
        if path.exists() and directory and not path.is_dir():
            issue('not_directory', value, 'The declared location must be a directory')
            return None
        if not path.exists() or (not directory and not path.is_file()):
            issue('missing_document', value, 'Declared source does not exist as a readable file')
            return None
        if path.is_file():
            try:
                if not path.read_bytes().strip():
                    issue('empty_document', value, 'An empty file is not project material')
            except OSError as exc:
                issue('unreadable_document', value, str(exc))
                return None
        return path

    registry_names = [spec.get('registry', 'flow/project.json'),
                      spec.get('legacy_registry', 'flow/接入.json')]
    existing = [name for name in registry_names if (root / name).exists()]
    registry_label = existing[0] if existing else registry_names[0]
    if len(existing) > 1:
        issue('duplicate_registry', 'flow', 'Keep one current project-flow registry')
    if registry_label != registry_names[0]:
        warnings.append({'code': 'legacy_registry', 'path': registry_label,
                         'detail': 'Existing registry retained; migrate only with its references'})
    registry_path = root / registry_label
    try:
        registry = json.loads(registry_path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        return {'ok': False, 'errors': [{'code': 'invalid_registry', 'path': registry_label,
                                        'detail': str(exc)}], 'warnings': [], 'checked_markdown': 0}
    if not isinstance(registry, dict):
        return {'ok': False, 'errors': [{'code': 'invalid_registry', 'path': registry_label,
                                        'detail': 'Expected a JSON object'}], 'warnings': [], 'checked_markdown': 0}
    if registry.get('schema_version') != spec['schema_version']:
        issue('schema_version', registry_label, 'Unsupported registry schema')
    if registry.get('flow_version') != spec['flow_version']:
        warnings.append({'code': 'flow_version', 'path': registry_label,
                         'detail': 'Review the source differences before claiming an upgrade'})
    bindings = registry.get('documents', {})
    if not isinstance(bindings, dict):
        issue('invalid_documents', registry_label, 'documents must be an object')
        bindings = {}
    for role in spec['required_roles']:
        if not bindings.get(role):
            issue('missing_role', role, 'A required role has no source')
    for role, value in bindings.items():
        if value is not None:
            path = local(value, role, directory=(role in ('tasks', 'content', 'project_skills')))
            if role == 'content' and path != (root / 'content').resolve():
                issue('content_root', value, 'Project content must use the root content directory')
            if path:
                documents[role] = path

    skill_source = documents.get('project_skills')
    if bindings.get('project_skills') and not skill_source:
        issue('project_skills_source', registry_label, 'Project skills need a local directory inside the project')
    source_skills = {}
    if skill_source:
        try:
            children = sorted(skill_source.iterdir())
        except OSError as exc:
            issue('unreadable_skills', skill_source.relative_to(root), str(exc))
            children = []
        for child in children:
            if child.name.startswith('.') or (child.is_file() and not child.is_symlink()):
                continue
            folder = local(str(child.relative_to(root)), 'project skill', directory=True)
            if folder:
                entry = local(str(child.relative_to(root) / 'SKILL.md'), f'skill {child.name}')
                if entry:
                    source_skills[child.name] = folder
                    documents[f'skill:{child.name}'] = entry

    skill_entries = registry.get('skill_entries', [])
    if not isinstance(skill_entries, list):
        issue('invalid_skill_entries', registry_label, 'skill_entries must be an array')
        skill_entries = []
    entry_ids = set()

    def skill_snapshot(folder):
        """Compare managed copies without running code or following external links."""
        snapshot = {}
        for item in sorted(folder.rglob('*')):
            resolved = item.resolve(strict=True)
            if not resolved.is_relative_to(root):
                raise ValueError(f'Skill resource leaves the project: {item.relative_to(root)}')
            if item.is_symlink():
                snapshot[str(item.relative_to(folder))] = ('link', str(item.readlink()))
            elif item.is_file():
                snapshot[str(item.relative_to(folder))] = ('file', item.read_bytes(), item.stat().st_mode & 0o111)
        return snapshot

    for item in skill_entries:
        if (not isinstance(item, dict) or not isinstance(item.get('client'), str)
                or not item['client'].strip() or not isinstance(item.get('path'), str)
                or item.get('mode') not in ('native', 'directory-link', 'skill-links', 'managed-copy')):
            issue('invalid_skill_entry', registry_label, 'Each entry needs client, path and a supported mode')
            continue
        value, mode = item['path'], item['mode']
        identity = (item['client'], value.rstrip('/'))
        if identity in entry_ids:
            issue('duplicate_skill_entry', value, 'Client entries must be unique')
        entry_ids.add(identity)
        entry = local(value, f"{item['client']} skill entry", directory=True)
        if entry and skill_source:
            entry_relative = unquote(urlsplit(value).path)
            raw_entry = root / entry_relative
            if mode in ('native', 'directory-link'):
                if entry != skill_source or (mode == 'directory-link' and not raw_entry.is_symlink()):
                    issue('skill_entry_target', value, 'The entry must point to the declared skill source')
                if 'skills' in item:
                    issue('invalid_skill_selection', value, 'Whole-directory entries cannot select a subset')
            else:
                if raw_entry.is_symlink() or entry == skill_source:
                    issue('skill_entry_mode', value, 'Per-skill entries and copies need a separate real directory')
                selected = item.get('skills', list(source_skills))
                if (not isinstance(selected, list) or not all(isinstance(name, str) for name in selected)
                        or len(selected) != len(set(selected))):
                    issue('invalid_skill_selection', value, 'skills must be a unique array of source directory names')
                    selected = []
                for name in selected:
                    source = source_skills.get(name)
                    if source is None:
                        issue('unknown_skill', value, f'No valid source skill named {name}')
                        continue
                    target_value = str(Path(entry_relative) / name)
                    target = local(target_value, f'client skill {name}', directory=True)
                    if not target:
                        continue
                    if mode == 'skill-links':
                        if not (root / target_value).is_symlink() or target != source:
                            issue('skill_entry_target', target_value, 'Skill link must point to its unique source')
                    else:
                        try:
                            if (root / target_value).is_symlink() or skill_snapshot(source) != skill_snapshot(target):
                                issue('stale_skill_copy', target_value, 'Synchronize the managed copy from its source')
                        except (OSError, RuntimeError, ValueError) as exc:
                            issue('invalid_skill_copy', target_value, str(exc))
        discovery = item.get('discovery', 'pending')
        if discovery not in ('pending', 'verified', 'blocked'):
            issue('invalid_skill_discovery', value, 'Use pending, verified or blocked')
        elif discovery == 'verified':
            if not item.get('evidence'):
                issue('missing_skill_evidence', value, 'Verified discovery needs a real evidence record')
            else:
                evidence = local(item['evidence'], f"{item['client']} discovery evidence")
                if evidence:
                    documents[f'skill-evidence:{item["client"]}:{value}'] = evidence
        elif discovery == 'blocked' or source_skills:
            warnings.append({'code': 'skill_discovery_unverified', 'path': value,
                             'detail': f'{item["client"]}: {discovery}; check actual client discovery and invocation'})

    root_entry = local('AGENTS.md', 'root index')
    if root_entry:
        documents['root_entry'] = root_entry

    def shared_entry(entry):
        companion = entry.parent / 'CLAUDE.md'
        try:
            if not companion.is_file() or companion.read_bytes() != entry.read_bytes():
                issue('shared_entry', companion.relative_to(root), 'CLAUDE.md must share the AGENTS content')
            elif not companion.is_symlink():
                warnings.append({'code': 'copied_entry', 'path': str(companion.relative_to(root)),
                                 'detail': 'Keep the fallback copy synchronized'})
        except OSError as exc:
            issue('shared_entry', companion.relative_to(root), str(exc))

    if root_entry:
        shared_entry(root_entry)
    modules = registry.get('modules', [])
    if not isinstance(modules, list):
        issue('invalid_modules', registry_label, 'modules must be an array')
        modules = []
    ids, module_paths = set(), set()
    for item in modules:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not item['id'].strip():
            issue('invalid_module', registry_label, 'Each module needs an id and document')
            continue
        identifier = item['id']
        if identifier in ids:
            issue('duplicate_module_id', identifier, 'Module ids must be unique')
        ids.add(identifier)
        path = local(item.get('document'), f'module {identifier}')
        if path:
            if path.name.upper() in ('AGENTS.MD', 'CLAUDE.MD') or path in module_paths:
                issue('module_not_independent', item['document'], 'Each module needs its own description')
            module_paths.add(path)
            documents[f'module:{identifier}'] = path
        if item.get('entry'):
            entry = local(item['entry'], f'module index {identifier}')
            if entry:
                documents[f'entry:{identifier}'] = entry
                shared_entry(entry)

    queue = deque(document_node(path) for path in documents.values()
                  if path.is_file() and path.suffix.lower() == '.md')
    while queue:
        node = queue.popleft()
        if node in seen:
            continue
        seen.add(node)
        bundle = bundles[node[1]] if isinstance(node, tuple) else None
        path = bundle.files[node[2]] if bundle else node
        markdown_sources.add(path)
        try:
            text = path.read_text(encoding='utf-8')
        except (OSError, UnicodeError) as exc:
            issue('unreadable_markdown', path.relative_to(root), str(exc))
            continue
        graph[node] = set()
        undefined = []
        for target in markdown_links(text, undefined):
            if (re.search(r'\b[A-Z][A-Z0-9_]*_PATH\b', target)
                    and any(value and path in value.unbound for value in bundles.values())):
                warnings.append({'code': 'template_binding_required', 'path': str(path.relative_to(root)),
                                 'detail': f'Bind the module destination and placeholder before deployment: {target}'})
                continue
            try:
                parsed = urlsplit(target)
            except ValueError as exc:
                issue('invalid_link', path.relative_to(root), str(exc))
                continue
            if parsed.scheme or parsed.netloc:
                continue
            if bundle:
                value = unquote(parsed.path)
                target_path = PurePosixPath(posixpath.normpath(str(node[2].parent / value))) if value else node[2]
                if target_path.is_absolute() or '..' in target_path.parts:
                    issue('template_path_escape', path.relative_to(root), target)
                    continue
                dest_node = bundle.node(target_path)
                if target_path in bundle.directories:
                    graph[node].add(dest_node)
                    continue
                dest = bundle.files.get(target_path)
                if dest is None or not dest.is_file():
                    issue('broken_link', path.relative_to(root), target)
                    continue
            else:
                try:
                    dest = (path.parent / unquote(parsed.path)).resolve() if parsed.path else path
                except (OSError, RuntimeError) as exc:
                    issue('invalid_link', path.relative_to(root), str(exc))
                    continue
                if not dest.is_relative_to(root):
                    warnings.append({'code': 'outside_reference', 'path': str(path.relative_to(root)),
                                     'detail': target})
                    continue
                if not dest.exists():
                    issue('broken_link', path.relative_to(root), target)
                    continue
                dest_node = document_node(dest) if dest.is_file() and dest.suffix.lower() == '.md' else dest
            graph[node].add(dest_node)
            if dest.is_file() and dest.suffix.lower() == '.md':
                if parsed.fragment:
                    try:
                        anchors = headings(dest.read_text(encoding='utf-8'))
                    except (OSError, UnicodeError) as exc:
                        issue('unreadable_markdown', dest.relative_to(root), str(exc))
                        continue
                    if unquote(parsed.fragment) not in anchors:
                        issue('broken_anchor', path.relative_to(root), target)
                queue.append(dest_node)
        for reference in undefined:
            issue('undefined_reference', path.relative_to(root), reference)

    def reachable(start):
        visited, todo = set(), [start] if start else []
        while todo:
            node = todo.pop()
            if node in visited:
                continue
            visited.add(node)
            todo.extend(graph.get(node, ()))
        return visited

    routes = reachable(root_entry)
    for role in spec['required_roles']:
        path = documents.get(role)
        if path and path not in routes:
            issue('unindexed_role', role, 'Source is not reachable from the root index')
    architecture = documents.get('architecture')
    if architecture:
        module_routes = reachable(architecture)
        for path in module_paths:
            if path not in module_routes:
                issue('unindexed_module', path.relative_to(root), 'Module is not reachable from the architecture')
    unresolved = registry.get('unresolved', [])
    if unresolved:
        warnings.append({'code': 'unresolved', 'path': registry_label, 'detail': unresolved})
    return {'ok': not errors, 'errors': errors, 'warnings': warnings, 'checked_markdown': len(markdown_sources),
            'checked_templates': sum(isinstance(node, tuple) for node in seen),
            'limits': 'Structure and local links only; declared templates use a virtual deployment context. '
                      'Verify content, remote access, client skill discovery and actual execution separately'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', type=Path)
    args = parser.parse_args()
    result = check_project(args.project)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
