from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests.common import ChromeBrowser, HttpCase, TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestExamBuilder(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.teacher = new_test_user(
            cls.env, login='exam_builder_manager',
            groups='aps_sis.group_aps_manager',
        )
        cls.resources = cls.env['aps.resources'].with_user(cls.teacher)
        cls.exam_type = cls.env['aps.resource.types'].create({'name': 'Exam'})
        cls.question_type = cls.env['aps.resource.types'].create({'name': 'Builder Question'})
        level = cls.env['aps.level'].create({'name': 'Exam Builder Test Level'})
        cls.subjects = cls.env['aps.subject'].create([
            {'name': 'Exam Builder Mathematics', 'level_id': level.id},
            {'name': 'Exam Builder Science', 'level_id': level.id},
        ])
        cls.tags = cls.env['aps.resource.tags'].create([
            {'name': 'Builder Algebra'}, {'name': 'Builder Geometry'},
        ])

    def setUp(self):
        super().setUp()
        self.exam = self.make_resource('Builder Exam', type_id=self.exam_type.id)
        self.root = self.make_resource('Builder Root', sequence=20)
        self.branch = self.make_resource('Builder Branch', sequence=20)
        self.target = self.make_resource('Builder Target', marks=5, sequence=10)
        self.sibling = self.make_resource('Builder Sibling', marks=8, sequence=20)
        self.other = self.make_resource('Builder Other', sequence=30)
        self.branch.write({'child_ids': [fields.Command.set((self.target | self.sibling).ids)]})
        self.root.write({'child_ids': [fields.Command.set((self.branch | self.other).ids)]})

    def make_resource(self, name, **values):
        return self.resources.create({
            'name': name, 'type_id': self.question_type.id, **values,
        })

    def root_ids(self):
        return self.exam.child_ids.sorted(key=lambda resource: (resource.sequence, resource.id)).ids

    def link_root(self):
        self.exam.exam_builder_add(self.root.ids, [])

    def test_filters_match_any_tag_and_any_type_and_paginate(self):
        self.target.tag_ids = self.tags[:1]
        self.sibling.tag_ids = self.tags[1:]
        self.other.tag_ids = self.tags
        self.other.type_id = self.exam_type
        result = self.exam.get_exam_builder_data(self.tags.ids, self.question_type.ids)
        self.assertEqual(
            {resource['id'] for resource in result['candidates']},
            {self.target.id, self.sibling.id},
        )
        self.assertIn(
            self.other.id,
            [resource['id'] for resource in self.exam.get_exam_builder_data(self.tags.ids)['candidates']],
        )
        self.resources.create([
            {'name': 'Builder Page %03d' % index, 'type_id': self.question_type.id,
             'tag_ids': [fields.Command.set(self.tags.ids)]}
            for index in range(55)
        ])
        first = self.exam.get_exam_builder_data(self.tags.ids, self.question_type.ids)
        second = self.exam.get_exam_builder_data(self.tags.ids, self.question_type.ids, 50)
        self.assertEqual(len(first['candidates']), 50)
        self.assertEqual(len(second['candidates']), 7)
        self.assertFalse(
            {resource['id'] for resource in first['candidates']}
            & {resource['id'] for resource in second['candidates']}
        )

    def test_subject_filter_matches_any_selected_subject_and_combines_with_tag_and_type(self):
        self.target.write({
            'tag_ids': [fields.Command.link(self.tags[0].id)],
            'subjects': [fields.Command.link(self.subjects[0].id)],
        })
        self.sibling.write({
            'tag_ids': [fields.Command.link(self.tags[1].id)],
            'subjects': [fields.Command.link(self.subjects[1].id)],
        })
        self.other.write({
            'type_id': self.exam_type.id,
            'tag_ids': [fields.Command.link(self.tags[0].id)],
            'subjects': [fields.Command.link(self.subjects[1].id)],
        })
        result = self.exam.get_exam_builder_data(
            self.tags.ids, self.question_type.ids, 0, self.subjects.ids,
        )
        self.assertEqual(
            {resource['id'] for resource in result['candidates']},
            {self.target.id, self.sibling.id},
        )
        narrowed = self.exam.get_exam_builder_data(
            self.tags.ids, self.question_type.ids, 0, [self.subjects[0].id],
        )
        self.assertEqual(
            {resource['id'] for resource in narrowed['candidates']},
            {self.target.id},
        )

    def test_child_filter_matches_resources_with_or_without_linked_children(self):
        with_children = self.exam.get_exam_builder_data(child_filter='has_children')
        without_children = self.exam.get_exam_builder_data(child_filter='without_children')
        self.assertEqual(
            {resource['id'] for resource in with_children['candidates']},
            {self.root.id, self.branch.id},
        )
        self.assertEqual(
            {resource['id'] for resource in without_children['candidates']},
            {self.target.id, self.sibling.id, self.other.id},
        )
        with self.assertRaises(UserError):
            self.exam.get_exam_builder_data(child_filter='invalid')

    def test_add_includes_children_and_excludes_included_resources_and_ancestors(self):
        ancestor = self.make_resource('Builder Ancestor', child_ids=[fields.Command.link(self.exam.id)])
        self.link_root()
        result = self.exam.get_exam_builder_data()
        self.assertEqual(result['tree'][0]['children'][0]['children'][0]['marks'], 5)
        self.assertEqual(
            result['tree'][0]['children'][0]['children'][0]['path'],
            [self.root.id, self.branch.id, self.target.id],
        )
        candidate_ids = {resource['id'] for resource in result['candidates']}
        self.assertFalse(candidate_ids & {
            self.exam.id, self.root.id, self.branch.id, self.target.id,
            self.sibling.id, self.other.id, ancestor.id,
        })
        self.assertEqual(self.exam.has_child_resources, 'yes')
        self.assertFalse(self.root.show_in_hierarchy)

    def test_overlapping_trees_keep_duplicate_occurrences(self):
        second = self.make_resource('Builder Second', child_ids=[fields.Command.link(self.target.id)])
        self.link_root()
        self.exam.exam_builder_add(second.ids, self.root_ids())
        data = self.exam.get_exam_builder_data()
        self.assertEqual(data['occurrences'][self.target.id], 2)
        self.assertEqual(len(data['tree']), 2)

    def test_deep_child_removal_preserves_source_trees_and_other_branches(self):
        trailing = self.make_resource('Builder Trailing', sequence=40)
        self.exam.exam_builder_add((self.root | trailing).ids, [])
        original_root_children = self.root.child_ids
        original_branch_children = self.branch.child_ids
        self.exam.exam_builder_remove(
            [self.root.id, self.branch.id, self.target.id], 'child', self.root_ids(),
        )
        self.assertEqual(self.root_ids(), [self.sibling.id, self.other.id, trailing.id])
        self.assertEqual(self.root.child_ids, original_root_children)
        self.assertEqual(self.branch.child_ids, original_branch_children)
        self.assertNotIn(self.target.id, self.exam.get_exam_builder_data()['occurrences'])
        self.assertTrue(self.root.exists())
        self.assertTrue(self.target.exists())
        self.assertEqual(self.exam.marks, 0)

    def test_exclusion_expands_all_paths_inside_selected_tree_only(self):
        alternative = self.make_resource(
            'Builder Alternative', child_ids=[fields.Command.link(self.target.id)],
        )
        independent = self.make_resource(
            'Builder Independent', child_ids=[fields.Command.link(self.target.id)],
        )
        self.root.write({'child_ids': [fields.Command.link(alternative.id)]})
        self.exam.exam_builder_add((self.root | independent).ids, [])
        self.exam.exam_builder_remove(
            [self.root.id, self.branch.id, self.target.id], 'child', self.root_ids(),
        )
        self.assertEqual(set(self.exam.child_ids.ids), {self.sibling.id, self.other.id, independent.id})
        self.assertEqual(self.exam.get_exam_builder_data()['occurrences'][self.target.id], 1)
        self.assertIn(self.target, alternative.child_ids)

    def test_direct_child_exclusion_keeps_unrelated_subtrees(self):
        leaf = self.make_resource('Builder Leaf')
        self.other.write({'child_ids': [fields.Command.link(leaf.id)]})
        self.link_root()
        self.exam.exam_builder_remove([self.root.id, self.branch.id], 'child', self.root_ids())
        self.assertEqual(self.exam.child_ids, self.other)
        self.assertEqual(self.other.child_ids, leaf)
        self.assertEqual(self.root.child_ids, self.branch | self.other)

    def test_whole_tree_removal_unlinks_not_deletes(self):
        self.link_root()
        self.exam.exam_builder_remove(
            [self.root.id, self.branch.id, self.target.id], 'tree', self.root_ids(),
        )
        self.assertFalse(self.exam.child_ids)
        self.assertEqual(self.exam.has_child_resources, 'no')
        self.assertEqual(self.branch.child_ids, self.target | self.sibling)
        self.assertTrue(self.root.exists())

    def test_removal_repairs_detached_primary_parent(self):
        self.link_root()
        self.root.write({'primary_parent_id': self.exam.id})
        self.exam.exam_builder_remove([self.root.id], 'tree', self.root_ids())
        self.assertFalse(self.root.primary_parent_id)
        self.assertFalse(self.root.parent_ids)

    def test_only_complete_first_level_reorder_is_allowed_and_persists(self):
        self.exam.exam_builder_add((self.root | self.sibling).ids, [])
        before = self.root_ids()
        self.exam.exam_builder_reorder([self.sibling.id, self.root.id], before)
        self.exam.invalidate_recordset()
        self.assertEqual(self.root_ids(), [self.sibling.id, self.root.id])
        self.assertEqual(self.sibling.sequence, 10)
        self.assertEqual(self.root.sequence, 20)
        with self.assertRaises(UserError):
            self.exam.exam_builder_reorder([self.branch.id, self.root.id], self.root_ids())
        with self.assertRaises(UserError):
            self.exam.exam_builder_reorder(self.root_ids(), before)

    def test_rejects_stale_paths_ids_duplicate_adds_and_non_exam(self):
        self.link_root()
        with self.assertRaises(UserError):
            self.exam.exam_builder_add(self.target.ids, self.root_ids())
        with self.assertRaises(UserError):
            self.exam.exam_builder_add(self.root.ids, [])
        with self.assertRaises(UserError):
            self.exam.exam_builder_remove([self.root.id, self.target.id], 'child', self.root_ids())
        with self.assertRaises(UserError):
            self.exam.exam_builder_remove([self.root.id], 'child', self.root_ids())
        with self.assertRaises(UserError):
            self.root.get_exam_builder_data()
        with self.assertRaises(UserError):
            self.exam.get_exam_builder_data([True])
        with self.assertRaises(UserError):
            self.exam.get_exam_builder_data(offset=1)

    def test_cycle_addition_is_rejected(self):
        ancestor = self.make_resource('Builder Cycle', child_ids=[fields.Command.link(self.exam.id)])
        with self.assertRaisesRegex(UserError, 'cycle'):
            self.exam.exam_builder_add(ancestor.ids, [])
        self.assertFalse(self.exam.child_ids)

    def test_non_teacher_and_inaccessible_resources_are_rejected(self):
        ordinary = new_test_user(self.env, login='builder_ordinary', groups='base.group_user')
        with self.assertRaises(AccessError):
            self.resources.with_user(ordinary).get_exam_builder_options()
        with self.assertRaises(AccessError):
            self.exam.with_user(ordinary).exam_builder_add(self.root.ids, [])
        teacher = new_test_user(
            self.env, login='builder_teacher',
            groups='base.group_user,aps_sis.group_aps_teacher',
        )
        owned_exam = self.resources.with_user(teacher).create({
            'name': 'Builder Teacher Exam', 'type_id': self.exam_type.id,
        })
        with self.assertRaises(AccessError):
            owned_exam.exam_builder_add(self.root.ids, [])

    def test_actions_use_selected_exam_and_existing_print_wizard(self):
        action = self.exam.action_open_exam_builder()
        self.assertEqual(action['context']['exam_resource_id'], self.exam.id)
        self.assertEqual(action['tag'], 'aps_sis.exam_builder')
        print_action = self.exam.action_print_resource_question_tree()
        self.assertEqual(print_action['res_model'], 'aps.resource.question.tree.print.wizard')
        self.assertEqual(print_action['context']['default_resource_id'], self.exam.id)


@tagged('post_install', '-at_install')
class TestExamBuilderBrowser(HttpCase):
    def test_javascript(self):
        self.browser_js(
            '/web/tests?headless&loglevel=2&preset=desktop&filter=exam_builder',
            '', '', login='admin', timeout=180,
            success_signal='[HOOT] test suite succeeded',
            error_checker=lambda message: '[HOOT]' not in message,
        )

    def test_real_builder_links_removal_resource_dialog_and_print(self):
        teacher = new_test_user(
            self.env, login='exam_builder_browser',
            groups='base.group_user,aps_sis.group_aps_manager',
        )
        resources = self.env['aps.resources'].with_user(teacher)
        exam_type = self.env['aps.resource.types'].create({'name': 'Exam'})
        question_type = self.env['aps.resource.types'].create({'name': 'Builder Browser Question'})
        exam = resources.create({'name': 'Builder Browser Exam', 'type_id': exam_type.id})
        child, sibling, candidate = resources.create([
            {'name': name, 'type_id': question_type.id, 'marks': 5}
            for name in ('Builder Browser Child', 'Builder Browser Sibling', 'Builder Browser Available')
        ])
        root = resources.create({
            'name': 'Builder Browser Root', 'type_id': question_type.id,
            'child_ids': [fields.Command.set((child | sibling).ids)],
        })
        exam.exam_builder_add(root.ids, [])
        self.browser_js(
            '/odoo/action-aps_sis.action_aps_exam_builder',
            """
            (async () => {
                const wait = async (predicate) => {
                    for (let i = 0; i < 200; i++) {
                        const result = predicate();
                        if (result) { return result; }
                        await new Promise((resolve) => setTimeout(resolve, 100));
                    }
                    throw new Error("Exam Builder UI did not reach the expected state");
                };
                const assert = (condition, message) => {
                    if (!condition) { throw new Error(message); }
                };
                const leftLink = (id) => document.querySelector(
                    '.o_exam_builder_root a[href$="/' + id + '"]'
                );
                (await wait(() => document.querySelector('[aria-label="Exam resource"]'))).click();
                (await wait(() => [...document.querySelectorAll('[role="option"]')].find(
                    (option) => option.textContent.trim() === "Builder Browser Exam"
                ))).click();
                await wait(() => leftLink(%(root_id)d));
                const checkbox = await wait(() => document.querySelector(
                    '.o_exam_builder_candidate input[aria-label="Select Builder Browser Available"]'
                ));
                checkbox.click();
                (await wait(() => [...document.querySelectorAll('.o_exam_builder_pane_header button')].find(
                    (button) => !button.disabled && button.textContent.includes("Add Selected")
                ))).click();
                await wait(() => leftLink(%(candidate_id)d));
                assert(!document.querySelector(
                    '.o_exam_builder_candidate input[aria-label="Select Builder Browser Available"]'
                ), "Added resource must leave the right list");
                leftLink(%(child_id)d).closest('.o_exam_builder_tree_row').querySelector(
                    '[aria-label="Remove resource"]'
                ).click();
                await wait(() => document.querySelector('.o_dialog .modal-footer .btn-danger'));
                assert(document.querySelectorAll('.o_dialog .modal-footer button').length === 3,
                    "Child removal requires exactly three choices");
                document.querySelector('.o_dialog .modal-footer .btn-secondary').click();
                await wait(() => !document.querySelector('.o_dialog'));
                assert(leftLink(%(root_id)d), "Cancel must preserve the tree");
                leftLink(%(child_id)d).closest('.o_exam_builder_tree_row').querySelector(
                    '[aria-label="Remove resource"]'
                ).click();
                (await wait(() => document.querySelector('.o_dialog .modal-footer .btn-primary'))).click();
                await wait(() => !document.querySelector('.o_dialog') && !leftLink(%(root_id)d));
                assert(!leftLink(%(child_id)d) && leftLink(%(sibling_id)d),
                    "Excluding a child must promote retained branches only");
                document.querySelector('.o_exam_builder_pane_header a').click();
                await wait(() => document.querySelector('.o_dialog .o_form_view'));
                assert(document.querySelector('.o_dialog .o_form_view [name="name"]'),
                    "Resource popup must use the full form");
                document.querySelector('.o_dialog .modal-header [aria-label="Close"]').click();
                await wait(() => !document.querySelector('.o_dialog'));
                [...document.querySelectorAll('.o_exam_builder_toolbar button')].find(
                    (button) => button.textContent.includes("Print Exam")
                ).click();
                await wait(() => document.querySelector(
                    '.o_dialog .o_form_view [name="depth_to_print"]'
                ));
                console.log("test successful");
            })().catch((error) => console.error(error));
            """ % {
                'root_id': root.id, 'candidate_id': candidate.id,
                'child_id': child.id, 'sibling_id': sibling.id,
            },
            ready='odoo.isReady === true', login=teacher.login, timeout=120,
        )
        exam.invalidate_recordset()
        root.invalidate_recordset()
        self.assertEqual(set(exam.child_ids.ids), {sibling.id, candidate.id})
        self.assertEqual(root.child_ids, child | sibling)
        self.browser_js(
            '/odoo/action-aps_sis.action_aps_resources/%s' % exam.id,
            """
            if (!document.querySelector('.o_form_view [name="action_open_exam_builder"]')) {
                throw new Error("The full resource form must expose Exam Builder");
            }
            console.log("test successful");
            """,
            ready="odoo.isReady === true && !!document.querySelector('.o_form_view')",
            login=teacher.login,
        )

    def test_narrow_layout_reaches_last_resource_in_both_panes(self):
        teacher = new_test_user(
            self.env, login='exam_builder_narrow',
            groups='base.group_user,aps_sis.group_aps_manager',
        )
        resources = self.env['aps.resources'].with_user(teacher)
        exam_type = self.env['aps.resource.types'].create({'name': 'Exam'})
        exam = resources.create({'name': 'Builder Narrow Exam', 'type_id': exam_type.id})
        items = resources.create([
            {'name': 'Builder Narrow Item %02d' % index, 'type_id': False}
            for index in range(80)
        ])
        root = resources.create({
            'name': 'Builder Narrow Root', 'type_id': False,
            'child_ids': [fields.Command.set(items[:40].ids)],
        })
        exam.exam_builder_add(root.ids, [])
        navigate = ChromeBrowser.navigate_to

        def navigate_narrow(browser, *args, **kwargs):
            browser._websocket_request('Emulation.setDeviceMetricsOverride', params={
                'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': False,
            })
            return navigate(browser, *args, **kwargs)

        with patch.object(ChromeBrowser, 'navigate_to', navigate_narrow):
            self.browser_js(
                '/odoo/action-aps_sis.action_aps_exam_builder',
                """
                (async () => {
                    const wait = async (predicate) => {
                        for (let i = 0; i < 200; i++) {
                            const result = predicate();
                            if (result) { return result; }
                            await new Promise((resolve) => setTimeout(resolve, 100));
                        }
                        throw new Error("Narrow builder did not finish loading");
                    };
                    (await wait(() => document.querySelector('[aria-label="Exam resource"]'))).click();
                    (await wait(() => [...document.querySelectorAll('[role="option"]')].find(
                        (option) => option.textContent.trim() === "Builder Narrow Exam"
                    ))).click();
                    await wait(() => document.querySelectorAll('.o_exam_builder_tree_row').length === 41);
                    const action = document.querySelector('.o_exam_builder');
                    const panes = document.querySelector('.o_exam_builder_panes');
                    if (window.innerWidth !== 390 || getComputedStyle(panes).flexDirection !== "column") {
                        throw new Error("Narrow layout must stack the panes");
                    }
                    if (action.scrollHeight <= action.clientHeight) {
                        throw new Error("Narrow action must scroll to reach both panes");
                    }
                    action.scrollTop = action.scrollHeight;
                    for (const scroll of document.querySelectorAll('.o_exam_builder_scroll')) {
                        if (scroll.scrollHeight <= scroll.clientHeight) {
                            throw new Error("Long resource panes must have their own scrollbar");
                        }
                        scroll.scrollTop = scroll.scrollHeight;
                        if (scroll.scrollTop + scroll.clientHeight !== scroll.scrollHeight) {
                            throw new Error("The last resource must be reachable");
                        }
                    }
                    console.log("test successful");
                })().catch((error) => console.error(error));
                """,
                ready='odoo.isReady === true', login=teacher.login, timeout=120,
            )
