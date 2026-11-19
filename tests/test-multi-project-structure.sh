#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
python3 - "$ROOT" <<'PY'
import ast
import json
from pathlib import Path
import sys
root=Path(sys.argv[1])
spec=json.loads((root/'assets/flow-spec.json').read_text())
assert spec['schema_version']==1
assert spec['flow_version']
assert len(spec['references'])==len(set(spec['references']))
assert set(spec['references'])=={p.name for p in (root/'references').glob('*.md')}
for name in spec.get('tools', []):
    assert (root/name).is_file(),name
for name in spec['references']:
    assert (root/'references'/name).is_file(),name
sources=[]
directories=[]
for item in spec.get('directories', []):
    target=item['target']
    assert not Path(target).is_absolute() and '..' not in Path(target).parts,target
    assert all(part.isascii() for part in Path(target).parts),target
    directories.append(target.rstrip('/'))
assert len(directories)==len(set(directories))
for item in spec['templates']:
    name=item['source']
    assert not Path(name).is_absolute() and '..' not in Path(name).parts,name
    assert (root/'assets/templates'/name).is_file(),name
    assert all(part.isascii() for part in Path(name).parts[:-1]),name
    sources.append(name)
assert len(sources)==len(set(sources))
actual={p.relative_to(root/'assets/templates').as_posix()
        for p in (root/'assets/templates').rglob('*') if p.is_file()}
assert set(sources)==actual,(set(sources)^actual)
record=json.loads((root/'assets/templates/flow/project.json').read_text())
assert record['schema_version']==spec['schema_version']
assert record['flow_version']==spec['flow_version']
for role in spec['required_roles']:
    target=record['documents'][role]
    if target.rstrip('/') in directories:
        continue  # Empty containers are created during setup, not filled with template files.
    if target.startswith('flow/rules/'):
        path=root/'references'/Path(target).name
    else:
        path=root/'assets/templates'/target
    assert path.exists(),(role,path)
active_targets={item['target'] for item in spec['templates'] if item['target']}
retired_targets={item['target'] for item in spec.get('retired_templates', [])}
assert not active_targets.intersection(retired_targets),'Retired resources cannot be installed by default'
for target in retired_targets:
    assert not (root/'assets/templates'/target).exists(),target
assert not (root/'assets/templates/.hooks').exists(),'No default Hook directory'
assert 'hook机制.md' not in spec['references'],'Retired Hook reference must not be deployed'
evals=json.loads((root/'evals/evals.json').read_text())
assert evals['skill_name']=='project-flow-cy'
ids=[]
for case in evals['evals']:
    ids.append(case['id'])
    for key in ('prompt','expected_output'):
        assert isinstance(case[key],str) and case[key].strip()
    assert case['expectations'] and all(isinstance(x,str) and x.strip() for x in case['expectations'])
assert len(ids)==len(set(ids))
ast.parse((root/'scripts/check_project.py').read_text())
print(f'PASS: bundle inventory, registry, document-driven finish and {len(ids)} behavior case definitions')
PY
