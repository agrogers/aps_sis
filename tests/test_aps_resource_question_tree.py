import base64
from io import BytesIO
from unittest.mock import patch

from lxml import html
from PIL import Image

from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase, new_test_user
from odoo.tools.pdf import PdfReader, generic


class _QuestionTreeResourceSet:
    def __init__(self, resources=()):
        self.resources = list(resources)

    def sorted(self, key):
        return sorted(self.resources, key=key)


class _QuestionTreeResource:
    def __init__(self, resource_id, name, question, sequence=10):
        self.id = resource_id
        self.name = name
        self.question = question
        self.sequence = sequence
        self.child_ids = _QuestionTreeResourceSet()


class TestAPSResourceQuestionTree(TransactionCase):
    def _create_resource(self, name, question):
        return self.env['aps.resources'].create({
            'name': name,
            'has_question': 'yes',
            'question': question,
        })

    def _get_question_html(self, root):
        values = self.env[
            'report.aps_sis.report_aps_resource_question_tree'
        ]._get_report_values(root.ids, data={'depth_to_print': 2})
        return [
            str(entry['content'])
            for entry in values['question_entries']
        ]

    def test_report_embeds_webp_and_png_images_without_collapsible_text(self):
        root = self._create_resource('Question Tree Images', '<p>Question</p>')
        attachments = self.env['ir.attachment']
        for image_format in ('WEBP', 'PNG'):
            buffer = BytesIO()
            with Image.new('RGB', (80, 40), 'blue') as image:
                image.save(buffer, format=image_format)
            attachments |= self.env['ir.attachment'].create({
                'name': 'question.%s' % image_format.lower(),
                'datas': base64.b64encode(buffer.getvalue()),
                'mimetype': 'image/%s' % image_format.lower(),
                'res_model': 'aps.resources',
                'res_id': root.id,
            })
        question = (
            '<p>Visible question</p>'
            '<img src="/web/image/%s" loading="lazy" alt="WebP question">'
            '<details><summary>Question Text</summary><p>Hidden OCR</p>'
            '<img src="/web/image/0"></details>'
            '<details open=""><summary>Open text</summary><p>Expanded OCR</p></details>'
            '<img src="/web/content/%s?download=false" alt="PNG question">'
            '<p>Visible ending</p>'
        ) % tuple(attachments.ids)
        root.question = question
        original_question = root.question

        report = self.env['report.aps_sis.report_aps_resource_question_tree']
        entries = report._get_report_values(root.ids)['question_entries']
        document = html.fragment_fromstring(entries[0]['content'], create_parent='div')

        self.assertFalse(document.xpath('.//details | .//summary'))
        self.assertIn('Visible question', document.text_content())
        self.assertIn('Visible ending', document.text_content())
        self.assertNotIn('Hidden OCR', document.text_content())
        self.assertNotIn('Expanded OCR', document.text_content())
        images = document.xpath('.//img')
        self.assertEqual(len(images), 2)
        for image in images:
            self.assertTrue(image.get('src').startswith('data:image/png;base64,'))
            image_bytes = base64.b64decode(image.get('src').split(',', 1)[1])
            with Image.open(BytesIO(image_bytes)) as source:
                self.assertEqual(source.format, 'PNG')
                self.assertEqual(source.size, (80, 40))
            self.assertEqual(image.get('loading'), 'eager')
        self.assertEqual(root.question, original_question)

    def test_report_preserves_inline_image_and_visible_text(self):
        buffer = BytesIO()
        with Image.new('RGB', (12, 6), 'red') as image:
            image.save(buffer, format='PNG')
        image_uri = 'data:image/png;base64,%s' % (
            base64.b64encode(buffer.getvalue()).decode()
        )
        root = self._create_resource(
            'Question Tree Inline Image',
            'Before &amp; after<img src="%s">'
            '<details><summary>Question Text</summary>Hidden text</details>'
            'Visible tail' % image_uri,
        )
        report = self.env['report.aps_sis.report_aps_resource_question_tree']
        content = str(report._prepare_question_html(root))
        document = html.fragment_fromstring(content, create_parent='div')

        self.assertEqual(document.xpath('.//img')[0].get('src'), image_uri)
        self.assertIn('Before &amp; after', content)
        self.assertIn('Visible tail', document.text_content())
        self.assertNotIn('Hidden text', document.text_content())

    def test_report_removes_question_heading_elements_but_preserves_other_content(self):
        question = (
            '<p>Before headings</p>'
            '<h1>Old Question One</h1>After one'
            '<div>Keep this<h2>Old Question Two</h2>After two'
            '<h3>Old Question Three</h3><section><h4>Old Four</h4>'
            '<h5>Old Five</h5><h6>Old Six</h6>After all</section></div>'
        )
        root = self._create_resource('Question With Old Headings', question)
        report = self.env['report.aps_sis.report_aps_resource_question_tree']

        content = report._prepare_question_html(root)
        document = html.fragment_fromstring(content, create_parent='div')

        self.assertFalse(document.xpath('.//h1 | .//h2 | .//h3 | .//h4 | .//h5 | .//h6'))
        for visible_text in (
            'Before headings', 'After one', 'Keep this',
            'After two', 'After all',
        ):
            self.assertIn(visible_text, document.text_content())
        for removed_heading in (
            'Old Question One', 'Old Question Two', 'Old Question Three',
            'Old Four', 'Old Five', 'Old Six',
        ):
            self.assertNotIn(removed_heading, document.text_content())
        self.assertEqual(root.question, question)

    def test_report_rejects_unreadable_webp_image(self):
        root = self._create_resource('Question Tree Invalid Image', '<p>Question</p>')
        attachment = self.env['ir.attachment'].create({
            'name': 'unreadable.webp',
            'datas': base64.b64encode(b'unreadable image'),
            'mimetype': 'image/webp',
            'res_model': 'aps.resources',
            'res_id': root.id,
        })
        root.question = '<img src="/web/image/%s">' % attachment.id
        report = self.env['report.aps_sis.report_aps_resource_question_tree']

        with self.assertRaisesRegex(UserError, 'could not be converted for printing'):
            report._prepare_question_html(root)

    def test_duplicate_images_are_removed_by_data_across_the_printed_document(self):
        buffer = BytesIO()
        with Image.new('RGB', (80, 40), 'blue') as image:
            image.save(buffer, format='WEBP')
        duplicate_data = base64.b64encode(buffer.getvalue())
        buffer = BytesIO()
        with Image.new('RGB', (80, 40), 'green') as image:
            image.save(buffer, format='PNG')
        unique_uri = 'data:image/png;base64,%s' % (
            base64.b64encode(buffer.getvalue()).decode()
        )
        duplicate_uri = 'data:image/webp;base64,%s' % duplicate_data.decode()
        root = self._create_resource('Deduplication root', '<p>Root</p>')
        child = self._create_resource('Deduplication child', '<p>Child</p>')
        grandchild = self._create_resource(
            'Deduplication grandchild', '<p>Grandchild</p>',
        )
        attachments = self.env['ir.attachment']
        for resource in (root, child):
            attachments |= self.env['ir.attachment'].create({
                'name': 'duplicate.webp',
                'datas': duplicate_data,
                'mimetype': 'image/webp',
                'res_model': 'aps.resources',
                'res_id': resource.id,
            })
        root.question = (
            '<p>Root question</p><img src="/web/image/%s">'
            '<img src="/web/content/%s?download=false">Visible root tail'
        ) % (attachments[0].id, attachments[0].id)
        child.question = (
            '<p>Child question</p><img src="/web/image/%s">'
            'Visible child tail<img src="%s">'
            '<details><summary>Question Text</summary><img src="%s"></details>'
        ) % (attachments[1].id, duplicate_uri, unique_uri)
        grandchild.question = '<p>Unique question</p><img src="%s">' % unique_uri
        root.child_ids = [(6, 0, child.ids)]
        child.child_ids = [(6, 0, grandchild.ids)]
        originals = [resource.question for resource in (root, child, grandchild)]
        report = self.env['report.aps_sis.report_aps_resource_question_tree']

        for _ in range(2):
            entries = report._get_report_values(
                root.ids, data={'depth_to_print': 2},
            )['question_entries']
            documents = [
                html.fragment_fromstring(entry['content'], create_parent='div')
                for entry in entries
            ]
            self.assertEqual(
                [len(document.xpath('.//img')) for document in documents],
                [1, 0, 1],
            )
            self.assertIn('Visible root tail', documents[0].text_content())
            self.assertIn('Child question', documents[1].text_content())
            self.assertIn('Visible child tail', documents[1].text_content())
        without_root = report._get_report_values(
            root.ids, data={'depth_to_print': 2, 'include_root_question': False},
        )['question_entries']
        self.assertEqual(
            len(html.fragment_fromstring(
                without_root[0]['content'], create_parent='div',
            ).xpath('.//img')),
            1,
        )
        self.assertEqual(
            [resource.question for resource in (root, child, grandchild)],
            originals,
        )

    def test_duplicate_only_resource_is_skipped_but_its_children_still_print(self):
        buffer = BytesIO()
        with Image.new('RGB', (80, 40), 'blue') as image:
            image.save(buffer, format='PNG')
        image_uri = 'data:image/png;base64,%s' % (
            base64.b64encode(buffer.getvalue()).decode()
        )
        root = self._create_resource('First image', '<img src="%s">' % image_uri)
        child = self._create_resource(
            'Duplicate image only', '<div><p><img src="%s"></p></div>' % image_uri,
        )
        grandchild = self._create_resource(
            'Visible grandchild', '<p>Grandchild question</p>',
        )
        root.child_ids = [(6, 0, child.ids)]
        child.child_ids = [(6, 0, grandchild.ids)]
        report = self.env['report.aps_sis.report_aps_resource_question_tree']
        entries = report._get_report_values(root.ids, data={
            'depth_to_print': 2,
            'page_break_after_each_resource': True,
        })['question_entries']

        self.assertEqual(
            [entry['title'] for entry in entries],
            ['First image', 'Visible grandchild'],
        )
        self.assertEqual(
            [entry['page_break_before'] for entry in entries], [False, True],
        )
        self.assertIn('Grandchild question', entries[1]['content'])
        self.assertIn(image_uri, child.question)

    def test_pdf_draws_duplicate_images_only_once(self):
        reports = self.env['ir.actions.report'].with_context(
            force_report_rendering=True,
        )
        if reports.get_wkhtmltopdf_state() != 'ok':
            self.skipTest('wkhtmltopdf is required for PDF image checks')
        buffer = BytesIO()
        with Image.new('RGB', (80, 40), 'blue') as image:
            image.save(buffer, format='WEBP')
        image_uri = 'data:image/webp;base64,%s' % (
            base64.b64encode(buffer.getvalue()).decode()
        )
        root = self._create_resource(
            'PDF first image',
            '<p>Root question</p><img src="%s"><img src="%s">' % (
                image_uri, image_uri,
            ),
        )
        child = self._create_resource(
            'PDF duplicate image', '<p>Child question</p><img src="%s">' % image_uri,
        )
        root.child_ids = [(6, 0, child.ids)]
        report_name = 'aps_sis.action_report_aps_resource_question_tree'
        document, _ = reports._render_qweb_html(report_name, root.ids)
        self.assertEqual(len(html.fromstring(document).xpath('//img')), 1)
        content, _ = reports._render_qweb_pdf(report_name, res_ids=root.ids)
        pdf = PdfReader(BytesIO(content))
        image_draws = 0
        text = []
        for page in pdf.pages:
            text.append(page.extract_text())
            images = page['/Resources'].get('/XObject', {})
            for operands, operator in generic.ContentStream(
                page.get_contents(), pdf,
            ).operations:
                if operator == b'Do' and (
                    images[operands[0]].get_object().get('/Subtype') == '/Image'
                ):
                    image_draws += 1
        self.assertEqual(image_draws, 1)
        self.assertIn('Root question', '\n'.join(text))
        self.assertIn('Child question', '\n'.join(text))

    def test_report_contains_linked_tree_questions_but_not_supporting_resources(self):
        root = self._create_resource('Question Tree Root', '<p>Root question</p>')
        child = self._create_resource('Question Tree Child', '<p>Child question</p>')
        grandchild = self._create_resource(
            'Question Tree Grandchild',
            '<p>Grandchild question</p>',
        )
        supporting = self._create_resource(
            'Question Tree Supporting',
            '<p>Supporting question</p>',
        )
        root.write({
            'child_ids': [(6, 0, child.ids)],
            'supporting_resource_ids': [(6, 0, supporting.ids)],
        })
        child.child_ids = [(6, 0, grandchild.ids)]

        self.assertEqual(
            self._get_question_html(root),
            [
                '<p>Root question</p>',
                '<p>Child question</p>',
                '<p>Grandchild question</p>',
            ],
        )

    def test_depth_and_root_question_options(self):
        root = self._create_resource('Question Tree Depth Root', '<p>Root</p>')
        child = self._create_resource('Question Tree Depth Child', '<p>Child</p>')
        grandchild = self._create_resource(
            'Question Tree Depth Grandchild',
            '<p>Grandchild</p>',
        )
        root.child_ids = [(6, 0, child.ids)]
        child.child_ids = [(6, 0, grandchild.ids)]
        report = self.env['report.aps_sis.report_aps_resource_question_tree']

        one_level = report._get_report_values(
            root.ids,
            data={
                'depth_to_print': 1,
                'include_root_question': False,
            },
        )
        self.assertEqual(
            [str(entry['content']) for entry in one_level['question_entries']],
            ['<p>Child</p>'],
        )

        root_only = report._get_report_values(
            root.ids,
            data={
                'depth_to_print': 0,
                'include_root_question': True,
            },
        )
        self.assertEqual(
            [str(entry['content']) for entry in root_only['question_entries']],
            ['<p>Root</p>'],
        )

    def test_leaf_only_option_prints_only_actual_leaf_nodes_within_depth(self):
        root = self._create_resource('Question Tree Leaf Root', '<p>Root</p>')
        branch = self._create_resource('Question Tree Leaf Branch', '<p>Branch</p>')
        leaf = self._create_resource('Question Tree Leaf', '<p>Leaf</p>')
        root.child_ids = [(6, 0, branch.ids)]
        branch.child_ids = [(6, 0, leaf.ids)]
        report = self.env['report.aps_sis.report_aps_resource_question_tree']

        values = report._get_report_values(
            root.ids,
            data={
                'depth_to_print': 2,
                'include_root_question': False,
                'only_leaf_nodes': True,
            },
        )
        self.assertEqual(
            [str(entry['content']) for entry in values['question_entries']],
            ['<p>Leaf</p>'],
        )

        root_and_leaves = report._get_report_values(
            root.ids,
            data={
                'depth_to_print': 2,
                'include_root_question': True,
                'only_leaf_nodes': True,
            },
        )
        self.assertEqual(
            [str(entry['content']) for entry in root_and_leaves['question_entries']],
            ['<p>Root</p>', '<p>Leaf</p>'],
        )

        leaves_without_root = report._get_report_values(
            root.ids,
            data={
                'depth_to_print': 2,
                'include_root_question': False,
                'only_leaf_nodes': True,
            },
        )
        self.assertEqual(
            [str(entry['content']) for entry in leaves_without_root['question_entries']],
            ['<p>Leaf</p>'],
        )

        with self.assertRaises(UserError):
            report._get_report_values(
                root.ids,
                data={
                    'depth_to_print': 1,
                    'include_root_question': False,
                    'only_leaf_nodes': True,
                },
            )

        leaf_root = self._create_resource(
            'Question Tree Leaf Root Only',
            '<p>Root leaf</p>',
        )
        leaf_values = report._get_report_values(
            leaf_root.ids,
            data={
                'depth_to_print': 0,
                'only_leaf_nodes': True,
            },
        )
        self.assertEqual(
            [str(entry['content']) for entry in leaf_values['question_entries']],
            ['<p>Root leaf</p>'],
        )

    def test_report_repeats_shared_descendants_and_stops_cycles(self):
        root = _QuestionTreeResource(1, 'Root', '<p>Root</p>')
        first = _QuestionTreeResource(2, 'Branch A', '<p>Branch A</p>', sequence=10)
        second = _QuestionTreeResource(3, 'Branch B', '<p>Branch B</p>', sequence=20)
        shared = _QuestionTreeResource(4, 'Shared', '<p>Shared</p>')
        root.child_ids.resources = [second, first]
        first.child_ids.resources = [shared]
        second.child_ids.resources = [shared]
        shared.child_ids.resources = [root]

        report = self.env['report.aps_sis.report_aps_resource_question_tree']
        with patch.object(
            type(report), '_get_custom_name_by_parent_child', return_value={},
        ):
            question_entries = report._collect_question_entries(
                root,
                {
                    'depth_to_print': 10,
                    'include_root_question': True,
                    'page_break_after_root': False,
                    'page_break_after_each_resource': False,
                    'only_leaf_nodes': False,
                },
            )

        self.assertEqual(
            [str(entry['content']) for entry in question_entries],
            [
                '<p>Root</p>',
                '<p>Branch A</p>',
                '<p>Shared</p>',
                '<p>Branch B</p>',
                '<p>Shared</p>',
            ],
        )

    def test_page_break_options_apply_to_printed_resources(self):
        root = _QuestionTreeResource(1, 'Root', '<p>Root</p>')
        first = _QuestionTreeResource(2, 'Branch A', '<p>Branch A</p>', sequence=10)
        second = _QuestionTreeResource(3, 'Branch B', '<p>Branch B</p>', sequence=20)
        root.child_ids.resources = [first, second]
        report = self.env['report.aps_sis.report_aps_resource_question_tree']
        options = {
            'depth_to_print': 1,
            'include_root_question': True,
            'page_break_after_root': True,
            'page_break_after_each_resource': False,
        }

        with patch.object(
            type(report), '_get_custom_name_by_parent_child', return_value={},
        ):
            entries = report._collect_question_entries(root, options)
        self.assertEqual(
            [entry['page_break_before'] for entry in entries],
            [False, True, False],
        )

        options['page_break_after_each_resource'] = True
        with patch.object(
            type(report), '_get_custom_name_by_parent_child', return_value={},
        ):
            entries = report._collect_question_entries(root, options)
        self.assertEqual(
            [entry['page_break_before'] for entry in entries],
            [False, True, True],
        )

    def test_titles_stay_with_first_visible_block_and_preserve_question(self):
        root = _QuestionTreeResource(
            1,
            'Root & title',
            '<!-- question --><p><br></p><p>First &amp; visible</p>'
            'Tail &amp; text<p>Remaining question</p>',
        )
        child = _QuestionTreeResource(
            2, 'Child title', 'Plain &amp; text<p>Child continuation</p>',
        )
        root.child_ids.resources = [child]
        report = self.env['report.aps_sis.report_aps_resource_question_tree']
        with patch.object(
            type(report), '_get_custom_name_by_parent_child', return_value={},
        ):
            entries = report._collect_question_entries(root, {
                'depth_to_print': 1,
                'include_root_question': True,
                'page_break_after_root': False,
                'page_break_after_each_resource': False,
            })

        self.assertEqual([entry['title'] for entry in entries], [
            'Root & title', 'Child title',
        ])
        for entry in entries:
            document = html.fragment_fromstring(entry['body'], create_parent='div')
            start = document.xpath('.//div[@class="resource-question-start"]')[0]
            title = start.xpath('./div[@class="resource-question-title"]')[0]
            self.assertEqual(title.text, entry['title'])
            self.assertNotIn('Remaining question', start.text_content())
            self.assertNotIn('Child continuation', start.text_content())
            title.drop_tree()
            start.drop_tag()
            self.assertEqual(
                document.text_content(),
                html.fragment_fromstring(
                    entry['content'], create_parent='div',
                ).text_content(),
            )

    def test_title_does_not_keep_entire_nested_question_together(self):
        report = self.env['report.aps_sis.report_aps_resource_question_tree']
        content = (
            '<div class="question-wrapper"><div style="color: blue">'
            '<p>Question beginning</p><p>Question continuation</p>'
            '</div></div>'
        )
        document = html.fragment_fromstring(
            report._with_question_title(content, 'Title <not a tag>'),
            create_parent='div',
        )
        start = document.xpath('.//div[@class="resource-question-start"]')[0]
        self.assertIn('Question beginning', start.text_content())
        self.assertNotIn('Question continuation', start.text_content())
        self.assertEqual(
            start.xpath('./div[@class="resource-question-title"]')[0].text,
            'Title <not a tag>',
        )
        start.xpath('./div[@class="resource-question-title"]')[0].drop_tree()
        start.drop_tag()
        self.assertEqual(
            html.tostring(document[0], encoding='unicode'),
            content,
        )

    def test_print_options_are_restored_per_user_without_saving_resource(self):
        teacher = new_test_user(
            self.env, login='question_tree_preferences_teacher',
            groups='base.group_user,aps_sis.group_aps_teacher',
        )
        other_teacher = new_test_user(
            self.env, login='question_tree_preferences_other_teacher',
            groups='base.group_user,aps_sis.group_aps_teacher',
        )
        root = self._create_resource('Preferences root', '<p>Root</p>')
        child = self._create_resource('Preferences child', '<p>Child</p>')
        wizard_model = self.env['aps.resource.question.tree.print.wizard']
        preferences = {
            'depth_to_print': 3,
            'include_id': True,
            'include_root_question': False,
            'include_resource_name': False,
            'show_root_question_heading_only': True,
            'only_leaf_nodes': True,
            'page_break_after_root': True,
            'page_break_after_each_resource': True,
            'include_page_numbers': False,
        }
        wizard = wizard_model.with_user(teacher).with_context(
            default_resource_id=root.id,
        ).create(preferences)
        wizard.action_print_report()
        wizard.unlink()
        restored = wizard_model.with_user(teacher).with_context(
            default_resource_id=child.id,
        ).create({})
        for field_name, value in preferences.items():
            self.assertEqual(restored[field_name], value)
        self.assertEqual(restored.resource_id, child)
        restored.write({
            'depth_to_print': 0,
            'include_id': False,
            'include_root_question': True,
            'include_resource_name': True,
            'show_root_question_heading_only': False,
        })
        restored.action_print_report()
        updated = wizard_model.with_user(teacher).with_context(
            default_resource_id=root.id,
        ).create({})
        self.assertEqual(updated.depth_to_print, 0)
        self.assertFalse(updated.include_id)
        self.assertTrue(updated.include_root_question)
        self.assertTrue(updated.include_resource_name)
        self.assertFalse(updated.show_root_question_heading_only)
        other = wizard_model.with_user(other_teacher).with_context(
            default_resource_id=child.id,
        ).create({})
        self.assertEqual(other.depth_to_print, 1)
        self.assertTrue(other.include_root_question)
        self.assertTrue(other.include_resource_name)
        self.assertTrue(other.include_page_numbers)
        self.assertFalse(other.include_id)
        self.assertFalse(other.only_leaf_nodes)
        self.assertFalse(other.show_root_question_heading_only)
        self.assertFalse(other.page_break_after_root)
        self.assertFalse(other.page_break_after_each_resource)

    def test_resource_names_can_be_disabled_without_hiding_questions_or_ids(self):
        root = self._create_resource(
            'QT_NAMELESS_ROOT', '<p>Root Question Content</p>',
        )
        child = self._create_resource(
            'QT_NAMELESS_CHILD', '<p>Child Question Content</p>',
        )
        root.child_ids = [(6, 0, child.ids)]
        report = self.env['report.aps_sis.report_aps_resource_question_tree']

        entries = report._get_report_values(root.ids, data={
            'depth_to_print': 1,
            'include_resource_name': False,
            'show_root_question_heading_only': True,
            'include_id': True,
        })['question_entries']

        self.assertEqual([entry['title'] for entry in entries], ['', ''])
        for entry, resource, question in zip(
            entries,
            (root, child),
            ('Root Question Content', 'Child Question Content'),
        ):
            document = html.fragment_fromstring(entry['body'], create_parent='div')
            self.assertFalse(document.xpath(
                './/div[@class="resource-question-title"]',
            ))
            self.assertEqual(
                document.xpath('.//div[@class="resource-question-id"]')[0].text,
                '[ID# %s]' % resource.id,
            )
            self.assertIn(question, document.text_content())
            self.assertNotIn(resource.name, document.text_content())

    def test_pdf_keeps_titles_with_questions_and_allows_long_questions_to_split(self):
        reports = self.env['ir.actions.report'].with_context(
            force_report_rendering=True,
        )
        if reports.get_wkhtmltopdf_state() != 'ok':
            self.skipTest('wkhtmltopdf is required for PDF pagination checks')
        root = self._create_resource(
            'QT_ROOT_TITLE <resource>',
            '<p>QT_ROOT_BEGIN</p><div style="height:1200px">Root continuation</div>',
        )
        buffer = BytesIO()
        with Image.new('RGB', (400, 180), 'blue') as image:
            image.save(buffer, format='PNG')
        image_uri = 'data:image/png;base64,%s' % (
            base64.b64encode(buffer.getvalue()).decode()
        )
        children = self.env['aps.resources']
        for index in range(24):
            question = '<p>QT_BEGIN_%03d</p>' % index
            if index % 4 == 0:
                question = '<p>QT_BEGIN_%03d<img src="%s"></p>' % (index, image_uri)
            question += '<p>Question continuation with room for student work.</p>' * (
                8 + index % 9
            )
            question += '<p>QT_END_%03d</p>' % index
            if index == 1:
                question = '<div><div>%s%s</div></div>' % (
                    question,
                    '<p>Nested question continuation.</p>' * 100
                    + '<p>QT_NESTED_END</p>',
                )
            child = self._create_resource('QT_TITLE_%03d' % index, question)
            child.sequence = index
            children |= child
        root.child_ids = [(6, 0, children.ids)]
        report_name = 'aps_sis.action_report_aps_resource_question_tree'
        options = {'include_id': True, 'include_page_numbers': False}
        document, _ = reports._render_qweb_html(report_name, root.ids, data=options)
        titles = html.fromstring(document).xpath(
            '//div[@class="resource-question-title"]',
        )
        self.assertEqual(len(titles), 25)
        self.assertEqual(titles[0].text_content(), root.name)

        content, content_type = reports._render_qweb_pdf(
            report_name, res_ids=root.ids, data=options,
        )
        self.assertEqual(content_type, 'pdf')
        pages = [
            page.extract_text().replace('\t', ' ')
            for page in PdfReader(BytesIO(content)).pages
        ]
        self.assertGreater(len(pages), 1)
        self.assertTrue(any('QT_NESTED_END' in text for text in pages))
        continued_questions = []
        for index in range(24):
            title_page = next(
                number for number, text in enumerate(pages)
                if 'QT_TITLE_%03d' % index in text
            )
            begin_page = next(
                number for number, text in enumerate(pages)
                if 'QT_BEGIN_%03d' % index in text
            )
            end_page = next(
                number for number, text in enumerate(pages)
                if 'QT_END_%03d' % index in text
            )
            self.assertEqual(title_page, begin_page, 'Orphaned resource title')
            self.assertIn('[ID# %s]' % children[index].id, pages[title_page])
            continued_questions.append(begin_page != end_page)
        self.assertTrue(any(continued_questions))

    def test_form_action_opens_configurable_wizard(self):
        root = self._create_resource('Question Tree Action Root', '<p>Question</p>')

        action = root.action_print_resource_question_tree()
        server_action = self.env.ref('aps_sis.action_print_resource_question_tree')
        wizard = self.env[
            'aps.resource.question.tree.print.wizard'
        ].with_context(default_resource_id=root.id).create({})

        self.assertEqual(action['type'], 'ir.actions.act_window')
        self.assertEqual(action['res_model'], 'aps.resource.question.tree.print.wizard')
        self.assertEqual(wizard.depth_to_print, 1)
        self.assertTrue(wizard.include_root_question)
        self.assertTrue(wizard.include_page_numbers)
        self.assertFalse(wizard.include_id)
        self.assertFalse(wizard.only_leaf_nodes)
        self.assertFalse(wizard.show_root_question_heading_only)
        wizard.depth_to_print = 100000
        self.assertEqual(wizard.depth_to_print, 100000)
        with self.assertRaises(ValidationError):
            wizard.depth_to_print = -1

        self.assertEqual(server_action.name, 'Print Resource Question Tree...')
        self.assertEqual(server_action.binding_model_id.model, 'aps.resources')
        self.assertEqual(server_action.binding_type, 'action')
        self.assertEqual(server_action.binding_view_types, 'form')

        wizard.depth_to_print = 1
        report_action = wizard.action_print_report()
        self.assertEqual(report_action['type'], 'ir.actions.report')
        self.assertEqual(
            report_action['report_name'],
            'aps_sis.report_aps_resource_question_tree',
        )

    def test_include_id_prints_each_resource_id_and_can_be_disabled(self):
        root = self._create_resource('ID root', '<p>Root question</p>')
        child = self._create_resource('ID child', '<p>Child question</p>')
        root.child_ids = [(6, 0, child.ids)]
        report = self.env['report.aps_sis.report_aps_resource_question_tree']
        for include_id in (True, False):
            entries = report._get_report_values(
                root.ids, data={'include_id': include_id},
            )['question_entries']
            self.assertEqual(len(entries), 2)
            for entry, resource in zip(entries, (root, child)):
                document = html.fragment_fromstring(entry['body'], create_parent='div')
                identifiers = document.xpath('.//div[@class="resource-question-id"]')
                if include_id:
                    self.assertEqual(len(identifiers), 1)
                    self.assertEqual(
                        identifiers[0].text, '[ID# %s]' % resource.id,
                    )
                    self.assertEqual(
                        identifiers[0].getparent().xpath(
                            './div[@class="resource-question-title"]',
                        )[0].text,
                        resource.name,
                    )
                else:
                    self.assertFalse(identifiers)
                    self.assertFalse(document.xpath(
                        './/div[@class="resource-question-heading"]',
                    ))

    def test_pdf_resource_id_is_right_aligned_with_heading(self):
        reports = self.env['ir.actions.report'].with_context(
            force_report_rendering=True,
        )
        if reports.get_wkhtmltopdf_state() != 'ok':
            self.skipTest('wkhtmltopdf is required for PDF alignment checks')
        root = self._create_resource('QT_ID_ROOT', '<p>Root question</p>')
        child = self._create_resource('QT_ID_CHILD', '<p>Child question</p>')
        root.child_ids = [(6, 0, child.ids)]
        content, _ = reports._render_qweb_pdf(
            'aps_sis.action_report_aps_resource_question_tree',
            res_ids=root.ids,
            data={'include_id': True},
        )
        pdf = PdfReader(BytesIO(content))
        positions = {}
        labels = {
            root.name, child.name,
            '[ID# %s]' % root.id, '[ID# %s]' % child.id,
        }
        for page_number, page in enumerate(pdf.pages):
            def record_position(text, cm, tm, font_dict, font_size):
                label = text.strip().replace('\t', ' ')
                if label in labels:
                    positions[label] = (
                        page_number,
                        tm[4] * cm[0] + tm[5] * cm[2] + cm[4],
                        tm[4] * cm[1] + tm[5] * cm[3] + cm[5],
                    )
            page.extract_text(visitor_text=record_position)
        for resource in (root, child):
            title_page, title_x, title_y = positions[resource.name]
            id_page, id_x, id_y = positions['[ID# %s]' % resource.id]
            self.assertEqual(title_page, id_page)
            self.assertAlmostEqual(title_y, id_y, delta=2)
            self.assertGreater(id_x, float(pdf.pages[id_page].mediabox.width) * 0.75)
            self.assertGreater(id_x, title_x)

    def test_root_heading_only_uses_question_prefix_changes_and_preserves_ids(self):
        root = self._create_resource('Question tree container', '<p>Root question</p>')
        empty = self._create_resource(
            'Q0a', '<details><summary>Question Text</summary>Hidden OCR</details>',
        )
        empty.sequence = 0
        children = self.env['aps.resources']
        names = (
            'Q1a', 'Q2a.i', 'Q2a.ii', 'Q2b', 'Q2c',
            'Q5c.i', 'Q5a', 'Q6b.ii',
        )
        for index, name in enumerate(names, start=1):
            child = self._create_resource(name, '<p>Question %s</p>' % index)
            child.sequence = index
            children |= child
        root.child_ids = [(6, 0, (empty | children).ids)]
        report = self.env['report.aps_sis.report_aps_resource_question_tree']
        options = {
            'depth_to_print': 1,
            'include_root_question': False,
            'only_leaf_nodes': True,
            'show_root_question_heading_only': True,
            'include_id': True,
        }
        entries = report._get_report_values(root.ids, data=options)['question_entries']
        self.assertEqual(
            [entry['title'] for entry in entries],
            ['Q1', 'Q2', '', '', '', 'Q5', '', 'Q6'],
        )
        for entry, resource in zip(entries, children):
            document = html.fragment_fromstring(entry['body'], create_parent='div')
            titles = document.xpath('.//div[@class="resource-question-title"]')
            self.assertEqual(
                len(titles),
                bool(entry['title']),
            )
            if entry['title']:
                self.assertEqual(titles[0].text, entry['title'])
            self.assertEqual(
                document.xpath('.//div[@class="resource-question-id"]')[0].text,
                '[ID# %s]' % resource.id,
            )
        options['include_id'] = False
        entries = report._get_report_values(root.ids, data=options)['question_entries']
        for entry in entries:
            document = html.fragment_fromstring(entry['body'], create_parent='div')
            self.assertFalse(document.xpath(
                './/div[@class="resource-question-id"]',
            ))
            self.assertEqual(
                len(document.xpath('.//div[@class="resource-question-title"]')),
                bool(entry['title']),
            )
        options['show_root_question_heading_only'] = False
        entries = report._get_report_values(root.ids, data=options)['question_entries']
        self.assertEqual(
            [entry['title'] for entry in entries],
            list(names),
        )

    def test_custom_name_replaces_root_prefix_and_cascades_through_children(self):
        parents = self.env['aps.resources']
        primary_parent = self._create_resource('Primary Exam', '<p>Exam</p>')
        secondary_parent = self._create_resource('Secondary Exam', '<p>Exam</p>')
        parents |= primary_parent | secondary_parent
        root = self._create_resource('Q2', '<p>Root question</p>')
        root.write({
            'parent_ids': [(6, 0, parents.ids)],
            'primary_parent_id': primary_parent.id,
        })
        first_child = self._create_resource('Q2a.i', '<p>First child</p>')
        grandchild = self._create_resource('Q2a.i.1', '<p>Grandchild</p>')
        second_child = self._create_resource('Q2a.ii', '<p>Second child</p>')
        unrelated_child = self._create_resource('Q3a', '<p>Other question</p>')
        root.child_ids = [(6, 0, (
            first_child | second_child | unrelated_child
        ).ids)]
        first_child.child_ids = [(6, 0, grandchild.ids)]
        self.env['aps.resource.custom.name'].create([
            {
                'parent_resource_id': primary_parent.id,
                'resource_id': root.id,
                'custom_name': 'Q9',
            },
            {
                'parent_resource_id': secondary_parent.id,
                'resource_id': root.id,
                'custom_name': 'Q8',
            },
        ])
        original_names = {
            resource.id: resource.name
            for resource in (root | first_child | grandchild | second_child | unrelated_child)
        }
        report = self.env['report.aps_sis.report_aps_resource_question_tree']

        entries = report._get_report_values(root.ids, data={
            'depth_to_print': 2,
        })['question_entries']
        self.assertEqual(
            [entry['title'] for entry in entries],
            ['Q9', 'Q9a.i', 'Q9a.i.1', 'Q9a.ii', 'Q3a'],
        )
        entries = report._get_report_values(root.ids, data={
            'depth_to_print': 2,
            'show_root_question_heading_only': True,
        })['question_entries']
        self.assertEqual(
            [entry['title'] for entry in entries],
            ['Q9', '', '', '', 'Q3'],
        )
        self.assertEqual(
            {
                resource.id: resource.name
                for resource in (root | first_child | grandchild | second_child | unrelated_child)
            },
            original_names,
        )

    def test_custom_name_on_descendant_cascades_to_its_children(self):
        root = self._create_resource('Q2', '<p>Root question</p>')
        first_child = self._create_resource('Q2a.i', '<p>First child</p>')
        grandchild = self._create_resource('Q2a.i.1', '<p>Grandchild</p>')
        second_child = self._create_resource('Q2a.ii', '<p>Second child</p>')
        root.child_ids = [(6, 0, (first_child | second_child).ids)]
        first_child.child_ids = [(6, 0, grandchild.ids)]
        self.env['aps.resource.custom.name'].create({
            'parent_resource_id': root.id,
            'resource_id': first_child.id,
            'custom_name': 'Q7a.i',
        })
        report = self.env['report.aps_sis.report_aps_resource_question_tree']

        entries = report._get_report_values(root.ids, data={
            'depth_to_print': 2,
        })['question_entries']

        self.assertEqual(
            [entry['title'] for entry in entries],
            ['Q2', 'Q7a.i', 'Q7a.i.1', 'Q2a.ii'],
        )

    def test_pdf_root_heading_only_shows_one_label_and_each_resource_id(self):
        reports = self.env['ir.actions.report'].with_context(
            force_report_rendering=True,
        )
        if reports.get_wkhtmltopdf_state() != 'ok':
            self.skipTest('wkhtmltopdf is required for PDF heading checks')
        root = self._create_resource('Question tree container', '<p>Root question</p>')
        children = self.env['aps.resources']
        names = (
            'Q1a', 'Q2a.i', 'Q2a.ii', 'Q2b', 'Q2c',
            'Q5c.i', 'Q5a', 'Q6b.ii',
        )
        for index, name in enumerate(names, start=1):
            child = self._create_resource(name, '<p>QUESTION_CONTENT_%s</p>' % index)
            child.sequence = index
            children |= child
        root.child_ids = [(6, 0, children.ids)]
        report_name = 'aps_sis.action_report_aps_resource_question_tree'
        options = {
            'include_root_question': False,
            'show_root_question_heading_only': True,
            'include_id': True,
        }
        document, _ = reports._render_qweb_html(report_name, root.ids, data=options)
        titles = html.fromstring(document).xpath(
            '//div[@class="resource-question-title"]',
        )
        self.assertEqual(
            [title.text for title in titles],
            ['Q1', 'Q2', 'Q5', 'Q6'],
        )
        content, _ = reports._render_qweb_pdf(
            report_name, res_ids=root.ids, data=options,
        )
        text = '\n'.join(
            page.extract_text().replace('\t', ' ')
            for page in PdfReader(BytesIO(content)).pages
        )
        for heading in ('Q1', 'Q2', 'Q5', 'Q6'):
            self.assertEqual(text.split().count(heading), 1)
        for index, resource in enumerate(children, start=1):
            self.assertNotIn(resource.name, text)
            self.assertIn('[ID# %s]' % resource.id, text)
            self.assertIn('QUESTION_CONTENT_%s' % index, text)
