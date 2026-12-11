from datetime import date, timedelta
from unittest.mock import patch

from psycopg2 import IntegrityError
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase
from odoo.addons.aps_sis.models.resources.aps_resource_term_override import resolve_term_tags

class TestAPSResource(TransactionCase):

    def _make_subject_overview_fixture(self):
        year = self._get_course_explorer_current_year()
        other_year = self.env['aps.academic.year'].create({
            'name': 'Overview Other Year',
            'short_name': 'OV Other',
            'start_date': date(2040, 1, 1),
            'end_date': date(2040, 12, 31),
        })
        level = self.env['aps.level'].create({'name': 'Overview Year Level'})
        subject = self.env['aps.subject'].create({
            'name': 'Overview Subject', 'level_id': level.id,
        })
        for academic_year in (year, other_year):
            self.env['aps.class'].create({
                'subject_id': subject.id, 'academic_year_id': academic_year.id,
                'name': subject.name,
            })
        tags = self.env['aps.resource.tags'].create([
            {'name': 'Term 1', 'use_in_hierarchy': True},
            {'name': 'Term 2', 'use_in_hierarchy': True},
            {'name': 'Term 3', 'use_in_hierarchy': True},
            {'name': 'Overview Non-Term', 'use_in_hierarchy': True},
        ])
        parent = self.env['aps.resources'].create({
            'name': 'Overview Parent', 'show_in_hierarchy': True,
            'subjects': [(6, 0, subject.ids)], 'tag_ids': [(6, 0, (tags[0] | tags[3]).ids)],
            'has_notes': 'yes', 'notes': '<p>Overview notes.</p>',
        })
        child = self.env['aps.resources'].create({
            'name': 'Overview Child', 'show_in_hierarchy': True,
            'subjects': [(6, 0, subject.ids)], 'tag_ids': [(6, 0, (tags[0] | tags[3]).ids)],
            'parent_ids': [(6, 0, parent.ids)], 'primary_parent_id': parent.id,
        })
        return subject, level, year, other_year, tags, parent, child

    def test_subject_overview_cohort_terms_preserve_defaults_and_course_explorer(self):
        subject, level, year, other_year, tags, parent, child = self._make_subject_overview_fixture()
        resources = self.env['aps.resources']
        default_data = resources.get_hierarchy_table_data(subject.id)
        explorer_data = resources.get_course_explorer_data(subject.id)
        self.env['aps.resource.term.override'].create([
            {
                'resource_id': parent.id, 'level_id': level.id,
                'academic_year_id': year.id,
                'term_tag_ids': [(6, 0, (tags[1] | tags[2]).ids)],
            },
            {
                'resource_id': parent.id, 'level_id': level.id,
                'academic_year_id': other_year.id,
                'term_tag_ids': [(6, 0, tags[2].ids)],
            },
        ])
        self.assertEqual(resources.get_hierarchy_table_data(subject.id), default_data)
        self.assertEqual(resources.get_course_explorer_data(subject.id), explorer_data)
        cohort_badges = resources.sudo().get_course_explorer_term_badges(
            subject.id, level.id, year.id,
        )
        self.assertEqual(
            next(item['termBadges'] for item in cohort_badges if item['id'] == parent.id),
            [
                {
                    'id': tags[1].id,
                    'name': 'Term 2',
                    'number': '2',
                    'color': '',
                },
                {
                    'id': tags[2].id,
                    'name': 'Term 3',
                    'number': '3',
                    'color': '',
                },
            ],
        )
        current = resources.get_hierarchy_table_data(
            subject.id, level_id=level.id, academic_year_id=year.id,
        )[0]['roots'][0]
        expected = set((tags[1] | tags[2] | tags[3]).ids)
        self.assertEqual(set(current['tag_ids']), expected)
        self.assertEqual(set(current['children'][0]['tag_ids']), expected)
        other = resources.get_hierarchy_table_data(
            subject.id, level_id=level.id, academic_year_id=other_year.id,
        )[0]['roots'][0]
        self.assertEqual(set(other['tag_ids']), set((tags[2] | tags[3]).ids))
        self.assertEqual(set(parent.tag_ids.ids), set((tags[0] | tags[3]).ids))
        self.assertEqual(child.tag_ids, parent.tag_ids)

    def test_course_explorer_tree_nodes_include_default_term_badges(self):
        subject, _level, _year, _other_year, tags, parent, _child = self._make_subject_overview_fixture()
        tags[0].color_hex = '#cc3300'
        tags[1].color_hex = '#0033cc'
        tags[2].write({
            'color_hex': '#00aa00',
            'use_in_hierarchy': False,
        })
        parent.write({
            'tag_ids': [(4, tags[1].id), (4, tags[2].id)],
        })

        result = self.env['aps.resources'].sudo().get_course_explorer_data(
            subject.id,
            include_html=False,
        )
        root = result['tree'][0]

        self.assertEqual(root['id'], parent.id)
        self.assertEqual(root['termBadges'], [
            {
                'id': tags[0].id,
                'name': 'Term 1',
                'number': '1',
                'color': '#cc3300',
            },
            {
                'id': tags[1].id,
                'name': 'Term 2',
                'number': '2',
                'color': '#0033cc',
            },
        ])

    def test_subject_overview_nearest_override_and_empty_suppression(self):
        subject, level, year, _other_year, tags, parent, child = self._make_subject_overview_fixture()
        grandchild = self.env['aps.resources'].create({
            'name': 'Overview Grandchild', 'show_in_hierarchy': True,
            'subjects': [(6, 0, subject.ids)], 'tag_ids': [(6, 0, parent.tag_ids.ids)],
            'parent_ids': [(6, 0, child.ids)], 'primary_parent_id': child.id,
        })
        secondary = self.env['aps.resources'].create({'name': 'Secondary Overview Parent'})
        child.write({'parent_ids': [(4, secondary.id)]})
        overrides = self.env['aps.resource.term.override']
        overrides.create([
            {
                'resource_id': parent.id, 'level_id': level.id,
                'academic_year_id': year.id, 'term_tag_ids': [(6, 0, tags[1].ids)],
            },
            {
                'resource_id': secondary.id, 'level_id': level.id,
                'academic_year_id': year.id, 'term_tag_ids': [(6, 0, tags[2].ids)],
            },
        ])
        nodes = parent | child | grandchild
        inherited = nodes._get_hierarchy_effective_tag_ids(level.id, year.id)
        self.assertEqual(set(inherited[grandchild.id]), set((tags[1] | tags[3]).ids))
        empty = overrides.create({
            'resource_id': child.id, 'level_id': level.id,
            'academic_year_id': year.id,
        })
        suppressed = nodes._get_hierarchy_effective_tag_ids(level.id, year.id)
        self.assertEqual(suppressed[child.id], tags[3].ids)
        self.assertEqual(suppressed[grandchild.id], tags[3].ids)
        empty.write({'term_tag_ids': [(6, 0, tags[2].ids)]})
        nearest = nodes._get_hierarchy_effective_tag_ids(level.id, year.id)
        self.assertEqual(set(nearest[grandchild.id]), set((tags[2] | tags[3]).ids))
        empty.unlink()
        parent.show_in_hierarchy = False
        self.assertEqual(
            set(grandchild._get_hierarchy_effective_tag_ids(level.id, year.id)[grandchild.id]),
            set((tags[1] | tags[3]).ids),
        )
        with self.assertLogs(
            'odoo.addons.aps_sis.models.resources.aps_resource_term_override',
            level='WARNING',
        ):
            self.assertIsNone(resolve_term_tags(1, {1: 2, 2: 1}, {}))

    def test_hierarchy_cohorts_follow_visible_resource_overrides(self):
        subject, level, year, other_year, _tags, parent, child = (
            self._make_subject_overview_fixture()
        )
        resources = self.env['aps.resources']
        category = self.env['aps.subject.category'].create({
            'name': 'Override Cohort Scope',
        })
        subject.category_id = category.id
        classes = self.env['aps.class'].search([('subject_id', '=', subject.id)])
        self.assertTrue(classes)
        self.assertEqual(resources.get_hierarchy_cohorts(subject.id), [])

        classes.active = False
        overrides = self.env['aps.resource.term.override']
        overrides.create([
            {
                'resource_id': parent.id,
                'level_id': level.id,
                'academic_year_id': year.id,
            },
            {
                'resource_id': child.id,
                'level_id': level.id,
                'academic_year_id': other_year.id,
            },
        ])
        parent.show_in_hierarchy = False

        cohorts = resources.get_hierarchy_cohorts(subject.id)
        self.assertEqual(
            [(c['level_id'], c['academic_year_id']) for c in cohorts],
            [(level.id, year.id), (level.id, other_year.id)],
        )

        other_level = self.env['aps.level'].create({'name': 'Other Cohort Level'})
        other_subject = self.env['aps.subject'].create({
            'name': 'Other Cohort Subject', 'level_id': other_level.id,
            'category_id': category.id,
        })
        other_resource = resources.create({
            'name': 'Other Subject Resource',
            'show_in_hierarchy': True,
            'subjects': [(6, 0, other_subject.ids)],
        })
        overrides.create({
            'resource_id': other_resource.id,
            'level_id': other_level.id,
            'academic_year_id': year.id,
        })
        self.assertEqual(
            [
                (c['level_id'], c['academic_year_id'])
                for c in resources.get_hierarchy_cohorts(category_id=category.id)
            ],
            [(other_level.id, year.id), (level.id, year.id), (level.id, other_year.id)],
        )

        data = resources.get_hierarchy_table_data(
            subject.id, level_id=level.id, academic_year_id=year.id,
        )
        self.assertTrue(data)
        with self.assertRaises(UserError):
            resources.get_hierarchy_table_data(
                subject.id, level_id=other_level.id, academic_year_id=year.id,
            )
        with self.assertRaises(UserError):
            resources.get_hierarchy_table_data(subject.id, level_id=level.id)
        unrelated = self.env['aps.subject'].create({'name': 'No Override Subject'})
        self.assertEqual(resources.get_hierarchy_cohorts(unrelated.id), [])

    def test_course_explorer_cohort_validation_uses_selected_subject_overrides(self):
        subject, level, year, _other_year, _tags, parent, _child = (
            self._make_subject_overview_fixture()
        )
        self.env['aps.resource.term.override'].create({
            'resource_id': parent.id,
            'level_id': level.id,
            'academic_year_id': year.id,
        })
        other_subject = self.env['aps.subject'].create({
            'name': 'Other Course Explorer Subject',
        })
        resources = self.env['aps.resources']
        self.assertIsNone(resources._validate_course_explorer_cohort(
            subject.id, level.id, year.id,
        ))
        with self.assertRaises(UserError):
            resources._validate_course_explorer_cohort(
                other_subject.id, level.id, year.id,
            )

    def test_subject_overview_student_uses_enrolled_subjects_and_current_cohort(self):
        subject, subject_level, year, other_year, tags, parent, _child = (
            self._make_subject_overview_fixture()
        )
        student_level = self.env['aps.level'].create({
            'name': 'Overview Student Year Level',
        })
        partner = self.env['res.partner'].create({
            'name': 'Subject Overview Student',
            'is_student': True,
        })
        student = self.env['aps.student'].search([
            ('partner_id', '=', partner.id),
        ], limit=1)
        student.level_id = student_level
        current_class = self.env['aps.class'].search([
            ('subject_id', '=', subject.id),
            ('academic_year_id', '=', year.id),
        ], limit=1)
        self.env['aps.student.class'].create({
            'student_id': student.id,
            'class_id': current_class.id,
            'state': 'enrolled',
        })
        user = self._create_course_explorer_user(
            partner, 'aps_sis.group_aps_student', 'subject-overview-student',
        )
        self.env['aps.resource.term.override'].create({
            'resource_id': parent.id,
            'level_id': student_level.id,
            'academic_year_id': year.id,
            'term_tag_ids': [(6, 0, tags[1].ids)],
        })
        unrelated_subject = self.env['aps.subject'].create({
            'name': 'Subject Overview Unenrolled Subject',
        })
        unrelated_resource = self.env['aps.resources'].create({
            'name': 'Subject Overview Unenrolled Resource',
            'show_in_hierarchy': True,
            'subjects': [(6, 0, unrelated_subject.ids)],
        })
        unrelated_override = self.env['aps.resource.term.override'].create({
            'resource_id': unrelated_resource.id,
            'level_id': student_level.id,
            'academic_year_id': year.id,
            'term_tag_ids': [(6, 0, tags[2].ids)],
        })
        wrong_level_override = self.env['aps.resource.term.override'].create({
            'resource_id': parent.id,
            'level_id': subject_level.id,
            'academic_year_id': year.id,
            'term_tag_ids': [(6, 0, tags[2].ids)],
        })
        wrong_year_override = self.env['aps.resource.term.override'].create({
            'resource_id': parent.id,
            'level_id': student_level.id,
            'academic_year_id': other_year.id,
            'term_tag_ids': [(6, 0, tags[2].ids)],
        })

        resources = self.env['aps.resources'].with_user(user)
        overrides = self.env['aps.resource.term.override'].with_user(user)
        visible_subjects = resources.get_hierarchy_subjects()
        self.assertEqual([item['id'] for item in visible_subjects], [subject.id])
        self.assertEqual(resources.get_hierarchy_cohorts(), [])
        self.assertEqual(
            overrides.search_count([
                ('id', 'in', [
                    unrelated_override.id,
                    wrong_level_override.id,
                    wrong_year_override.id,
                ]),
            ]),
            0,
        )
        self.assertEqual(
            resources.get_hierarchy_table_data(unrelated_subject.id),
            [],
        )

        data = resources.get_hierarchy_table_data(
            level_id=subject_level.id,
            academic_year_id=other_year.id,
        )
        self.assertEqual([group['subject_id'] for group in data], [subject.id])
        self.assertEqual(
            set(data[0]['roots'][0]['tag_ids']),
            set((tags[1] | tags[3]).ids),
        )

    def test_subject_overview_override_validation(self):
        _subject, level, year, _other_year, tags, parent, _child = self._make_subject_overview_fixture()
        overrides = self.env['aps.resource.term.override']
        vals = {'resource_id': parent.id, 'level_id': level.id, 'academic_year_id': year.id}
        with self.assertRaises(ValidationError), self.cr.savepoint():
            overrides.create(dict(vals, term_tag_ids=[(6, 0, tags[3].ids)]))
        override = overrides.create({
            'resource_id': parent.id, 'level_id': level.id,
            'term_tag_ids': [(6, 0, tags[1].ids)],
        })
        self.assertEqual(override.academic_year_id, year)
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            overrides.create(vals)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            tags[1].name = 'Not a Term'
        self.assertEqual(override.term_tag_ids, tags[1])

    def test_subject_overview_override_access(self):
        _subject, level, year, _other_year, tags, parent, _child = self._make_subject_overview_fixture()
        teacher_partner, student_partner = self.env['res.partner'].create([
            {'name': 'Overview Teacher'}, {'name': 'Overview Student'},
        ])
        teacher = self._create_course_explorer_user(
            teacher_partner, 'aps_sis.group_aps_teacher', 'overview_teacher',
        )
        student = self._create_course_explorer_user(
            student_partner, 'aps_sis.group_aps_student', 'overview_student',
        )
        own = self.env['aps.resources'].with_user(teacher).create({'name': 'Own Overview Resource'})
        overrides = self.env['aps.resource.term.override']
        override = overrides.with_user(teacher).create({
            'resource_id': own.id, 'level_id': level.id,
            'academic_year_id': year.id, 'term_tag_ids': [(6, 0, tags[1].ids)],
        })
        self.assertEqual(override.with_user(student).term_tag_ids.ids, tags[1].ids)
        with self.assertRaises(AccessError), self.cr.savepoint():
            override.with_user(student).write({'term_tag_ids': [(5, 0, 0)]})
        with self.assertRaises(AccessError), self.cr.savepoint():
            overrides.with_user(teacher).create({
                'resource_id': parent.id, 'level_id': level.id, 'academic_year_id': year.id,
            })
        with self.assertRaises(AccessError), self.cr.savepoint():
            override.with_user(teacher).write({'resource_id': parent.id})

    def _get_course_explorer_current_year(self):
        year = self.env['aps.academic.year'].search(
            [('is_current', '=', True)],
            limit=1,
        )
        today = date.today()
        start_date = today - timedelta(days=1)
        end_date = today + timedelta(days=365)
        if not year:
            year = self.env['aps.academic.year'].create({
                'name': 'Course Explorer Current Year',
                'short_name': 'CECY',
                'start_date': start_date,
                'end_date': end_date,
                'is_current': True,
            })
        elif not year.start_date <= today <= year.end_date:
            year.write({
                'start_date': start_date,
                'end_date': end_date,
            })
        return year

    def _create_course_explorer_user(self, partner, group_xml_id, login):
        return self.env['res.users'].with_context(
            no_reset_password=True
        ).create({
            'name': partner.name,
            'login': login,
            'partner_id': partner.id,
            'groups_id': [(6, 0, [
                self.env.ref('base.group_user').id,
                self.env.ref(group_xml_id).id,
            ])],
        })

    def _create_course_explorer_manager(self):
        partner = self.env['res.partner'].create({
            'name': 'Course Explorer Manager',
        })
        return self._create_course_explorer_user(
            partner,
            'aps_sis.group_aps_manager',
            'course_explorer_manager',
        )

    def _create_linked_resources_from_headings(self, resource, source_field):
        wizard = self.env['aps.create.linked.resources'].create({
            'resource_id': resource.id,
            'source_field': source_field,
        })
        return wizard.action_create()

    def _linked_resources_in_list_order(self, resource):
        return self.env['aps.resources'].search(
            [('id', 'in', resource.child_ids.ids)],
            order='sequence,name',
        )

    def test_create_linked_resources_follows_heading_order(self):
        html = (
            '<h2>Zebra</h2><h3>Nested heading</h3>'
            '<h2>Apple</h2><h2>Middle</h2>'
        )
        expected = ['Zebra', 'Apple', 'Middle']

        for source_field in ('question', 'answer', 'notes', 'lesson_plan'):
            with self.subTest(source_field=source_field):
                resource = self.env['aps.resources'].create({
                    'name': f'Heading order: {source_field}',
                    source_field: html,
                })
                self._create_linked_resources_from_headings(resource, source_field)

                children = self._linked_resources_in_list_order(resource)
                self.assertEqual(children.mapped('name'), expected)
                sequences = children.mapped('sequence')
                self.assertTrue(all(left < right for left, right in zip(sequences, sequences[1:])))
                self.assertEqual(
                    [child['name'] for child in resource.get_resource_tree()['current']['children']],
                    expected,
                )

    def test_create_linked_resources_preserves_existing_sequences_when_possible(self):
        resource = self.env['aps.resources'].create({
            'name': 'Heading order with a gap',
            'question': '<h2>Zebra</h2><h2>Apple</h2><h2>Middle</h2>',
        })
        apple = self.env['aps.resources'].create({
            'name': 'Apple',
            'sequence': 40,
            'parent_ids': [(4, resource.id)],
        })
        unrelated = self.env['aps.resources'].create({
            'name': 'Unrelated',
            'sequence': 100,
            'parent_ids': [(4, resource.id)],
        })

        self._create_linked_resources_from_headings(resource, 'question')
        self.assertEqual(
            self._linked_resources_in_list_order(resource).mapped('name'),
            ['Zebra', 'Apple', 'Middle', 'Unrelated'],
        )
        self.assertEqual(apple.sequence, 40)
        self.assertEqual(unrelated.sequence, 100)

        other_resource = self.env['aps.resources'].create({
            'name': 'Heading order without matches',
            'notes': '<h2>Zebra</h2><h2>Apple</h2>',
        })
        other_child = self.env['aps.resources'].create({
            'name': 'Unrelated',
            'sequence': 100,
            'parent_ids': [(4, other_resource.id)],
        })
        self._create_linked_resources_from_headings(other_resource, 'notes')
        self.assertEqual(
            self._linked_resources_in_list_order(other_resource).mapped('name'),
            ['Unrelated', 'Zebra', 'Apple'],
        )
        self.assertEqual(other_child.sequence, 100)

    def test_create_linked_resources_reorders_existing_matches(self):
        resource = self.env['aps.resources'].create({
            'name': 'Heading order with existing children',
            'question': '<h2>Zebra</h2><h2>Apple</h2><h2>Orange</h2><h2>Mango</h2>',
        })
        other_parent = self.env['aps.resources'].create({'name': 'Other parent'})
        zebra = self.env['aps.resources'].create({
            'name': 'Zebra',
            'sequence': 50,
            'parent_ids': [(4, resource.id)],
        })
        apple = self.env['aps.resources'].create({
            'name': 'Apple',
            'sequence': 10,
            'parent_ids': [(4, resource.id), (4, other_parent.id)],
            'primary_parent_id': resource.id,
        })
        mango = self.env['aps.resources'].create({
            'name': 'Mango',
            'sequence': 70,
            'parent_ids': [(4, resource.id)],
        })
        unrelated = self.env['aps.resources'].create({
            'name': 'Unrelated',
            'sequence': 60,
            'parent_ids': [(4, resource.id)],
        })

        action = self._create_linked_resources_from_headings(resource, 'question')
        children = self._linked_resources_in_list_order(resource)
        heading_children = children.filtered(lambda child: child.name != 'Unrelated')

        self.assertEqual(heading_children.mapped('name'), ['Zebra', 'Apple', 'Orange', 'Mango'])
        self.assertEqual(len(children), 5)
        self.assertIn(zebra, children)
        self.assertIn(apple, children)
        self.assertIn(mango, children)
        self.assertIn(apple, other_parent.child_ids)
        self.assertEqual(unrelated.sequence, 60)
        self.assertEqual(mango.sequence, 70)
        message = action['infos']['notification']['message']
        self.assertIn('Skipped 3 already existing', message)
        self.assertIn('Reordered 1 existing resource(s)', message)
        self.assertIn('other parents', message)

    def test_create_linked_resources_reorders_repeated_existing_headings(self):
        resource = self.env['aps.resources'].create({
            'name': 'Repeated headings',
            'notes': '<h2>Zebra</h2><h2>Apple</h2><h2>Zebra</h2>',
        })
        self._create_linked_resources_from_headings(resource, 'notes')
        children = self._linked_resources_in_list_order(resource)
        self.assertEqual(children.mapped('name'), ['Zebra', 'Apple', 'Zebra'])

        zebras = children.filtered(lambda child: child.name == 'Zebra')
        zebras[0].sequence = 50
        zebras[1].sequence = 20
        children.filtered(lambda child: child.name == 'Apple').sequence = 10
        extra_zebra = self.env['aps.resources'].create({
            'name': 'Zebra',
            'sequence': 30,
            'parent_ids': [(4, resource.id)],
        })
        existing_ids = set((children | extra_zebra).ids)

        self._create_linked_resources_from_headings(resource, 'notes')
        reordered = self._linked_resources_in_list_order(resource)
        self.assertEqual(reordered.mapped('name'), ['Zebra', 'Apple', 'Zebra', 'Zebra'])
        self.assertEqual(set(reordered.ids), existing_ids)
        sequences = reordered.mapped('sequence')

        self._create_linked_resources_from_headings(resource, 'notes')
        self.assertEqual(self._linked_resources_in_list_order(resource).mapped('sequence'), sequences)

    def test_mass_update_selection_options_match_resource_fields(self):
        resources = self.env['aps.resources']
        wizard = self.env['aps.resource.mass.update.wizard']

        for field_name in (
            'category',
            'has_question',
            'has_answer',
            'has_notes',
            'has_child_resources',
            'has_supporting_resources',
            'ai_action',
        ):
            with self.subTest(field_name=field_name):
                self.assertEqual(
                    wizard._fields[f'{field_name}_value'].selection,
                    resources._fields[field_name].selection,
                )

    def test_name_search_by_id(self):
        resource = self.env['aps.resources'].create({'name': 'A resource with a very long name'})

        self.assertEqual(
            self.env['aps.resources'].name_search(str(resource.id)),
            [(resource.id, resource.display_name)],
        )

    def test_name_search_by_id_respects_domain(self):
        resource = self.env['aps.resources'].create({'name': 'Resource filtered by domain'})

        self.assertFalse(
            self.env['aps.resources'].name_search(
                str(resource.id),
                args=[('name', '=', 'Does not match')],
            )
        )

    def test_action_open_all_submissions_with_children(self):
        student = self.env['res.partner'].create({
            'name': 'Submission Action Student',
            'is_student': True,
        })
        root = self.env['aps.resources'].create({'name': 'Submission Root'})
        child = self.env['aps.resources'].create({
            'name': 'Submission Child',
            'parent_ids': [(4, root.id)],
        })
        grandchild = self.env['aps.resources'].create({
            'name': 'Submission Grandchild',
            'parent_ids': [(4, child.id)],
        })
        unrelated = self.env['aps.resources'].create({'name': 'Unrelated Submission Resource'})

        submissions = self.env['aps.resource.submission']
        for resource in (root, child, grandchild, unrelated):
            task = self.env['aps.resource.task'].create({
                'resource_id': resource.id,
                'student_id': student.id,
            })
            submissions |= self.env['aps.resource.submission'].create({
                'task_id': task.id,
            })

        action = root.action_open_all_submissions_with_children()
        matching_submissions = self.env['aps.resource.submission'].search(action['domain'])
        included_resources = root | child | grandchild

        self.assertEqual(
            set(matching_submissions.ids),
            set(submissions.filtered(lambda submission: submission.resource_id in included_resources).ids),
        )
        self.assertEqual(root.all_submissions_count, 3)
        self.assertEqual(action['context'], {})

    def test_delete_wizard_preview_and_confirmation_scope(self):
        student = self.env['res.partner'].create({
            'name': 'Deletion Preview Student',
            'is_student': True,
        })
        parent = self.env['aps.resources'].create({'name': 'Parent Resource'})
        parent_task = self.env['aps.resource.task'].create({
            'resource_id': parent.id,
            'student_id': student.id,
        })
        parent_submission = self.env['aps.resource.submission'].create({
            'task_id': parent_task.id,
            'auto_score': True,
        })
        resource = self.env['aps.resources'].create({
            'name': 'Resource to Delete',
            'parent_ids': [(4, parent.id)],
        })
        task = self.env['aps.resource.task'].create({
            'resource_id': resource.id,
            'student_id': student.id,
        })
        submissions = self.env['aps.resource.submission'].create([
            {
                'task_id': task.id,
                'submission_name': 'Assigned Work',
                'state': 'assigned',
            },
            {
                'task_id': task.id,
                'submission_name': 'Submitted Work',
                'state': 'submitted',
            },
            {
                'task_id': task.id,
                'submission_name': 'Finalised Work',
                'state': 'complete',
            },
        ])
        child = self.env['aps.resources'].create({
            'name': 'Linked Child to Keep',
            'parent_ids': [(4, resource.id)],
        })
        child_task = self.env['aps.resource.task'].create({
            'resource_id': child.id,
            'student_id': student.id,
        })
        child_submission = self.env['aps.resource.submission'].create({
            'task_id': child_task.id,
            'submission_name': 'Child Work',
        })

        wizard = self.env['aps.resource.delete.wizard'].create({
            'resource_id': resource.id,
        })
        self.assertEqual(wizard.task_count, 1)
        self.assertIn('Deletion Preview Student', wizard.task_preview)
        self.assertEqual(wizard.assigned_submission_count, 1)
        self.assertIn('Assigned Work', wizard.assigned_submission_preview)
        self.assertEqual(wizard.submitted_submission_count, 1)
        self.assertIn('Submitted Work', wizard.submitted_submission_preview)
        self.assertEqual(wizard.finalised_submission_count, 1)
        self.assertIn('Finalised Work', wizard.finalised_submission_preview)

        wizard.action_confirm_delete()

        self.assertFalse(resource.exists())
        self.assertFalse(task.exists())
        self.assertFalse(submissions.exists())
        self.assertTrue(child.exists())
        self.assertTrue(child_task.exists())
        self.assertTrue(child_submission.exists())
        self.assertFalse(child.parent_ids)
        self.assertTrue(parent.exists())
        self.assertTrue(parent_task.exists())
        self.assertTrue(parent_submission.exists())
        self.assertEqual(parent_submission.score, -0.01)

    def test_resource_cannot_be_deleted_without_wizard(self):
        from odoo.exceptions import UserError

        resource = self.env['aps.resources'].create({'name': 'Protected Resource'})
        with self.assertRaises(UserError):
            resource.unlink()
        self.assertTrue(resource.exists())

    def test_delete_wizard_preview_handles_resource_without_tasks(self):
        resource = self.env['aps.resources'].create({'name': 'Empty Resource'})
        wizard = self.env['aps.resource.delete.wizard'].create({
            'resource_id': resource.id,
        })

        self.assertEqual(wizard.task_count, 0)
        self.assertEqual(wizard.task_preview, 'No tasks.')
        self.assertEqual(wizard.assigned_submission_count, 0)
        self.assertEqual(wizard.submitted_submission_count, 0)
        self.assertEqual(wizard.finalised_submission_count, 0)

    def _make_auto_assign_fixture(self):
        year = self.env['aps.academic.year'].create({
            'name': 'Auto Assign Year',
            'short_name': 'AAY',
            'start_date': '2026-01-01',
            'end_date': '2026-12-31',
            'is_current': True,
        })
        subject = self.env['aps.subject'].create({'name': 'Auto Assign Subject'})
        class_a = self.env['aps.class'].create({
            'subject_id': subject.id,
            'identifier': 'A',
            'academic_year_id': year.id,
        })
        class_b = self.env['aps.class'].create({
            'subject_id': subject.id,
            'identifier': 'B',
            'academic_year_id': year.id,
        })
        partners = self.env['res.partner'].create([
            {'name': 'Auto Student A', 'is_student': True},
            {'name': 'Auto Student B', 'is_student': True},
            {'name': 'Auto Student C', 'is_student': True},
            {'name': 'Auto Student D', 'is_student': True},
        ])
        students = self.env['aps.student'].create([
            {'partner_id': partner.id} for partner in partners
        ])
        self.env['aps.student.class'].create([
            {'student_id': students[0].id, 'class_id': class_a.id, 'state': 'enrolled'},
            {'student_id': students[0].id, 'class_id': class_b.id, 'state': 'enrolled'},
            {'student_id': students[1].id, 'class_id': class_b.id, 'state': 'enrolled'},
            {'student_id': students[2].id, 'class_id': class_a.id, 'state': 'withdrawn'},
            {'student_id': students[3].id, 'class_id': class_a.id, 'state': 'waiting'},
        ])
        resource = self.env['aps.resources'].create({
            'name': 'Auto Assign Resource',
            'subjects': [(6, 0, [subject.id])],
            'auto_assign_all_students': False,
            'auto_assign_class_ids': [(6, 0, [class_a.id, class_b.id])],
            'auto_assign_student_ids': [(6, 0, [partners[2].id])],
        })
        return resource, class_a, class_b, partners

    def test_auto_assign_combines_class_and_individual_students(self):
        """Class targets and individual targets form one unique student set."""
        resource, _class_a, _class_b, partners = self._make_auto_assign_fixture()

        selected = resource._get_auto_assign_student_partners()

        self.assertEqual(set(selected.ids), {partners[0].id, partners[1].id, partners[2].id})
        self.assertEqual(len(selected), 3)

    def test_auto_assign_empty_targets_do_not_fall_back_to_all_students(self):
        """Disabling all-student mode with no targets selects nobody."""
        resource, _class_a, _class_b, _partners = self._make_auto_assign_fixture()
        resource.write({
            'auto_assign_class_ids': [(5, 0, 0)],
            'auto_assign_student_ids': [(5, 0, 0)],
        })

        self.assertFalse(resource._get_auto_assign_student_partners())

    def test_auto_assign_all_students_mode_is_unchanged(self):
        """All-student mode still uses enrolled classes for resource subjects."""
        resource, _class_a, _class_b, partners = self._make_auto_assign_fixture()
        resource.auto_assign_all_students = True

        selected = resource._get_auto_assign_student_partners()

        self.assertEqual(set(selected.ids), {partners[0].id, partners[1].id})

    def test_auto_assign_excludes_weekends_until_monday(self):
        resource, _class_a, _class_b, _partners = self._make_auto_assign_fixture()
        resource.write({
            'auto_assign_exclude_weekends': True,
            'auto_assign_date': '2026-01-03',
            'auto_assign_frequency': 7,
            'auto_assign_due_days': 3,
        })
        submission_model = self.env['aps.resource.submission']
        domain = [('task_id.resource_id', '=', resource.id)]

        resource._do_auto_assign(date(2026, 1, 3))
        self.assertEqual(resource.auto_assign_date, date(2026, 1, 5))

        resource._do_auto_assign(date(2026, 1, 4))

        self.assertFalse(submission_model.search(domain))

        monday = date(2026, 1, 5)
        resource._do_auto_assign(monday)

        submission = submission_model.search(domain)
        self.assertTrue(submission)
        self.assertEqual(submission.date_assigned, monday)
        self.assertEqual(submission.date_due, monday + timedelta(days=3))
        self.assertEqual(resource.auto_assign_date, monday + timedelta(days=7))

    def test_auto_assign_weekend_behavior_is_unchanged_when_exclusion_disabled(self):
        resource, _class_a, _class_b, _partners = self._make_auto_assign_fixture()
        saturday = date(2026, 1, 3)

        resource._do_auto_assign(saturday)

        submission = self.env['aps.resource.submission'].search([
            ('task_id.resource_id', '=', resource.id),
        ])
        self.assertTrue(submission)
        self.assertEqual(submission.date_assigned, saturday)

    def test_compute_display_name_simple(self):
        """Test that display_name is set correctly for a resource with no parents."""
        resource = self.env['aps.resources'].create({
            'name': 'Test Resource',
        })
        self.assertEqual(resource.display_name, 'Test Resource')

    def test_compute_display_name_with_parent(self):
        """Test that display_name includes parent for a resource with a parent."""
        parent = self.env['aps.resources'].create({
            'name': 'Parent Resource',
        })
        child = self.env['aps.resources'].create({
            'name': 'Child Resource',
            'parent_ids': [(6, 0, [parent.id])],
            'primary_parent_id': parent.id,
        })
        expected = 'Parent Resource 🢒 Child Resource'
        self.assertEqual(child.display_name, expected)

    def test_course_explorer_data_returns_resource_notes_highlight_source(self):
        category = self.env['aps.subject.category'].create({
            'name': 'Course Explorer Category',
        })
        subject = self.env['aps.subject'].create({
            'name': 'Course Explorer Subject',
            'category_id': category.id,
        })
        resource = self.env['aps.resources'].create({
            'name': 'Course Explorer Resource',
            'has_notes': 'yes',
            'notes': '<p>See p123.</p>',
            'show_in_hierarchy': True,
            'subjects': [(6, 0, [subject.id])],
        })

        result = self.env['aps.resources'].get_course_explorer_data(subject.id)

        section = next(
            section for section in result['contentSections']
            if section['id'] == resource.id
        )
        self.assertEqual(section['highlightSourceModel'], 'aps.resources')
        self.assertEqual(section['highlightSourceId'], resource.id)
        self.assertEqual(section['highlightSourceField'], 'notes')

    def test_course_explorer_data_can_defer_section_content(self):
        category = self.env['aps.subject.category'].create({
            'name': 'Deferred Course Explorer Category',
        })
        subject = self.env['aps.subject'].create({
            'name': 'Deferred Course Explorer Subject',
            'category_id': category.id,
        })
        resource = self.env['aps.resources'].create({
            'name': 'Deferred Course Explorer Resource',
            'has_notes': 'yes',
            'notes': '<p>Deferred resource content.</p>',
            'show_in_hierarchy': True,
            'subjects': [(6, 0, [subject.id])],
        })
        other_category = self.env['aps.subject.category'].create({
            'name': 'Other Deferred Course Explorer Category',
        })
        other_subject = self.env['aps.subject'].create({
            'name': 'Other Deferred Course Explorer Subject',
            'category_id': other_category.id,
        })
        other_resource = self.env['aps.resources'].create({
            'name': 'Other Deferred Course Explorer Resource',
            'has_notes': 'yes',
            'notes': '<p>Content from another category.</p>',
            'show_in_hierarchy': True,
            'subjects': [(6, 0, [other_subject.id])],
        })

        result = self.env['aps.resources'].get_course_explorer_data(
            subject.id,
            include_html=False,
        )
        section = next(
            item for item in result['contentSections']
            if item['id'] == resource.id
        )
        content = self.env['aps.resources'].get_course_explorer_section_content(
            subject.id,
            [resource.id],
        )

        self.assertNotIn('html', section)
        self.assertEqual(content[resource.id], '<p>Deferred resource content.</p>')
        self.assertNotIn(other_resource.id, content)

    def test_course_explorer_subjects_and_data_are_limited_to_student_enrolment(self):
        year = self._get_course_explorer_current_year()
        enrolled_subject = self.env['aps.subject'].create({
            'name': 'Course Explorer Enrolled Subject',
        })
        unenrolled_subject = self.env['aps.subject'].create({
            'name': 'Course Explorer Unenrolled Subject',
        })
        enrolled_class = self.env['aps.class'].create({
            'subject_id': enrolled_subject.id,
            'academic_year_id': year.id,
        })
        unenrolled_class = self.env['aps.class'].create({
            'subject_id': unenrolled_subject.id,
            'academic_year_id': year.id,
        })
        partner = self.env['res.partner'].create({
            'name': 'Course Explorer Student',
            'is_student': True,
        })
        student = self.env['aps.student'].create({'partner_id': partner.id})
        self.env['aps.student.class'].create([
            {
                'student_id': student.id,
                'class_id': enrolled_class.id,
                'state': 'enrolled',
            },
            {
                'student_id': student.id,
                'class_id': unenrolled_class.id,
                'state': 'finished',
            },
        ])
        user = self._create_course_explorer_user(
            partner,
            'aps_sis.group_aps_student',
            'course-explorer-student',
        )
        enrolled_resource = self.env['aps.resources'].create({
            'name': 'Enrolled Subject Resource',
            'has_notes': 'yes',
            'notes': '<p>Enrolled content.</p>',
            'show_in_hierarchy': True,
            'subjects': [(6, 0, [enrolled_subject.id])],
        })
        unenrolled_resource = self.env['aps.resources'].create({
            'name': 'Unenrolled Subject Resource',
            'has_notes': 'yes',
            'notes': '<p>Unenrolled content.</p>',
            'show_in_hierarchy': True,
            'subjects': [(6, 0, [unenrolled_subject.id])],
        })

        resources = self.env['aps.resources'].with_user(user)
        subjects = resources.get_course_explorer_subjects()
        data = resources.get_course_explorer_data(
            enrolled_subject.id,
            include_html=False,
        )
        unauthorized_data = resources.get_course_explorer_data(
            unenrolled_subject.id,
            include_html=False,
        )
        unauthorized_content = resources.get_course_explorer_section_content(
            unenrolled_subject.id,
            [unenrolled_resource.id],
        )

        self.assertEqual([item['id'] for item in subjects], [enrolled_subject.id])
        self.assertEqual(subjects[0]['resource_count'], 1)
        self.assertEqual(
            {section['id'] for section in data['contentSections']},
            {enrolled_resource.id},
        )
        self.assertEqual(
            [node['id'] for node in data['tree']],
            [enrolled_resource.id],
        )
        self.assertEqual(unauthorized_data['tree'], [])
        self.assertEqual(unauthorized_data['contentSections'], [])
        self.assertEqual(unauthorized_content, {})

    def test_course_explorer_subjects_include_teacher_and_assistant_classes(self):
        year = self._get_course_explorer_current_year()
        teacher_subject = self.env['aps.subject'].create({
            'name': 'Course Explorer Teacher Subject',
        })
        assistant_subject = self.env['aps.subject'].create({
            'name': 'Course Explorer Assistant Subject',
        })
        other_subject = self.env['aps.subject'].create({
            'name': 'Course Explorer Other Subject',
        })
        partner = self.env['res.partner'].create({
            'name': 'Course Explorer Teacher',
            'is_teacher': True,
        })
        teacher_class = self.env['aps.class'].create({
            'subject_id': teacher_subject.id,
            'academic_year_id': year.id,
            'teacher_ids': [(4, partner.id)],
        })
        assistant_class = self.env['aps.class'].create({
            'subject_id': assistant_subject.id,
            'academic_year_id': year.id,
            'assistant_teacher_ids': [(4, partner.id)],
        })
        self.env['aps.class'].create({
            'subject_id': other_subject.id,
            'academic_year_id': year.id,
        })
        user = self._create_course_explorer_user(
            partner,
            'aps_sis.group_aps_teacher',
            'course-explorer-teacher',
        )
        teacher_resources = self.env['aps.resources'].create([
            {
                'name': 'Teacher Subject Resource',
                'has_notes': 'yes',
                'notes': '<p>Teacher content.</p>',
                'show_in_hierarchy': True,
                'subjects': [(6, 0, [teacher_subject.id])],
            },
            {
                'name': 'Assistant Subject Resource',
                'has_notes': 'yes',
                'notes': '<p>Assistant content.</p>',
                'show_in_hierarchy': True,
                'subjects': [(6, 0, [assistant_subject.id])],
            },
            {
                'name': 'Other Subject Resource',
                'has_notes': 'yes',
                'notes': '<p>Other content.</p>',
                'show_in_hierarchy': True,
                'subjects': [(6, 0, [other_subject.id])],
            },
        ])

        resources = self.env['aps.resources'].with_user(user)
        subjects = resources.get_course_explorer_subjects()
        assistant_data = resources.get_course_explorer_data(
            assistant_subject.id,
            include_html=False,
        )
        unauthorized_data = resources.get_course_explorer_data(
            other_subject.id,
            include_html=False,
        )
        unauthorized_content = resources.get_course_explorer_section_content(
            other_subject.id,
            [teacher_resources[2].id],
        )

        self.assertEqual(
            {item['id'] for item in subjects},
            {teacher_subject.id, assistant_subject.id},
        )
        self.assertEqual(
            {section['id'] for section in assistant_data['contentSections']},
            {teacher_resources[1].id},
        )
        self.assertEqual(
            [node['id'] for node in assistant_data['tree']],
            [teacher_resources[1].id],
        )
        self.assertEqual(unauthorized_data['tree'], [])
        self.assertEqual(unauthorized_data['contentSections'], [])
        self.assertEqual(unauthorized_content, {})

    def test_course_explorer_data_extracts_quiz_id_only_for_quiz_assessments(self):
        category = self.env['aps.subject.category'].create({
            'name': 'Quiz Link Category',
        })
        subject = self.env['aps.subject'].create({
            'name': 'Quiz Link Subject',
            'category_id': category.id,
        })
        parent = self.env['aps.resources'].create({
            'name': 'Quiz Link Section',
            'has_notes': 'yes',
            'notes': '<p>Quiz links.</p>',
            'show_in_hierarchy': True,
            'subjects': [(6, 0, [subject.id])],
        })
        quiz_type = self.env['aps.resource.types'].create({
            'name': 'Quiz',
            'assessment': True,
        })
        other_type = self.env['aps.resource.types'].create({
            'name': 'Quiz Review',
            'assessment': True,
        })
        quiz_resources = self.env['aps.resources'].create([
            {
                'name': 'Linked Quiz',
                'type_id': quiz_type.id,
                'has_question': 'yes',
                'url': 'action:42?quiz_id=123&quiz_token=token',
                'marks': 25,
                'show_in_hierarchy': True,
                'subjects': [(6, 0, [subject.id])],
                'parent_ids': [(6, 0, [parent.id])],
                'primary_parent_id': parent.id,
            },
            {
                'name': 'Malformed Quiz Link',
                'type_id': quiz_type.id,
                'has_question': 'yes',
                'url': 'action:42?quiz_id=invalid',
                'show_in_hierarchy': True,
                'subjects': [(6, 0, [subject.id])],
                'parent_ids': [(6, 0, [parent.id])],
                'primary_parent_id': parent.id,
            },
            {
                'name': 'Other Assessment Type',
                'type_id': other_type.id,
                'has_question': 'yes',
                'url': 'action:42?quiz_id=456',
                'show_in_hierarchy': True,
                'subjects': [(6, 0, [subject.id])],
                'parent_ids': [(6, 0, [parent.id])],
                'primary_parent_id': parent.id,
            },
        ])

        result = self.env['aps.resources'].with_user(
            self._create_course_explorer_manager()
        ).get_course_explorer_data(subject.id)
        section = next(
            section for section in result['contentSections']
            if section['id'] == parent.id
        )
        quizzes = {quiz['id']: quiz for quiz in section['quizzes']}

        self.assertEqual(quizzes[quiz_resources[0].id]['quizId'], 123)
        self.assertEqual(quizzes[quiz_resources[0].id]['outOfMarks'], 25)
        self.assertFalse(quizzes[quiz_resources[1].id]['quizId'])
        self.assertFalse(quizzes[quiz_resources[2].id]['quizId'])

    def test_course_explorer_questions_exclude_hidden_and_no_resources(self):
        category = self.env['aps.subject.category'].create({
            'name': 'Visible Assessment Category',
        })
        subject = self.env['aps.subject'].create({
            'name': 'Visible Assessment Subject',
            'category_id': category.id,
        })
        chapter_tag = self.env['aps.resource.tags'].create({
            'name': 'Ch01',
        })
        section = self.env['aps.resources'].create({
            'name': 'Visible Assessment Section',
            'has_notes': 'yes',
            'notes': '<p>Assessment section.</p>',
            'show_in_hierarchy': True,
            'subjects': [(6, 0, [subject.id])],
            'tag_ids': [(6, 0, [chapter_tag.id])],
        })
        assessment_type = self.env['aps.resource.types'].create({
            'name': 'Visible Assessment',
            'assessment': True,
        })
        child_assessments = self.env['aps.resources'].create([
            {
                'name': 'Visible Child Question',
                'type_id': assessment_type.id,
                'has_question': 'yes',
                'subjects': [(6, 0, [subject.id])],
                'parent_ids': [(4, section.id)],
            },
            {
                'name': 'Hidden Child Question',
                'type_id': assessment_type.id,
                'has_question': 'hidden',
                'subjects': [(6, 0, [subject.id])],
                'parent_ids': [(4, section.id)],
            },
            {
                'name': 'No Question Child',
                'type_id': assessment_type.id,
                'has_question': 'no',
                'subjects': [(6, 0, [subject.id])],
                'parent_ids': [(4, section.id)],
            },
            {
                'name': 'Parent Question Child',
                'type_id': assessment_type.id,
                'has_question': 'use_parent',
                'subjects': [(6, 0, [subject.id])],
                'parent_ids': [(4, section.id)],
            },
        ])
        supporting_assessments = self.env['aps.resources'].create([
            {
                'name': 'Visible Supporting Question',
                'type_id': assessment_type.id,
                'has_question': 'yes',
            },
            {
                'name': 'Hidden Supporting Question',
                'type_id': assessment_type.id,
                'has_question': 'hidden',
            },
            {
                'name': 'No Question Supporting Resource',
                'type_id': assessment_type.id,
                'has_question': 'no',
            },
        ])
        section.supporting_resource_ids = [(6, 0, supporting_assessments.ids)]
        tagged_assessments = self.env['aps.resources'].create([
            {
                'name': 'Visible Tagged Question',
                'type_id': assessment_type.id,
                'has_question': 'yes',
                'subjects': [(6, 0, [subject.id])],
                'tag_ids': [(6, 0, [chapter_tag.id])],
            },
            {
                'name': 'Hidden Tagged Question',
                'type_id': assessment_type.id,
                'has_question': 'hidden',
                'subjects': [(6, 0, [subject.id])],
                'tag_ids': [(6, 0, [chapter_tag.id])],
            },
            {
                'name': 'No Question Tagged Resource',
                'type_id': assessment_type.id,
                'has_question': 'no',
                'subjects': [(6, 0, [subject.id])],
                'tag_ids': [(6, 0, [chapter_tag.id])],
            },
        ])

        result = self.env['aps.resources'].with_user(
            self._create_course_explorer_manager()
        ).get_course_explorer_data(subject.id)
        content_section = next(
            item for item in result['contentSections']
            if item['id'] == section.id
        )

        self.assertCountEqual(
            [question['id'] for question in content_section['quizzes']],
            [
                child_assessments[0].id,
                child_assessments[3].id,
                supporting_assessments[0].id,
                tagged_assessments[0].id,
            ],
        )

    def _create_course_explorer_score_fixture(
        self,
        quiz_scores=(),
        other_scores=(),
        name_suffix='',
    ):
        category = self.env['aps.subject.category'].create({
            'name': f'Assessment Score Category {name_suffix}',
        })
        subject = self.env['aps.subject'].create({
            'name': f'Assessment Score Subject {name_suffix}',
            'category_id': category.id,
        })
        section_resource = self.env['aps.resources'].create({
            'name': f'Assessment Score Section {name_suffix}',
            'has_notes': 'yes',
            'notes': '<p>Assessment score fixture.</p>',
            'show_in_hierarchy': True,
            'subjects': [(6, 0, [subject.id])],
        })
        quiz_type = self.env['aps.resource.types'].create({
            'name': 'Quiz',
            'assessment': True,
        })
        other_type = self.env['aps.resource.types'].create({
            'name': 'Test',
            'assessment': True,
        })
        student = self.env.user.partner_id

        for label, resource_type, scores in (
            ('Quiz', quiz_type, quiz_scores),
            ('Other', other_type, other_scores),
        ):
            for index, score in enumerate(scores):
                assessment = self.env['aps.resources'].create({
                    'name': f'{label} Score Item {index}',
                    'type_id': resource_type.id,
                    'show_in_hierarchy': True,
                    'subjects': [(6, 0, [subject.id])],
                    'parent_ids': [(6, 0, [section_resource.id])],
                    'primary_parent_id': section_resource.id,
                })
                task = self.env['aps.resource.task'].create({
                    'resource_id': assessment.id,
                    'student_id': student.id,
                })
                if score is not None:
                    self.env['aps.resource.submission'].create({
                        'task_id': task.id,
                        'state': 'submitted',
                        'score': score,
                        'out_of_marks': 100,
                    })

        result = self.env['aps.resources'].get_course_explorer_data(subject.id)
        section = next(
            item for item in result['contentSections']
            if item['id'] == section_resource.id
        )
        node = next(
            item for item in result['tree']
            if item['id'] == section_resource.id
        )
        return section, node

    def test_course_explorer_scores_average_quiz_and_other_categories_equally(self):
        section, node = self._create_course_explorer_score_fixture(
            quiz_scores=(90, 50),
            other_scores=(40, 80),
        )

        self.assertEqual(section['quizAvgWeightedResult'], 70.0)
        self.assertEqual(section['otherAvgWeightedResult'], 60.0)
        self.assertEqual(section['avgWeightedResult'], 65.0)
        self.assertTrue(section['hasQuizScore'])
        self.assertTrue(section['hasOtherScore'])
        self.assertTrue(section['hasScore'])
        self.assertEqual(node['avgWeightedResult'], 65.0)
        self.assertEqual(node['quizAvgWeightedResult'], 70.0)
        self.assertEqual(node['otherAvgWeightedResult'], 60.0)

    def test_course_explorer_scores_use_available_category_and_exclude_zero_results(self):
        section, node = self._create_course_explorer_score_fixture(
            quiz_scores=(80,),
            other_scores=(0,),
        )

        self.assertEqual(section['quizAvgWeightedResult'], 80.0)
        self.assertEqual(section['otherAvgWeightedResult'], 0)
        self.assertEqual(section['avgWeightedResult'], 80.0)
        self.assertTrue(section['hasQuizScore'])
        self.assertFalse(section['hasOtherScore'])
        self.assertTrue(node['hasScore'])

    def test_course_explorer_scores_support_other_only_and_hide_missing_scores(self):
        section, node = self._create_course_explorer_score_fixture(
            other_scores=(65,),
        )
        self.assertFalse(section['hasQuizScore'])
        self.assertTrue(section['hasOtherScore'])
        self.assertEqual(section['avgWeightedResult'], 65.0)

        empty_section, empty_node = self._create_course_explorer_score_fixture(
            quiz_scores=(None,),
            other_scores=(None,),
            name_suffix='No Scores',
        )
        self.assertFalse(empty_section['hasQuizScore'])
        self.assertFalse(empty_section['hasOtherScore'])
        self.assertFalse(empty_section['hasScore'])
        self.assertEqual(empty_section['avgWeightedResult'], 0)
        self.assertFalse(empty_node['hasScore'])

    def test_course_explorer_data_includes_matching_chapter_tag_assessments(self):
        category = self.env['aps.subject.category'].create({
            'name': 'Chapter Assessment Category',
        })
        subject = self.env['aps.subject'].create({
            'name': 'Chapter Assessment Subject',
            'category_id': category.id,
        })
        other_subject = self.env['aps.subject'].create({
            'name': 'Other Chapter Assessment Subject',
            'category_id': category.id,
        })
        chapter_tag, other_chapter_tag, finalised_tag, chemistry_tag = self.env[
            'aps.resource.tags'
        ].create([
            {'name': 'Ch01'},
            {'name': 'Ch02'},
            {'name': 'State:Finalised'},
            {'name': 'Chemistry'},
        ])
        chapter = self.env['aps.resources'].create({
            'name': 'Chapter One',
            'has_notes': 'yes',
            'notes': '<p>Chapter one notes.</p>',
            'show_in_hierarchy': True,
            'subjects': [(6, 0, [subject.id])],
            'tag_ids': [(6, 0, [chapter_tag.id, chemistry_tag.id])],
        })
        assessment_type = self.env['aps.resource.types'].create({
            'name': 'Chapter Quiz',
            'assessment': True,
        })
        non_assessment_type = self.env['aps.resource.types'].create({
            'name': 'Chapter Resource',
            'assessment': False,
        })
        assessments = self.env['aps.resources'].create([
            {
                'name': 'Matching Chapter Assessment',
                'description': 'Exercise for chapter one.',
                'type_id': assessment_type.id,
                'has_question': 'yes',
                'subjects': [(6, 0, [subject.id])],
                'tag_ids': [(6, 0, [chapter_tag.id])],
            },
            {
                'name': 'Finalised Chapter Assessment',
                'type_id': assessment_type.id,
                'subjects': [(6, 0, [subject.id])],
                'tag_ids': [(6, 0, [chapter_tag.id, finalised_tag.id])],
            },
            {
                'name': 'Different Chapter Assessment',
                'type_id': assessment_type.id,
                'subjects': [(6, 0, [subject.id])],
                'tag_ids': [(6, 0, [other_chapter_tag.id])],
            },
            {
                'name': 'Different Subject Assessment',
                'type_id': assessment_type.id,
                'subjects': [(6, 0, [other_subject.id])],
                'tag_ids': [(6, 0, [chapter_tag.id])],
            },
            {
                'name': 'Non-assessment Chapter Resource',
                'type_id': non_assessment_type.id,
                'subjects': [(6, 0, [subject.id])],
                'tag_ids': [(6, 0, [chapter_tag.id])],
            },
            {
                'name': 'Chemistry-tagged Assessment',
                'type_id': assessment_type.id,
                'subjects': [(6, 0, [subject.id])],
                'tag_ids': [(6, 0, [chemistry_tag.id])],
            },
        ])

        result = self.env['aps.resources'].with_user(
            self._create_course_explorer_manager()
        ).get_course_explorer_data(subject.id)
        section = next(
            section for section in result['contentSections']
            if section['id'] == chapter.id
        )

        self.assertEqual(
            [quiz['id'] for quiz in section['quizzes']],
            [assessments[0].id],
        )
        self.assertEqual(
            section['quizzes'][0]['description'],
            'Exercise for chapter one.',
        )

    def test_course_explorer_data_returns_inherited_notes_highlight_source(self):
        category = self.env['aps.subject.category'].create({
            'name': 'Inherited Course Explorer Category',
        })
        subject = self.env['aps.subject'].create({
            'name': 'Inherited Course Explorer Subject',
            'category_id': category.id,
        })
        parent = self.env['aps.resources'].create({
            'name': 'Course Explorer Parent',
            'has_notes': 'yes',
            'notes': '<p>Parent notes with p123.</p>',
            'show_in_hierarchy': True,
            'subjects': [(6, 0, [subject.id])],
        })
        child = self.env['aps.resources'].create({
            'name': 'Course Explorer Child',
            'has_notes': 'use_parent',
            'show_in_hierarchy': True,
            'parent_ids': [(6, 0, [parent.id])],
            'primary_parent_id': parent.id,
            'subjects': [(6, 0, [subject.id])],
        })

        result = self.env['aps.resources'].get_course_explorer_data(subject.id)

        section = next(
            section for section in result['contentSections']
            if section['id'] == child.id
        )
        self.assertEqual(section['highlightSourceModel'], 'aps.resources')
        self.assertEqual(section['highlightSourceId'], parent.id)
        self.assertEqual(section['highlightSourceField'], 'notes')

    def test_course_explorer_progress_aggregates_resource_and_quiz_components(self):
        student = self.env.user.partner_id
        parent = self.env['aps.resources'].create({
            'name': 'Progress Parent',
            'has_notes': 'no',
            'show_in_hierarchy': True,
        })
        completed_child = self.env['aps.resources'].create({
            'name': 'Completed Progress Child',
            'has_notes': 'yes',
            'show_in_hierarchy': True,
            'parent_ids': [(6, 0, [parent.id])],
        })
        quiz_child = self.env['aps.resources'].create({
            'name': 'Quiz Progress Child',
            'has_notes': 'yes',
            'show_in_hierarchy': True,
            'parent_ids': [(6, 0, [parent.id])],
        })
        task = self.env['aps.resource.task'].create({
            'resource_id': completed_child.id,
            'student_id': student.id,
        })
        self.env['aps.resource.submission'].create({
            'task_id': task.id,
            'state': 'submitted',
            'is_course_explorer': True,
        })

        resources = parent | completed_child | quiz_child
        quiz_progress = {
            parent.id: {
                'quizProgress': 0.0,
                'quizQuestionCount': 0,
            },
            completed_child.id: {
                'quizProgress': 25.0,
                'quizQuestionCount': 10,
            },
            quiz_child.id: {
                'quizProgress': 10.0,
                'quizQuestionCount': 10,
            },
        }
        with patch.object(
            type(resources),
            '_get_course_explorer_quiz_progress',
            autospec=True,
            return_value=quiz_progress,
        ):
            progress = resources._get_course_explorer_progress_data(
                resources,
                student.id,
            )

        self.assertEqual(progress[completed_child.id]['progress'], 75.0)
        self.assertEqual(progress[completed_child.id]['manualProgress'], 50.0)
        self.assertEqual(progress[completed_child.id]['quizProgress'], 25.0)
        self.assertEqual(progress[quiz_child.id]['progress'], 10.0)
        self.assertEqual(progress[parent.id]['progress'], 42.5)
        self.assertEqual(progress[parent.id]['manualProgress'], 25.0)
        self.assertEqual(progress[parent.id]['quizProgress'], 17.5)
        self.assertEqual(
            progress[parent.id]['manualProgress'] + progress[parent.id]['quizProgress'],
            progress[parent.id]['progress'],
        )

    def test_course_explorer_assessment_display_name_includes_past_paper(self):
        paper_type = self.env['aps.resource.types'].create({
            'name': 'Past Paper',
        })
        section_type = self.env['aps.resource.types'].create({
            'name': 'Paper Section',
        })
        question_type = self.env['aps.resource.types'].create({
            'name': 'Question (Past Paper)',
            'assessment': True,
        })
        other_question_type = self.env['aps.resource.types'].create({
            'name': 'Question (Practice)',
            'assessment': True,
        })
        paper = self.env['aps.resources'].create({
            'name': '4CP-02-202011',
            'type_id': paper_type.id,
            'show_in_hierarchy': True,
        })
        section = self.env['aps.resources'].create({
            'name': 'Section 2',
            'type_id': section_type.id,
            'has_notes': 'yes',
            'notes': '<p>Questions.</p>',
            'show_in_hierarchy': True,
            'parent_ids': [(6, 0, [paper.id])],
            'primary_parent_id': paper.id,
        })
        question = self.env['aps.resources'].create({
            'name': 'Q2a.i',
            'type_id': question_type.id,
            'has_question': 'yes',
            'show_in_hierarchy': True,
            'parent_ids': [(6, 0, [section.id])],
            'primary_parent_id': section.id,
        })
        other_question = self.env['aps.resources'].create({
            'name': 'Practice question',
            'type_id': other_question_type.id,
            'has_question': 'yes',
            'show_in_hierarchy': True,
            'parent_ids': [(6, 0, [section.id])],
            'primary_parent_id': section.id,
        })
        fallback_section = self.env['aps.resources'].create({
            'name': 'Practice Section',
            'type_id': section_type.id,
            'has_notes': 'yes',
            'notes': '<p>Practice questions.</p>',
            'show_in_hierarchy': True,
        })
        question_without_paper = self.env['aps.resources'].create({
            'name': 'Q1b',
            'type_id': question_type.id,
            'has_question': 'yes',
            'show_in_hierarchy': True,
            'parent_ids': [(6, 0, [fallback_section.id])],
            'primary_parent_id': fallback_section.id,
        })

        result = self.env['aps.resources'].with_user(
            self._create_course_explorer_manager()
        ).get_course_explorer_data()
        sections = {section['id']: section for section in result['contentSections']}
        assessments = {
            item['id']: item
            for result_section in (sections[section.id], sections[fallback_section.id])
            for item in result_section['quizzes']
        }

        self.assertEqual(assessments[question.id]['name'], 'Q2a.i')
        self.assertEqual(
            assessments[question.id]['displayName'],
            '4CP-02-202011 > Section 2 > Q2a.i',
        )
        self.assertEqual(
            assessments[other_question.id]['displayName'],
            'Practice question',
        )
        self.assertEqual(
            assessments[question_without_paper.id]['displayName'],
            'Q1b',
        )

    def test_course_explorer_includes_only_non_assessment_supporting_links(self):
        resource_type = self.env['aps.resource.types'].create({
            'name': 'Reference',
        })
        assessment_type = self.env['aps.resource.types'].create({
            'name': 'Quiz',
            'assessment': True,
        })
        section = self.env['aps.resources'].create({
            'name': 'Course Section',
            'has_notes': 'yes',
            'notes': '<p>Course notes.</p>',
            'show_in_hierarchy': True,
        })
        reference = self.env['aps.resources'].create({
            'name': 'Reference Sheet',
            'type_id': resource_type.id,
            'url': 'https://example.com/reference',
        })
        quiz = self.env['aps.resources'].create({
            'name': 'Practice Quiz',
            'type_id': assessment_type.id,
            'url': 'https://example.com/quiz',
        })
        section.write({
            'supporting_resource_ids': [(6, 0, [reference.id, quiz.id])],
        })

        result = self.env['aps.resources'].get_course_explorer_data()
        content_section = next(
            item for item in result['contentSections']
            if item['id'] == section.id
        )

        self.assertEqual(
            [link['id'] for link in content_section['supportingResources']],
            [reference.id],
        )

    def test_course_explorer_shows_tagged_direct_child_as_link_only(self):
        category = self.env['aps.subject.category'].create({
            'name': 'Course Explorer Link-Only Category',
        })
        subject = self.env['aps.subject'].create({
            'name': 'Course Explorer Link-Only Subject',
            'category_id': category.id,
        })
        tag = self.env['aps.resource.tags'].create({
            'name': 'Include in Course Explorer',
        })
        section = self.env['aps.resources'].create({
            'name': 'Course Explorer Link-Only Section',
            'has_notes': 'yes',
            'notes': '<p>Section notes.</p>',
            'show_in_hierarchy': True,
            'subjects': [(6, 0, [subject.id])],
        })
        link_only_child = self.env['aps.resources'].create({
            'name': 'Course Explorer Link-Only Resource',
            'has_notes': 'yes',
            'notes': '<p>This should not become a section.</p>',
            'show_in_hierarchy': True,
            'subjects': [(6, 0, [subject.id])],
            'parent_ids': [(4, section.id)],
            'url': 'https://example.com/link-only',
            'tag_ids': [(4, tag.id)],
        })
        notes_only_child = self.env['aps.resources'].create({
            'name': 'Course Explorer Notes-Only Link',
            'has_notes': 'yes',
            'has_question': 'no',
            'notes': '<p>Notes-only link content.</p>',
            'show_in_hierarchy': True,
            'subjects': [(6, 0, [subject.id])],
            'parent_ids': [(4, section.id)],
            'tag_ids': [(4, tag.id)],
        })
        regular_child = self.env['aps.resources'].create({
            'name': 'Course Explorer Regular Child',
            'has_notes': 'yes',
            'notes': '<p>This remains a section.</p>',
            'show_in_hierarchy': True,
            'subjects': [(6, 0, [subject.id])],
            'parent_ids': [(4, section.id)],
        })

        result = self.env['aps.resources'].get_course_explorer_data(subject.id)
        content_section = next(
            item for item in result['contentSections']
            if item['id'] == section.id
        )

        self.assertEqual(
            [node['id'] for node in result['tree'][0]['children']],
            [regular_child.id],
        )
        self.assertNotIn(
            link_only_child.id,
            [item['id'] for item in result['contentSections']],
        )
        self.assertCountEqual(
            [link['id'] for link in content_section['supportingResources']],
            [link_only_child.id, notes_only_child.id],
        )
        notes_link = next(
            link for link in content_section['supportingResources']
            if link['id'] == notes_only_child.id
        )
        self.assertEqual(notes_link['link_type'], 'notes')
        self.assertEqual(
            next(
                link for link in content_section['supportingResources']
                if link['id'] == link_only_child.id
            )['url'],
            'https://example.com/link-only',
        )

    def test_course_explorer_data_keeps_parent_notes_before_child_headings(self):
        category = self.env['aps.subject.category'].create({
            'name': 'Parent Prefix Category',
        })
        subject = self.env['aps.subject'].create({
            'name': 'Parent Prefix Subject',
            'category_id': category.id,
        })
        parent = self.env['aps.resources'].create({
            'name': 'Unit 1',
            'has_notes': 'yes',
            'notes': (
                '<p>Introductory image and notes.</p>'
                '<h2>Chapter 1.1</h2><p>Chapter content.</p>'
            ),
            'show_in_hierarchy': True,
            'subjects': [(6, 0, [subject.id])],
        })
        child = self.env['aps.resources'].create({
            'name': 'Chapter 1.1',
            'has_notes': 'use_parent',
            'show_in_hierarchy': True,
            'parent_ids': [(6, 0, [parent.id])],
            'primary_parent_id': parent.id,
            'subjects': [(6, 0, [subject.id])],
        })

        result = self.env['aps.resources'].get_course_explorer_data(subject.id)
        sections = {section['id']: section for section in result['contentSections']}

        self.assertEqual(
            sections[parent.id]['html'],
            '<p>Introductory image and notes.</p>',
        )
        self.assertFalse(sections[parent.id]['headingOnly'])
        self.assertIn('Chapter content.', str(sections[child.id]['html']))

    def test_course_explorer_data_hides_embedded_table_of_contents(self):
        category = self.env['aps.subject.category'].create({
            'name': 'Table of Contents Category',
        })
        subject = self.env['aps.subject'].create({
            'name': 'Table of Contents Subject',
            'category_id': category.id,
        })
        resource = self.env['aps.resources'].create({
            'name': 'Resource with TOC',
            'has_notes': 'yes',
            'notes': (
                '<div data-embedded="tableOfContent" data-oe-version="1.1"></div>'
                '<p>Visible resource content.</p>'
            ),
            'show_in_hierarchy': True,
            'subjects': [(6, 0, [subject.id])],
        })

        result = self.env['aps.resources'].get_course_explorer_data(subject.id)
        section = next(
            section for section in result['contentSections']
            if section['id'] == resource.id
        )

        self.assertNotIn('data-embedded="tableOfContent"', str(section['html']))
        self.assertIn('Visible resource content.', str(section['html']))

    def test_breadcrumb_last_pill_has_parent_id(self):
        """The second-to-last breadcrumb entry provides the parent_id used
        to query siblings from the frontend widget."""
        parent = self.env['aps.resources'].create({'name': 'Parent'})
        child = self.env['aps.resources'].create({
            'name': 'Child',
            'parent_ids': [(6, 0, [parent.id])],
            'primary_parent_id': parent.id,
        })
        bc = child.display_name_breadcrumb
        self.assertIsInstance(bc, list)
        self.assertEqual(len(bc), 2)
        # Second-to-last entry should carry the parent's id
        self.assertEqual(bc[-2]['id'], parent.id)
        # Last entry should carry the child's id
        self.assertEqual(bc[-1]['id'], child.id)

    def test_sibling_resources_query(self):
        """Resources that share the same parent (via parent_ids) are siblings.
        The frontend fetches siblings with domain [('parent_ids', 'in', [parent_id])].
        Verify that this domain returns the expected siblings and excludes others."""
        parent = self.env['aps.resources'].create({'name': 'Parent'})
        sibling_a = self.env['aps.resources'].create({
            'name': 'Sibling A',
            'parent_ids': [(6, 0, [parent.id])],
            'primary_parent_id': parent.id,
        })
        sibling_b = self.env['aps.resources'].create({
            'name': 'Sibling B',
            'parent_ids': [(6, 0, [parent.id])],
            'primary_parent_id': parent.id,
        })
        unrelated = self.env['aps.resources'].create({'name': 'Unrelated'})

        # The domain the frontend widget uses to fetch siblings
        siblings = self.env['aps.resources'].search(
            [('parent_ids', 'in', [parent.id])]
        )
        self.assertIn(sibling_a, siblings)
        self.assertIn(sibling_b, siblings)
        self.assertNotIn(unrelated, siblings)
        self.assertNotIn(parent, siblings)

    def test_sibling_list_excludes_self(self):
        """The current resource must not appear in its own sibling dropdown."""
        parent = self.env['aps.resources'].create({'name': 'Parent'})
        current = self.env['aps.resources'].create({
            'name': 'Current',
            'parent_ids': [(6, 0, [parent.id])],
            'primary_parent_id': parent.id,
        })
        self.env['aps.resources'].create({
            'name': 'Other',
            'parent_ids': [(6, 0, [parent.id])],
            'primary_parent_id': parent.id,
        })

        all_children = self.env['aps.resources'].search(
            [('parent_ids', 'in', [parent.id])]
        )
        # Simulating the frontend exclusion of the current record
        siblings = all_children.filtered(lambda r: r.id != current.id)
        self.assertNotIn(current, siblings)
        self.assertEqual(len(siblings), 1)

    def test_root_resource_has_no_parent_in_breadcrumb(self):
        """A root resource (no parents) has a single-entry breadcrumb.
        The frontend should not show the dropdown caret in this case."""
        root = self.env['aps.resources'].create({'name': 'Root'})
        bc = root.display_name_breadcrumb
        # A single-entry breadcrumb means parentId is falsy in the widget
        self.assertEqual(len(bc), 1, "Root breadcrumb must have exactly one entry")

    # --- Share URL tests ---

    def test_share_token_auto_generated_on_create(self):
        """A new resource must have a share_token set automatically."""
        resource = self.env['aps.resources'].create({'name': 'Shareable Resource'})
        self.assertTrue(resource.share_token, "share_token must be set on create")

    def test_share_token_is_unique(self):
        """Each new resource receives a distinct share_token."""
        r1 = self.env['aps.resources'].create({'name': 'Resource 1'})
        r2 = self.env['aps.resources'].create({'name': 'Resource 2'})
        self.assertNotEqual(r1.share_token, r2.share_token)

    def test_share_url_contains_token(self):
        """share_url includes the share_token as a path component."""
        resource = self.env['aps.resources'].create({'name': 'Shared'})
        self.assertIn(resource.share_token, resource.share_url)
        self.assertIn('/resource/share/', resource.share_url)

    def test_share_token_not_copied_on_duplicate(self):
        """Duplicating a resource must generate a new, distinct share_token."""
        original = self.env['aps.resources'].create({'name': 'Original'})
        copy = original.copy()
        self.assertTrue(copy.share_token, "Copied resource must have a share_token")
        self.assertNotEqual(original.share_token, copy.share_token)

    def test_action_generate_share_token_changes_token(self):
        """action_generate_share_token must replace the token with a new UUID."""
        resource = self.env['aps.resources'].create({'name': 'Regen Test'})
        old_token = resource.share_token
        resource.action_generate_share_token()
        self.assertNotEqual(resource.share_token, old_token)
        self.assertTrue(resource.share_token)

    def test_action_generate_share_token_updates_share_url(self):
        """After regenerating the token the share_url reflects the new token."""
        resource = self.env['aps.resources'].create({'name': 'URL Regen'})
        old_url = resource.share_url
        resource.action_generate_share_token()
        self.assertNotEqual(resource.share_url, old_url)
        self.assertIn(resource.share_token, resource.share_url)

    def test_share_token_lookup(self):
        """The controller domain [('share_token', '=', token)] resolves correctly."""
        resource = self.env['aps.resources'].create({'name': 'Lookup Test'})
        found = self.env['aps.resources'].sudo().search(
            [('share_token', '=', resource.share_token)], limit=1
        )
        self.assertEqual(found, resource)

    def test_invalid_share_token_returns_no_record(self):
        """An unknown token must not match any resource."""
        found = self.env['aps.resources'].sudo().search(
            [('share_token', '=', 'invalid-token-that-does-not-exist')], limit=1
        )
        self.assertFalse(found)

    # --- Display name edge-case tests ---

    def _make_chain(self, *names):
        """Helper: create a resource chain and return all records.

        ``_make_chain('A', 'B', 'C')`` creates three resources where
        B's primary parent is A and C's primary parent is B.
        Returns a list of records ``[A, B, C]``.
        """
        records = []
        parent = None
        for name in names:
            vals = {'name': name}
            if parent:
                vals['parent_ids'] = [(6, 0, [parent.id])]
                vals['primary_parent_id'] = parent.id
            rec = self.env['aps.resources'].create(vals)
            records.append(rec)
            parent = rec
        return records

    def test_display_name_no_false_overlap_ict_textbook(self):
        """ICT > Textbook must NOT strip the leading 'T' from Textbook.

        Regression: the overlap detector matched the last char of 'ICT'
        with the first char of 'Textbook', producing 'ICT 🢒 extbook'.
        """
        parent, child = self._make_chain('ICT', 'Textbook')
        self.assertEqual(child.display_name, 'ICT 🢒 Textbook')

    def test_display_name_three_level_chain(self):
        """A three-level chain should concatenate all ancestors."""
        gp, p, c = self._make_chain('Year 10', 'Math', 'Algebra')
        self.assertEqual(c.display_name, 'Year 10 🢒 Math 🢒 Algebra')

    def test_display_name_bracket_dedup(self):
        """Bracketed text matching the parent should be removed from child."""
        parent, child = self._make_chain('Year 10 Math', 'Equations (Year 10 Math)')
        self.assertIn('Equations', child.display_name)
        # The bracketed '(Year 10 Math)' should be stripped
        self.assertNotIn('(Year 10 Math)', child.display_name)

    def test_display_name_leading_word_dedup(self):
        """Leading words in the child that appear in the parent's last segment
        should be removed to avoid redundancy."""
        parent, child = self._make_chain('Ch 14: File Management', 'File Management Video Overview')
        # 'File Management' duplicates the parent tail — only 'Video Overview' should remain
        self.assertIn('Video Overview', child.display_name)
        # Should not have double "File Management"
        count = child.display_name.count('File Management')
        self.assertEqual(count, 1, f"'File Management' appears {count} times in '{child.display_name}'")

    def test_display_name_no_overlap_short_names(self):
        """Short parent names must not corrupt short child names."""
        cases = [
            ('A', 'B', 'A 🢒 B'),
            ('AB', 'CD', 'AB 🢒 CD'),
            ('IT', 'Tasks', 'IT 🢒 Tasks'),
        ]
        for pname, cname, expected in cases:
            parent, child = self._make_chain(pname, cname)
            self.assertEqual(
                child.display_name, expected,
                f"Chain '{pname}' > '{cname}' gave '{child.display_name}', expected '{expected}'",
            )

    def test_display_name_identical_parent_child(self):
        """When parent and child have the same name, the child display_name
        should still include the parent (no empty segment)."""
        parent, child = self._make_chain('Topic A', 'Topic A')
        # The overlap logic should collapse but the parent must still appear
        self.assertTrue(child.display_name.startswith('Topic A'))

    def test_display_name_real_overlap(self):
        """A genuine word-boundary overlap should be collapsed.

        E.g. parent 'Year 10 Intro' and child 'Intro to Functions' overlap on
        the full word 'Intro'.
        """
        parent, child = self._make_chain('Year 10 Intro', 'Intro to Functions')
        self.assertIn('Year 10 Intro', child.display_name)
        self.assertIn('to Functions', child.display_name)
        self.assertEqual(child.display_name.count('Intro'), 1)

    def test_display_name_no_partial_word_overlap(self):
        """Mid-word overlaps must NOT be collapsed.

        'Alge' at end of parent overlaps start of 'Algebra' but breaks
        mid-word — both segments should appear in full.
        """
        parent, child = self._make_chain('Intro to Alge', 'Algebra Basics')
        self.assertEqual(child.display_name, 'Intro to Alge 🢒 Algebra Basics')

    # --- Custom name submission resolution tests ---

    def test_resolve_names_no_custom_name(self):
        """Without custom names, _resolve_submission_names uses default names
        with the standard overlap-removal algorithm."""
        exam, q1, q1a = self._make_chain('Exam1', 'Q1', 'Q1a')
        resources = exam | q1 | q1a
        name_map = resources._resolve_submission_names(exam)
        self.assertEqual(name_map[exam.id], 'Exam1')
        self.assertIn('Q1', name_map[q1.id])
        self.assertIn('a', name_map[q1a.id])

    def test_resolve_names_custom_name_on_direct_child(self):
        """A custom name on a parent→child link replaces the child's name
        in the submission name."""
        exam2 = self.env['aps.resources'].create({'name': 'Exam2'})
        q5 = self.env['aps.resources'].create({
            'name': 'Q5',
            'parent_ids': [(6, 0, [exam2.id])],
            'primary_parent_id': exam2.id,
        })
        # Set custom name: under Exam2, Q5 is known as Q1
        self.env['aps.resource.custom.name'].create({
            'parent_resource_id': exam2.id,
            'resource_id': q5.id,
            'custom_name': 'Q1',
        })
        resources = exam2 | q5
        name_map = resources._resolve_submission_names(exam2)
        self.assertEqual(name_map[exam2.id], 'Exam2')
        self.assertEqual(name_map[q5.id], 'Exam2 🢒 Q1')

    def test_resolve_names_custom_name_cascades_to_grandchild(self):
        """A custom name on Exam2→Q5 should cascade so Q5a becomes Q1a
        (prefix substitution + overlap-removal).

        Tree: Exam2 > Q5 (custom=Q1) > Q5a → expects Exam2 > Q1 > Q1a
        """
        exam2 = self.env['aps.resources'].create({'name': 'Exam2'})
        q5 = self.env['aps.resources'].create({
            'name': 'Q5',
            'parent_ids': [(6, 0, [exam2.id])],
            'primary_parent_id': exam2.id,
        })
        q5a = self.env['aps.resources'].create({
            'name': 'Q5a',
            'parent_ids': [(6, 0, [q5.id])],
            'primary_parent_id': q5.id,
        })
        self.env['aps.resource.custom.name'].create({
            'parent_resource_id': exam2.id,
            'resource_id': q5.id,
            'custom_name': 'Q1',
        })
        resources = exam2 | q5 | q5a
        name_map = resources._resolve_submission_names(exam2)
        self.assertEqual(name_map[exam2.id], 'Exam2')
        self.assertEqual(name_map[q5.id], 'Exam2 🢒 Q1')
        # Q5a → prefix Q5 substituted to Q1 → Q1a, then overlap removal with "Exam2 🢒 Q1"
        self.assertIn('Q1', name_map[q5a.id],
                       "Grandchild must reference Q1 (the cascaded custom name)")
        self.assertNotIn('Q5', name_map[q5a.id],
                          "Original name Q5 must not appear in grandchild submission name")

    def test_resolve_names_deep_cascade(self):
        """Custom name cascades three levels deep: Q5 > Q5a > Q5a.i

        With custom name Q1 on Q5:
        - Q5 → Q1
        - Q5a → Q1a (prefix substitution)
        - Q5a.i → Q1a.i (prefix substitution)
        """
        exam2 = self.env['aps.resources'].create({'name': 'Exam2'})
        q5 = self.env['aps.resources'].create({
            'name': 'Q5',
            'parent_ids': [(6, 0, [exam2.id])],
            'primary_parent_id': exam2.id,
        })
        q5a = self.env['aps.resources'].create({
            'name': 'Q5a',
            'parent_ids': [(6, 0, [q5.id])],
            'primary_parent_id': q5.id,
        })
        q5ai = self.env['aps.resources'].create({
            'name': 'Q5a.i',
            'parent_ids': [(6, 0, [q5a.id])],
            'primary_parent_id': q5a.id,
        })
        self.env['aps.resource.custom.name'].create({
            'parent_resource_id': exam2.id,
            'resource_id': q5.id,
            'custom_name': 'Q1',
        })
        resources = exam2 | q5 | q5a | q5ai
        name_map = resources._resolve_submission_names(exam2)
        # Verify no descendant references "Q5"
        for res in [q5, q5a, q5ai]:
            self.assertNotIn('Q5', name_map[res.id],
                             f"Resource '{res.name}': found Q5 in '{name_map[res.id]}' — "
                             f"custom name Q1 should have cascaded")
        # Verify the custom name prefix appears throughout
        self.assertIn('Q1', name_map[q5.id])
        self.assertIn('Q1', name_map[q5a.id])
        self.assertIn('Q1', name_map[q5ai.id])

    def test_resolve_names_custom_top_level_name(self):
        """Passing a custom top_level_name overrides the top-level resource's
        display name in all generated submission names."""
        exam, q1 = self._make_chain('Exam1', 'Q1')
        resources = exam | q1
        name_map = resources._resolve_submission_names(exam, top_level_name='Final Exam')
        self.assertEqual(name_map[exam.id], 'Final Exam')
        self.assertIn('Final Exam', name_map[q1.id])

    def test_resolve_names_no_custom_uses_default(self):
        """Without any custom names, children use their original names
        (same as display_name overlap-removal logic)."""
        parent = self.env['aps.resources'].create({'name': 'Math'})
        child = self.env['aps.resources'].create({
            'name': 'Algebra',
            'parent_ids': [(6, 0, [parent.id])],
            'primary_parent_id': parent.id,
        })
        resources = parent | child
        name_map = resources._resolve_submission_names(parent)
        self.assertEqual(name_map[parent.id], 'Math')
        self.assertEqual(name_map[child.id], 'Math 🢒 Algebra')

    def test_resolve_names_out_of_order_resources(self):
        """Resources may not be in tree order. The algorithm must still
        correctly resolve names regardless of recordset iteration order."""
        exam = self.env['aps.resources'].create({'name': 'Exam'})
        q1 = self.env['aps.resources'].create({
            'name': 'Q1',
            'parent_ids': [(6, 0, [exam.id])],
            'primary_parent_id': exam.id,
        })
        q1a = self.env['aps.resources'].create({
            'name': 'Q1a',
            'parent_ids': [(6, 0, [q1.id])],
            'primary_parent_id': q1.id,
        })
        # Deliberately pass in reverse order
        resources = q1a | q1 | exam
        name_map = resources._resolve_submission_names(exam)
        self.assertEqual(name_map[exam.id], 'Exam')
        self.assertIn('Q1', name_map[q1.id])
        self.assertIn('a', name_map[q1a.id])

    # --- Subject/tag copy from parent tests ---

    def _make_subject(self, name):
        """Helper: create an aps.subject record."""
        return self.env['aps.subject'].create({'name': name})

    def _make_tag(self, name):
        """Helper: create an aps.resource.tags record."""
        return self.env['aps.resource.tags'].create({'name': name})

    def test_create_linked_resource_copies_subjects_from_parent(self):
        """Creating a resource with parent_ids should copy parent subjects."""
        subject = self._make_subject('Mathematics')
        parent = self.env['aps.resources'].create({
            'name': 'Parent',
            'subjects': [(6, 0, [subject.id])],
        })
        child = self.env['aps.resources'].create({
            'name': 'Child',
            'parent_ids': [(6, 0, [parent.id])],
            'primary_parent_id': parent.id,
        })
        self.assertIn(subject, child.subjects)

    def test_create_linked_resource_copies_tags_from_parent(self):
        """Creating a resource with parent_ids should copy parent tags."""
        tag = self._make_tag('revision')
        parent = self.env['aps.resources'].create({
            'name': 'Parent',
            'tag_ids': [(6, 0, [tag.id])],
        })
        child = self.env['aps.resources'].create({
            'name': 'Child',
            'parent_ids': [(6, 0, [parent.id])],
            'primary_parent_id': parent.id,
        })
        self.assertIn(tag, child.tag_ids)

    def test_create_supporting_resource_copies_subjects_from_parent(self):
        """Creating a resource with supporting_parent_ids copies parent subjects."""
        subject = self._make_subject('Science')
        parent = self.env['aps.resources'].create({
            'name': 'Parent',
            'subjects': [(6, 0, [subject.id])],
        })
        child = self.env['aps.resources'].create({
            'name': 'Supporting Child',
            'supporting_parent_ids': [(6, 0, [parent.id])],
        })
        self.assertIn(subject, child.subjects)

    def test_create_preserves_explicit_subjects(self):
        """If subjects are explicitly provided at create time, they take priority."""
        parent_subject = self._make_subject('English')
        child_subject = self._make_subject('Art')
        parent = self.env['aps.resources'].create({
            'name': 'Parent',
            'subjects': [(6, 0, [parent_subject.id])],
        })
        child = self.env['aps.resources'].create({
            'name': 'Child',
            'parent_ids': [(6, 0, [parent.id])],
            'primary_parent_id': parent.id,
            'subjects': [(6, 0, [child_subject.id])],
        })
        # Explicitly set subjects should be respected (parent's should not override)
        self.assertIn(child_subject, child.subjects)

    def test_write_linking_existing_resource_copies_subjects(self):
        """Linking an existing resource to a parent via write copies parent subjects."""
        subject = self._make_subject('History')
        parent = self.env['aps.resources'].create({
            'name': 'Parent',
            'subjects': [(6, 0, [subject.id])],
        })
        child = self.env['aps.resources'].create({'name': 'Child'})
        self.assertNotIn(subject, child.subjects)

        child.write({'parent_ids': [(4, parent.id)]})

        self.assertIn(subject, child.subjects)

    def test_write_linking_existing_resource_copies_tags(self):
        """Linking an existing resource to a parent via write copies parent tags."""
        tag = self._make_tag('homework')
        parent = self.env['aps.resources'].create({
            'name': 'Parent',
            'tag_ids': [(6, 0, [tag.id])],
        })
        child = self.env['aps.resources'].create({'name': 'Child'})
        self.assertNotIn(tag, child.tag_ids)

        child.write({'parent_ids': [(4, parent.id)]})

        self.assertIn(tag, child.tag_ids)

    def test_write_linking_merges_existing_subjects(self):
        """When a child already has subjects and is linked to a parent, parent
        subjects are merged in (not replaced)."""
        existing_subject = self._make_subject('PE')
        parent_subject = self._make_subject('Health')
        parent = self.env['aps.resources'].create({
            'name': 'Parent',
            'subjects': [(6, 0, [parent_subject.id])],
        })
        child = self.env['aps.resources'].create({
            'name': 'Child',
            'subjects': [(6, 0, [existing_subject.id])],
        })
        child.write({'parent_ids': [(4, parent.id)]})

        self.assertIn(existing_subject, child.subjects)
        self.assertIn(parent_subject, child.subjects)

    def test_write_supporting_link_copies_subjects(self):
        """Linking via supporting_parent_ids on write also copies subjects."""
        subject = self._make_subject('Music')
        parent = self.env['aps.resources'].create({
            'name': 'Parent',
            'subjects': [(6, 0, [subject.id])],
        })
        child = self.env['aps.resources'].create({'name': 'Supporting Child'})

        child.write({'supporting_parent_ids': [(4, parent.id)]})

        self.assertIn(subject, child.subjects)

    def test_parent_subject_change_does_not_update_child(self):
        """After the initial copy, changing the parent's subjects must NOT
        automatically update the child (no ongoing synchronisation)."""
        subject_a = self._make_subject('Geography')
        subject_b = self._make_subject('Civics')
        parent = self.env['aps.resources'].create({
            'name': 'Parent',
            'subjects': [(6, 0, [subject_a.id])],
        })
        child = self.env['aps.resources'].create({
            'name': 'Child',
            'parent_ids': [(6, 0, [parent.id])],
            'primary_parent_id': parent.id,
        })
        self.assertIn(subject_a, child.subjects)

        # Now change parent's subjects
        parent.write({'subjects': [(6, 0, [subject_b.id])]})

        # Child should still have original copied subject, not the new one
        self.assertIn(subject_a, child.subjects)
        self.assertNotIn(subject_b, child.subjects)

    def test_no_copy_when_parent_has_no_subjects_or_tags(self):
        """When parent has no subjects or tags, child remains empty after linking."""
        parent = self.env['aps.resources'].create({'name': 'Parent'})
        child = self.env['aps.resources'].create({
            'name': 'Child',
            'parent_ids': [(6, 0, [parent.id])],
            'primary_parent_id': parent.id,
        })
        self.assertFalse(child.subjects)
        self.assertFalse(child.tag_ids)

    def test_past_paper_question_tags_follow_direct_child_union(self):
        question_type = self.env['aps.resource.types'].create({
            'name': 'Question (Past Paper)',
        })
        tags = self.env['aps.resource.tags'].create([
            {'name': 'Shared child tag'},
            {'name': 'Removed child tag'},
            {'name': 'Added child tag'},
        ])
        parent = self.env['aps.resources'].create({
            'name': 'Past Paper Question',
            'type_id': question_type.id,
        })
        first_child = self.env['aps.resources'].create({
            'name': 'Part A',
            'parent_ids': [(6, 0, [parent.id])],
            'tag_ids': [(6, 0, (tags[0] | tags[1]).ids)],
        })
        second_child = self.env['aps.resources'].create({
            'name': 'Part B',
            'parent_ids': [(6, 0, [parent.id])],
            'tag_ids': [(6, 0, [tags[0].id])],
        })

        self.assertEqual(set(parent.tag_ids.ids), set((tags[0] | tags[1]).ids))

        first_child.write({
            'tag_ids': [(6, 0, (tags[0] | tags[2]).ids)],
        })
        self.assertEqual(set(parent.tag_ids.ids), set((tags[0] | tags[2]).ids))

        first_child.write({'tag_ids': [(5, 0, 0)]})
        self.assertEqual(parent.tag_ids, tags[0])

        second_child.write({'tag_ids': [(5, 0, 0)]})
        self.assertFalse(parent.tag_ids)

    def test_past_paper_tag_rollup_is_direct_and_type_limited(self):
        question_type = self.env['aps.resource.types'].create({
            'name': 'Question (Past Paper)',
        })
        paper_type = self.env['aps.resource.types'].create({'name': 'Past Paper'})
        tag = self._make_tag('Past Paper child tag')
        grandparent = self.env['aps.resources'].create({
            'name': 'Past Paper Question ancestor',
            'type_id': question_type.id,
        })
        parent = self.env['aps.resources'].create({
            'name': 'Past Paper Question',
            'type_id': question_type.id,
            'parent_ids': [(6, 0, [grandparent.id])],
        })
        child = self.env['aps.resources'].create({
            'name': 'Question Part',
            'parent_ids': [(6, 0, [parent.id])],
            'tag_ids': [(6, 0, [tag.id])],
        })

        self.assertIn(tag, parent.tag_ids)
        self.assertNotIn(tag, grandparent.tag_ids)

        paper = self.env['aps.resources'].create({
            'name': 'Past Paper',
            'type_id': paper_type.id,
        })
        self.env['aps.resources'].create({
            'name': 'Paper Section',
            'parent_ids': [(6, 0, [paper.id])],
            'tag_ids': [(6, 0, [tag.id])],
        })
        self.assertNotIn(tag, paper.tag_ids)

    def test_parent_tag_edits_do_not_update_children(self):
        question_type = self.env['aps.resource.types'].create({
            'name': 'Question (Past Paper)',
        })
        child_tag = self._make_tag('Child tag')
        parent_tag = self._make_tag('Manual parent tag')
        parent = self.env['aps.resources'].create({
            'name': 'Past Paper Question',
            'type_id': question_type.id,
        })
        child = self.env['aps.resources'].create({
            'name': 'Question Part',
            'parent_ids': [(6, 0, [parent.id])],
            'tag_ids': [(6, 0, [child_tag.id])],
        })
        self.assertIn(child_tag, child.tag_ids)
        self.assertIn(child, parent.child_ids)

        parent.write({'tag_ids': [(6, 0, [parent_tag.id])]})

        self.assertEqual(child.tag_ids, child_tag)
        self.assertEqual(parent.tag_ids, parent_tag)

    def test_past_paper_parent_reconciles_tags_after_child_unlink(self):
        question_type = self.env['aps.resource.types'].create({
            'name': 'Question (Past Paper)',
        })
        tag = self._make_tag('Detached child tag')
        parent = self.env['aps.resources'].create({
            'name': 'Past Paper Question',
            'type_id': question_type.id,
        })
        child = self.env['aps.resources'].create({
            'name': 'Question Part',
            'parent_ids': [(6, 0, [parent.id])],
            'tag_ids': [(6, 0, [tag.id])],
        })
        self.assertIn(tag, parent.tag_ids)

        child.write({
            'parent_ids': [(5, 0, 0)],
            'primary_parent_id': False,
        })

        self.assertFalse(parent.tag_ids)

    def test_past_paper_tag_backfill_synchronizes_existing_resources(self):
        question_type = self.env['aps.resource.types'].create({
            'name': 'Question (Past Paper)',
        })
        tag = self._make_tag('Existing child tag')
        resources = self.env['aps.resources'].with_context(
            _skip_past_paper_tag_sync=True,
        )
        parent = resources.create({
            'name': 'Existing Past Paper Question',
            'type_id': question_type.id,
        })
        resources.create({
            'name': 'Existing Question Part',
            'parent_ids': [(6, 0, [parent.id])],
            'tag_ids': [(6, 0, [tag.id])],
        })
        self.assertFalse(parent.tag_ids)

        parent.with_context(
            _skip_past_paper_tag_sync=False,
        )._sync_past_paper_question_parent_tags()

        self.assertEqual(parent.tag_ids, tag)

    def test_past_paper_parent_reconciles_tags_after_child_delete(self):
        question_type = self.env['aps.resource.types'].create({
            'name': 'Question (Past Paper)',
        })
        tag = self._make_tag('Deleted child tag')
        parent = self.env['aps.resources'].create({
            'name': 'Past Paper Question',
            'type_id': question_type.id,
        })
        child = self.env['aps.resources'].create({
            'name': 'Question Part',
            'parent_ids': [(6, 0, [parent.id])],
            'tag_ids': [(6, 0, [tag.id])],
        })
        self.assertIn(tag, parent.tag_ids)

        child.with_context(_aps_resource_delete_wizard=True).unlink()

        self.assertFalse(parent.tag_ids)
