import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SKILL = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('project_check', SKILL / 'scripts/check_project.py')
checker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checker)


class ProjectChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copytree(SKILL / 'assets/templates', self.root, dirs_exist_ok=True)
        shutil.copytree(SKILL / 'references', self.root / 'flow/rules')
        (self.root / 'content').mkdir()
        (self.root / '.agents/skills').mkdir(parents=True)
        (self.root / 'CLAUDE.md').symlink_to('AGENTS.md')
        self.registry = json.loads((self.root / 'flow/project.json').read_text())
        self.registry['modules'] = [{'id': 'billing', 'document': 'docs/modules/计费.md'}]
        (self.root / 'docs/modules/计费.md').write_text('# 计费\n\n保存、恢复和错误路径；验证入口在项目测试。\n')
        with (self.root / 'docs/项目架构.md').open('a') as f:
            f.write('\n[计费模块](modules/计费.md)\n')
        self.save()

    def save(self):
        (self.root / 'flow/project.json').write_text(json.dumps(self.registry, ensure_ascii=False))

    def result(self):
        return checker.check_project(self.root)

    def codes(self):
        return {x['code'] for x in self.result()['errors']}

    def add_skill(self, name='report-export'):
        folder = self.root / '.agents/skills' / name
        folder.mkdir()
        (folder / 'SKILL.md').write_text(
            f'---\nname: {name}\ndescription: Export this project report.\n---\n\nUse the project report source.\n')
        return folder

    def add_skill_entry(self, mode, **extra):
        entry = {'client': 'claude-code', 'path': '.claude/skills/', 'mode': mode, 'discovery': 'pending'}
        entry.update(extra)
        self.registry['skill_entries'] = [entry]
        self.save()

    def add_template_bundle(self):
        bundle = self.root / 'tools/project-flow'
        shutil.copytree(SKILL / 'assets', bundle / 'assets')
        shutil.copytree(SKILL / 'references', bundle / 'references')
        index = self.root / 'AGENTS.md'
        index.write_text(index.read_text() + '\n[Scaffold source](tools/project-flow/assets/templates/AGENTS.md)\n')
        return bundle

    def test_project_skills_container_can_be_empty(self):
        self.assertEqual(list((self.root / '.agents/skills').iterdir()), [])
        self.assertTrue(self.result()['ok'], self.result()['errors'])

    def test_skill_source_must_be_local_indexed_and_a_directory(self):
        folder = self.root / '.agents/skills'
        folder.rmdir()
        folder.write_text('keep existing content')
        self.assertIn('not_directory', self.codes())
        self.assertEqual(folder.read_text(), 'keep existing content')
        folder.unlink()
        folder.mkdir()
        index = self.root / 'AGENTS.md'
        index.write_text(index.read_text().replace('(.agents/skills/)', '项目技能来源'))
        self.assertIn('unindexed_role', self.codes())
        self.registry['documents']['project_skills'] = 'https://example.invalid/skills'
        self.save()
        self.assertIn('project_skills_source', self.codes())

    def test_whole_directory_link_includes_new_skills_and_is_not_runtime_proof(self):
        (self.root / '.claude').mkdir()
        (self.root / '.claude/skills').symlink_to('../.agents/skills')
        self.add_skill_entry('directory-link')
        self.add_skill()
        self.add_skill('data-check')
        result = self.result()
        self.assertTrue(result['ok'], result['errors'])
        self.assertIn('skill_discovery_unverified', {x['code'] for x in result['warnings']})
        self.assertTrue((self.root / '.claude/skills/data-check/SKILL.md').is_file())

    def test_native_client_uses_the_declared_source_without_extra_links(self):
        self.add_skill()
        self.add_skill_entry('native', client='codex', path='.agents/skills/')
        self.assertTrue(self.result()['ok'], self.result()['errors'])
        self.assertFalse((self.root / '.claude/skills').exists())

    def test_wrong_directory_target_and_misdeclared_real_directory_are_detected(self):
        folder = self.root / '.claude/skills'
        folder.parent.mkdir()
        folder.symlink_to('../content')
        self.add_skill_entry('directory-link')
        self.assertIn('skill_entry_target', self.codes())
        folder.unlink()
        folder.mkdir()
        (folder / 'personal-note.txt').write_text('preserve this')
        self.assertIn('skill_entry_target', self.codes())
        self.assertEqual((folder / 'personal-note.txt').read_text(), 'preserve this')

    def test_dangling_and_cyclic_skill_directory_links_are_reported(self):
        folder = self.root / '.claude/skills'
        folder.parent.mkdir()
        folder.symlink_to('../missing-skills')
        self.add_skill_entry('directory-link')
        self.assertIn('missing_document', self.codes())
        folder.unlink()
        folder.symlink_to('skills')
        self.assertIn('invalid_path', self.codes())

    def test_skill_source_and_individual_skills_cannot_escape_the_project(self):
        with tempfile.TemporaryDirectory() as external:
            folder = self.root / '.agents/skills'
            folder.rmdir()
            folder.symlink_to(external)
            self.assertIn('outside_project', self.codes())
            folder.unlink()
            folder.mkdir()
            (folder / 'external-skill').symlink_to(external)
            self.assertIn('outside_project', self.codes())

    def test_per_skill_subset_preserves_unshared_client_skills(self):
        self.add_skill()
        self.add_skill('data-check')
        folder = self.root / '.claude/skills'
        folder.parent.mkdir()
        folder.mkdir()
        (folder / 'report-export').symlink_to('../../.agents/skills/report-export')
        own = folder / 'client-only'
        own.mkdir()
        (own / 'SKILL.md').write_text('Existing client-specific skill.\n')
        self.add_skill_entry('skill-links', skills=['report-export'])
        result = self.result()
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual((own / 'SKILL.md').read_text(), 'Existing client-specific skill.\n')
        self.assertFalse((folder / 'data-check').exists())
        (folder / 'report-export').unlink()
        (folder / 'report-export').symlink_to('../../.agents/skills/data-check')
        self.assertIn('skill_entry_target', self.codes())

    def test_declared_skills_need_readable_entry_and_references(self):
        folder = self.add_skill()
        (folder / 'SKILL.md').write_text('# Export\n\n[Guide](references/missing.md)\n')
        self.assertIn('broken_link', self.codes())
        (folder / 'SKILL.md').unlink()
        self.assertIn('missing_document', self.codes())

    def test_managed_copy_drift_is_detected_without_overwriting_it(self):
        source = self.add_skill()
        (source / 'export.py').write_text('print("export")\n')
        target = self.root / '.claude/skills/report-export'
        shutil.copytree(source, target)
        self.add_skill_entry('managed-copy')
        self.assertTrue(self.result()['ok'], self.result()['errors'])
        (target / 'export.py').write_text('local edit\n')
        self.assertIn('stale_skill_copy', self.codes())
        self.assertEqual((target / 'export.py').read_text(), 'local edit\n')

    def test_discovery_status_requires_evidence_but_checker_does_not_run_it(self):
        self.add_skill()
        self.add_skill_entry('native', client='codex', path='.agents/skills/', discovery='verified')
        self.assertIn('missing_skill_evidence', self.codes())
        evidence = self.root / 'flow/tasks/skill-discovery.md'
        evidence.write_text('# Discovery record\n\nUser supplied client evidence; not executed by checker.\n')
        self.registry['skill_entries'][0]['evidence'] = 'flow/tasks/skill-discovery.md'
        self.save()
        result = self.result()
        self.assertTrue(result['ok'], result['errors'])
        self.assertNotIn('skill_discovery_unverified', {x['code'] for x in result['warnings']})

    def test_existing_local_skill_source_can_be_registered_without_moving_it(self):
        source = self.root / '.agents/skills'
        target = self.root / 'project-tools/skills'
        target.parent.mkdir()
        source.rename(target)
        self.registry['documents']['project_skills'] = 'project-tools/skills/'
        index = self.root / 'AGENTS.md'
        index.write_text(index.read_text().replace('(.agents/skills/)', '(project-tools/skills/)'))
        self.save()
        self.assertTrue(self.result()['ok'], self.result()['errors'])

    def test_malformed_skill_entries_are_reported(self):
        self.registry['skill_entries'] = 'not-an-array'
        self.save()
        self.assertIn('invalid_skill_entries', self.codes())
        self.registry['skill_entries'] = [{'client': 'claude-code', 'path': '.claude/skills/', 'mode': 'unknown'}]
        self.save()
        self.assertIn('invalid_skill_entry', self.codes())

    def test_new_project_templates_have_reachable_sources(self):
        result = self.result()
        self.assertTrue(result['ok'], result['errors'])
        self.assertGreater(result['checked_markdown'], 8)
        self.assertIn('content', result['limits'])

    def test_new_project_uses_document_finish_without_client_hook_configuration(self):
        for name in ('.hooks', '.codex', '.claude'):
            self.assertFalse((self.root / name).exists(), name)
        index = (self.root / 'AGENTS.md').read_text()
        self.assertIn('flow/rules/工作流程.md#收尾与交接', checker.markdown_links(index))
        self.assertTrue(self.result()['ok'], self.result()['errors'])

    def test_existing_custom_hook_configuration_is_preserved(self):
        fixtures = {
            '.codex/hooks.json': {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'project-notify'}]}]},
                                 'project_custom': {'keep': True}},
            '.claude/settings.json': {'hooks': {'PreToolUse': [{'hooks': [{'type': 'command', 'command': 'business-check'}]}]},
                                      'permissions': {'allow': ['Read']}},
        }
        for name, content in fixtures.items():
            path = self.root / name
            path.parent.mkdir()
            path.write_text(json.dumps(content))
        before = {name: (self.root / name).read_bytes() for name in fixtures}
        result = self.result()
        self.assertTrue(result['ok'], result['errors'])
        self.assertEqual(before, {name: (self.root / name).read_bytes() for name in fixtures})

    def test_missing_module_is_detected(self):
        (self.root / 'docs/modules/计费.md').unlink()
        self.assertIn('missing_document', self.codes())
        self.assertIn('broken_link', self.codes())

    def test_module_cannot_be_replaced_by_an_index(self):
        self.registry['modules'][0]['document'] = 'AGENTS.md'
        self.save()
        self.assertIn('module_not_independent', self.codes())

    def test_two_modules_cannot_share_one_document(self):
        self.registry['modules'].append({'id': 'orders', 'document': 'docs/modules/计费.md'})
        self.save()
        self.assertIn('module_not_independent', self.codes())

    def test_architecture_must_link_the_module(self):
        path = self.root / 'docs/项目架构.md'
        path.write_text(path.read_text().replace('[计费模块](modules/计费.md)', '计费模块'))
        self.assertIn('unindexed_module', self.codes())

    def test_existing_requirement_is_reused_at_its_real_path(self):
        old = self.root / 'docs/需求说明.md'
        new = self.root / 'specs/product brief.md'
        new.parent.mkdir()
        new.write_text('# Current requirements\n\nAgreed billing needs.\n')
        old.unlink()
        self.registry['documents']['requirements'] = 'specs/product brief.md'
        for path in (self.root / 'AGENTS.md', self.root / 'flow/charter.md', self.root / 'docs/项目架构.md',
                     self.root / 'docs/README.md', self.root / 'docs/设计系统.md'):
            text = path.read_text()
            if path.parent == self.root:
                text = text.replace('(docs/需求说明.md)', '(<specs/product brief.md>)')
            else:
                text = text.replace('(../docs/需求说明.md)', '(<../specs/product brief.md>)')
                text = text.replace('(需求说明.md)', '(<../specs/product brief.md>)')
            path.write_text(text)
        self.save()
        self.assertTrue(self.result()['ok'], self.result()['errors'])

    def test_module_rename_requires_all_affected_pointers(self):
        old = self.root / 'docs/modules/计费.md'
        new = self.root / 'docs/modules/支付.md'
        old.rename(new)
        self.registry['modules'][0]['document'] = 'docs/modules/支付.md'
        self.save()
        self.assertIn('broken_link', self.codes())
        path = self.root / 'docs/项目架构.md'
        path.write_text(path.read_text().replace('modules/计费.md', 'modules/支付.md'))
        self.assertTrue(self.result()['ok'], self.result()['errors'])

    def test_unindexed_required_material_is_detected(self):
        path = self.root / 'docs/README.md'
        path.write_text('\n'.join(x for x in path.read_text().splitlines() if '经验总结' not in x))
        # The problem log is also a valid route to the current lessons; remove
        # that route to simulate an actual orphan rather than an alternate index.
        log = self.root / 'flow/踩坑记录.md'
        log.write_text('# 问题历史\n')
        self.assertIn('unindexed_role', self.codes())

    def test_optional_noncode_and_nondesign_materials_can_be_omitted(self):
        for name in ('docs/代码规范.md', 'docs/设计系统.md', 'DESIGN.md'):
            (self.root / name).unlink()
        p = self.root / 'docs/README.md'
        p.write_text('\n'.join(x for x in p.read_text().splitlines()
                               if '代码规范' not in x and '设计系统' not in x))
        self.registry['not_applicable'] = {'code_standards': '调研项目', 'design': '无设计工作'}
        self.save()
        self.assertTrue(self.result()['ok'], self.result()['errors'])

    def test_local_entry_resolves_from_its_own_directory(self):
        sub = self.root / 'content/apps/api'
        sub.mkdir(parents=True)
        text = (SKILL / 'assets/templates/MODULE_AGENTS.md').read_text()
        for old, new in {'<ROOT_FLOW_PATH>': '../../../flow', '<ROOT_AGENTS_PATH>': '../../../AGENTS.md',
                         '<ROOT_DOCS_PATH>': '../../../docs',
                         '<MODULE_DOC_PATH>': '../../../docs/modules/计费.md'}.items():
            text = text.replace(old, new)
        (sub / 'AGENTS.md').write_text(text)
        (sub / 'CLAUDE.md').symlink_to('AGENTS.md')
        self.registry['modules'][0]['entry'] = 'content/apps/api/AGENTS.md'
        self.save()
        self.assertTrue(self.result()['ok'], self.result()['errors'])
        (sub / 'AGENTS.md').write_text(text.replace('../../../docs/modules/计费.md', '../../docs/modules/计费.md'))
        self.assertIn('broken_link', self.codes())

    def test_content_directory_can_be_empty_without_business_scaffolding(self):
        self.assertEqual(list((self.root / 'content').iterdir()), [])
        self.assertTrue(self.result()['ok'], self.result()['errors'])

    def test_content_is_required_and_must_be_a_directory(self):
        p = self.root / 'content'
        p.rmdir()
        self.assertIn('missing_document', self.codes())
        p.write_text('existing file, do not overwrite')
        self.assertIn('not_directory', self.codes())
        self.assertEqual(p.read_text(), 'existing file, do not overwrite')

    def test_content_must_be_registered_and_reachable_from_an_index(self):
        del self.registry['documents']['content']
        self.save()
        self.assertIn('missing_role', self.codes())
        self.registry['documents']['content'] = 'content/'
        self.save()
        for name in ('AGENTS.md', 'docs/README.md', 'flow/charter.md'):
            p = self.root / name
            p.write_text('\n'.join(line for line in p.read_text().splitlines() if '(content/)' not in line
                                   and '(../content/)' not in line))
        self.assertIn('unindexed_role', self.codes())

    def test_content_location_cannot_be_replaced_by_another_directory(self):
        self.registry['documents']['content'] = 'docs/'
        self.save()
        self.assertIn('content_root', self.codes())

    def test_existing_noncode_content_with_arbitrary_layout_is_preserved(self):
        sources = self.root / 'content/课程素材/第一课'
        sources.mkdir(parents=True)
        (sources / '正文.md').write_text('# 第一课\n\n已确认课程正文。\n')
        (sources / '配图.bin').write_bytes(bytes(range(256)))
        (self.root / 'content/成品').mkdir()
        (self.root / 'content/成品/第一课.pdf').write_bytes(b'exported content')
        before = {p.relative_to(self.root / 'content').as_posix(): p.read_bytes()
                  for p in (self.root / 'content').rglob('*') if p.is_file()}
        self.assertTrue(self.result()['ok'], self.result()['errors'])
        after = {p.relative_to(self.root / 'content').as_posix(): p.read_bytes()
                 for p in (self.root / 'content').rglob('*') if p.is_file()}
        self.assertEqual(before, after)

    def test_legacy_registry_and_chinese_rule_directory_remain_supported(self):
        (self.root / 'flow/project.json').rename(self.root / 'flow/接入.json')
        (self.root / 'flow/rules').rename(self.root / 'flow/规范')
        for p in self.root.rglob('*.md'):
            p.write_text(p.read_text().replace('rules/', '规范/'))
        for role in ('workflow', 'maintenance'):
            self.registry['documents'][role] = self.registry['documents'][role].replace('rules/', '规范/')
        self.registry['project_custom'] = {'approval': '保留既有审批'}
        legacy = self.root / 'flow/接入.json'
        legacy.write_text(json.dumps(self.registry, ensure_ascii=False))
        before = legacy.read_bytes()
        result = self.result()
        self.assertTrue(result['ok'], result['errors'])
        self.assertIn('legacy_registry', {x['code'] for x in result['warnings']})
        self.assertEqual(before, legacy.read_bytes())
        (self.root / 'flow/project.json').write_bytes(before)
        self.assertIn('duplicate_registry', self.codes())

    def test_copy_fallback_must_match(self):
        p = self.root / 'CLAUDE.md'
        p.unlink()
        p.write_text('stale rules')
        self.assertIn('shared_entry', self.codes())
        p.write_bytes((self.root / 'AGENTS.md').read_bytes())
        self.assertTrue(self.result()['ok'])
        self.assertIn('copied_entry', {x['code'] for x in self.result()['warnings']})

    def test_required_document_cannot_escape_the_project(self):
        self.registry['documents']['requirements'] = '../other/requirements.md'
        self.save()
        self.assertIn('outside_project', self.codes())

    def test_remote_source_is_not_claimed_verified(self):
        self.registry['documents']['requirements'] = 'https://example.invalid/requirements'
        self.save()
        self.assertIn('remote_unverified', {x['code'] for x in self.result()['warnings']})

    def test_bad_section_link_is_detected(self):
        p = self.root / 'AGENTS.md'
        p.write_text(p.read_text() + '\n[Missing section](docs/项目架构.md#not-present)\n')
        self.assertIn('broken_anchor', self.codes())

    def test_links_in_fenced_examples_are_not_live_references(self):
        p = self.root / 'AGENTS.md'
        p.write_text(p.read_text() + '\n```md\n[example](not-real.md)\n```\n')
        self.assertTrue(self.result()['ok'], self.result()['errors'])

    def test_reference_style_index_is_followed(self):
        p = self.root / 'AGENTS.md'
        p.write_text(p.read_text() + '\n[Guide][guide]\n\n[guide]: docs/missing-guide.md\n')
        self.assertIn('broken_link', self.codes())

    def test_footnotes_are_not_file_links_but_their_contents_are_checked(self):
        p = self.root / 'AGENTS.md'
        p.write_text(p.read_text() + '\nNotes[^1][^2].\n\n'
                     '[^1]: Author. [Existing](docs/需求说明.md).\n'
                     '[^2]: Other author. [Architecture][architecture-note].\n'
                     '[architecture-note]: docs/项目架构.md\n')
        self.assertTrue(self.result()['ok'], self.result()['errors'])
        p.write_text(p.read_text() + '\n[^3]: [Missing evidence](docs/no-evidence.md)\n')
        result = self.result()
        self.assertEqual([x['detail'] for x in result['errors']], ['docs/no-evidence.md'])

    def test_declared_templates_use_deployment_paths_without_creating_directories(self):
        bundle = self.add_template_bundle()
        self.assertFalse((bundle / 'assets/templates/content').exists())
        self.assertFalse((bundle / 'assets/templates/flow/rules').exists())
        result = self.result()
        self.assertTrue(result['ok'], result['errors'])
        self.assertGreater(result['checked_templates'], 5)
        self.assertFalse((bundle / 'assets/templates/content').exists())

    def test_template_typos_and_bad_anchors_are_still_detected(self):
        bundle = self.add_template_bundle()
        p = bundle / 'assets/templates/AGENTS.md'
        p.write_text(p.read_text() + '\n[Typo](flow/rules/not-a-rule.md)\n'
                     '[Bad section](flow/rules/工作流程.md#not-a-section)\n')
        errors = self.result()['errors']
        self.assertIn('broken_link', {x['code'] for x in errors})
        self.assertIn('broken_anchor', {x['code'] for x in errors})
        self.assertTrue(all(x['path'].startswith('tools/project-flow/') for x in errors))

    def test_missing_declared_template_and_reference_sources_are_reported(self):
        bundle = self.add_template_bundle()
        (bundle / 'assets/templates/docs/需求说明.md').unlink()
        (bundle / 'references/工作流程.md').unlink()
        errors = self.result()['errors']
        self.assertIn('broken_link', {x['code'] for x in errors})
        self.assertTrue(any('需求说明.md' in x['detail'] for x in errors))
        self.assertTrue(any('工作流程.md' in x['detail'] for x in errors))

    def test_template_links_cannot_satisfy_actual_project_index_requirements(self):
        self.add_template_bundle()
        for name in ('AGENTS.md', 'docs/README.md', 'flow/charter.md'):
            p = self.root / name
            p.write_text('\n'.join(line for line in p.read_text().splitlines()
                                   if '(content/)' not in line and '(../content/)' not in line))
        self.assertIn('unindexed_role', self.codes())

    def test_undeclared_template_files_get_normal_link_checks(self):
        bundle = self.add_template_bundle()
        p = bundle / 'assets/templates/unlisted.md'
        p.write_text('# Not in manifest\n\n[Missing](no-file.md)\n')
        index = self.root / 'AGENTS.md'
        index.write_text(index.read_text() + '\n[Unlisted](tools/project-flow/assets/templates/unlisted.md)\n')
        errors = self.result()['errors']
        self.assertIn('no-file.md', [x['detail'] for x in errors])

    def test_template_placeholders_require_bindings_and_real_links_are_not_skipped(self):
        bundle = self.add_template_bundle()
        p = bundle / 'assets/templates/MODULE_AGENTS.md'
        p.write_text(p.read_text() + '\n[Missing](missing-guide.md)\n')
        index = self.root / 'AGENTS.md'
        index.write_text(index.read_text() + '\n[Module scaffold](tools/project-flow/assets/templates/MODULE_AGENTS.md)\n')
        result = self.result()
        self.assertIn('template_binding_required', {x['code'] for x in result['warnings']})
        self.assertIn('missing-guide.md', [x['detail'] for x in result['errors']])

    def test_malformed_template_manifest_reports_an_error(self):
        bundle = self.add_template_bundle()
        (bundle / 'assets/flow-spec.json').write_text('{bad')
        self.assertIn('invalid_template_manifest', self.codes())

    def test_manifest_source_and_target_paths_cannot_escape_the_bundle(self):
        bundle = self.add_template_bundle()
        manifest = bundle / 'assets/flow-spec.json'
        original = json.loads(manifest.read_text())
        for field in ('source', 'target'):
            with self.subTest(field=field):
                data = json.loads(json.dumps(original))
                data['templates'][0][field] = '../../../AGENTS.md'
                manifest.write_text(json.dumps(data))
                self.assertIn('invalid_template_manifest', self.codes())

    def test_virtual_links_cannot_escape_the_deployment_root(self):
        bundle = self.add_template_bundle()
        p = bundle / 'assets/templates/AGENTS.md'
        p.write_text(p.read_text() + '\n[Outside](../not-in-this-project.md)\n')
        self.assertIn('template_path_escape', self.codes())

    def test_link_syntax_in_inline_code_is_only_an_example(self):
        p = self.root / 'AGENTS.md'
        p.write_text(p.read_text() + '\nExample: `[label](not-real.md)`\n')
        self.assertTrue(self.result()['ok'], self.result()['errors'])

    def test_empty_required_document_is_not_accepted(self):
        (self.root / 'docs/需求说明.md').write_text('   \n')
        self.assertIn('empty_document', self.codes())

    def test_undefined_reference_is_not_silently_skipped(self):
        p = self.root / 'AGENTS.md'
        p.write_text(p.read_text() + '\n[Policy][undefined-policy]\n')
        self.assertIn('undefined_reference', self.codes())

    def test_heading_inside_a_code_sample_is_not_an_anchor(self):
        p = self.root / 'docs/项目架构.md'
        p.write_text(p.read_text() + '\n```md\n## Example only\n```\n')
        index = self.root / 'AGENTS.md'
        index.write_text(index.read_text() + '\n[Example](docs/项目架构.md#example-only)\n')
        self.assertIn('broken_anchor', self.codes())

    def test_malformed_url_is_reported(self):
        p = self.root / 'AGENTS.md'
        p.write_text(p.read_text() + '\n[Bad URL](https://[invalid)\n')
        self.assertIn('invalid_link', self.codes())

    def test_registry_errors_are_reported_without_a_traceback(self):
        (self.root / 'flow/project.json').write_text('{bad')
        self.assertIn('invalid_registry', self.codes())

    def test_checker_does_not_mutate_the_project(self):
        self.add_template_bundle()
        def snapshot():
            return {p.relative_to(self.root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in self.root.rglob('*') if p.is_file()}
        before = snapshot()
        self.result()
        self.assertEqual(before, snapshot())

    def test_cli_returns_json_and_failure_for_a_missing_module(self):
        (self.root / 'docs/modules/计费.md').unlink()
        p = subprocess.run([sys.executable, str(SKILL / 'scripts/check_project.py'), str(self.root)],
                           text=True, capture_output=True)
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertFalse(json.loads(p.stdout)['ok'])


if __name__ == '__main__':
    unittest.main()
