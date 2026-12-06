import base64
import hashlib
import re
from io import BytesIO

from lxml import html
from markupsafe import Markup
from PIL import Image

from odoo import _, api, models
from odoo.exceptions import UserError
from odoo.tools.image import image_data_uri, image_to_base64
from odoo.tools.mail import is_html_empty


class APSResourcePrintReport(models.AbstractModel):
    _name = 'report.aps_sis.report_aps_resources_print'
    _description = 'Selected Resources Print Report'

    @api.model
    def _without_images(self, content):
        if not content:
            return Markup('')
        fragments = html.fragments_fromstring(content)
        output = []
        for fragment in fragments:
            if isinstance(fragment, str):
                output.append(fragment)
                continue
            if fragment.tag == 'img':
                continue
            for image in fragment.xpath('.//img'):
                image.drop_tree()
            output.append(html.tostring(fragment, encoding='unicode', method='html'))
        return Markup(''.join(output))

    @api.model
    def _get_report_values(self, docids, data=None):
        data = data or {}
        if not docids:
            docids = data.get('resource_ids') or self.env.context.get('active_ids', [])
        resources = self.env['aps.resources'].search(
            [('id', 'in', docids)],
            order='create_date desc, id desc',
        )

        include_images = data.get('include_images', True)
        prepared_resources = []
        for resource in resources:
            basic_fields = [
                ('Name', resource.name or ''),
                ('Parent Resources', ', '.join(resource.parent_ids.mapped('display_name'))),
                ('Type', resource.type_id.display_name or ''),
                (
                    'Category',
                    dict(resource._fields['category'].selection).get(resource.category, ''),
                ),
                ('Marks', str(resource.marks) if resource.marks is not False else ''),
                ('Weight', str(resource.weight) if resource.weight is not False else ''),
                ('Subjects', ', '.join(resource.subjects.mapped('display_name'))),
                ('Tags', ', '.join(resource.tag_ids.mapped('display_name'))),
                ('Description', resource.description or ''),
                (
                    'AI Action',
                    dict(resource._fields['ai_action'].selection).get(resource.ai_action, ''),
                ),
            ]
            sections = []
            if data.get('include_basic', True):
                sections.append({'kind': 'basic', 'title': 'Basic Information', 'fields': basic_fields})
            for key, title, content in (
                ('include_notes', 'Notes', resource.notes),
                ('include_question', 'Question', resource.question),
                ('include_model_answer', 'Model Answer', resource.answer),
                ('include_lesson_plan', 'Lesson Plan', resource.lesson_plan),
            ):
                if data.get(key, True):
                    body = Markup(content or '') if include_images else self._without_images(content)
                    sections.append({'kind': 'html', 'title': title, 'body': body})
            if data.get('include_assigned_students', True):
                students = resource.task_ids.mapped('student_id').sorted(
                    key=lambda student: (student.name or '').casefold()
                )
                sections.append({
                    'kind': 'students',
                    'title': 'Assigned Students',
                    'students': students,
                })
            prepared_resources.append({
                'record': resource,
                'sections': sections,
            })

        return {
            'doc_ids': resources.ids,
            'doc_model': 'aps.resources',
            'docs': resources,
            'prepared_resources': prepared_resources,
            'data': data,
        }


class APSResourceQuestionTreePrintReport(models.AbstractModel):
    _name = 'report.aps_sis.report_aps_resource_question_tree'
    _description = 'Resource Question Tree Print Report'

    @api.model
    def _prepare_question_html(self, resource, seen_images=None):
        if seen_images is None:
            seen_images = set()
        document = html.fragment_fromstring(resource.question, create_parent='div')
        for details in document.xpath('.//details'):
            details.drop_tree()
        for heading in document.xpath('.//h1 | .//h2 | .//h3 | .//h4 | .//h5 | .//h6'):
            heading.drop_tree()
        for image in document.xpath('.//img'):
            image_bytes, mimetype = resource._get_submission_image_bytes(
                html.tostring(image, encoding='unicode'),
                purpose='printing',
            )
            fingerprint = hashlib.sha256(image_bytes).digest()
            if fingerprint in seen_images:
                image.drop_tree()
                continue
            if mimetype == 'image/webp':
                # wkhtmltopdf cannot render the exam importer's WebP crops.
                try:
                    with Image.open(BytesIO(image_bytes)) as source:
                        encoded_image = image_to_base64(source, 'PNG')
                except (OSError, ValueError) as error:
                    raise UserError(
                        _('A resource image could not be converted for printing.')
                    ) from error
            else:
                encoded_image = base64.b64encode(image_bytes)
            image.set('src', image_data_uri(encoded_image))
            image.attrib.pop('srcset', None)
            image.set('loading', 'eager')
            seen_images.add(fingerprint)

        content = Markup.escape(document.text or '') + Markup(''.join(
            html.tostring(child, encoding='unicode', method='html')
            for child in document
        ))
        return Markup('') if is_html_empty(content) else content

    @api.model
    def _with_question_title(self, content, title, resource_id=None):
        if not title and resource_id is None:
            return Markup(content)
        document = html.fragment_fromstring(content, create_parent='div')
        container = document
        first = None
        while not (container.text or '').strip():
            first = next((
                child for child in container
                if isinstance(child.tag, str) and (
                    child.text_content().strip() or child.xpath('self::img | .//img')
                )
            ), None)
            if first is None or first.tag not in ('div', 'section', 'article'):
                break
            container = first

        start = html.Element('div', {'class': 'resource-question-start'})
        heading = html.Element('div', {'class': 'resource-question-title'})
        heading.text = title
        if resource_id is not None:
            row = html.Element('div', {'class': 'resource-question-heading'})
            if title:
                row.append(heading)
            identifier = html.Element('div', {'class': 'resource-question-id'})
            identifier.text = '[ID# %s]' % resource_id
            row.append(identifier)
            heading = row
        heading.tail = container.text
        start.append(heading)
        if not (container.text or '').strip():
            for child in list(container):
                start.append(child)
                if child is first:
                    break
        container.text = None
        container.insert(0, start)
        return Markup.escape(document.text or '') + Markup(''.join(
            html.tostring(child, encoding='unicode', method='html')
            for child in document
        ))

    @api.model
    def _collect_question_entries(self, root, data):
        depth_to_print = data['depth_to_print']
        include_root_question = data['include_root_question']
        page_break_after_root = data['page_break_after_root']
        page_break_after_each_resource = data['page_break_after_each_resource']
        only_leaf_nodes = data.get('only_leaf_nodes', False)
        include_id = data.get('include_id', False)
        include_resource_name = data.get('include_resource_name', True)
        show_root_question_heading_only = data.get(
            'show_root_question_heading_only', False,
        )
        custom_name_by_parent_child = self._get_custom_name_by_parent_child(root)
        root_primary_parent = getattr(root, 'primary_parent_id', False)
        root_parents = getattr(root, 'parent_ids', self.env['aps.resources'])
        root_parent = root_primary_parent or root_parents[:1]
        root_custom_name = custom_name_by_parent_child.get(
            (root_parent.id, root.id),
        ) if root_parent else False
        root_name = root_custom_name or root.name or ''
        root_substitutions = (
            [(root.name, root_custom_name)]
            if root.name and root_custom_name
            else []
        )
        entries = []
        seen_images = set()
        last_root_question_label = None
        stack = [(root, 0, {root.id}, True, root_name, root_substitutions)]

        while stack:
            resource, depth, path, is_root, effective_name, substitutions = stack.pop()
            children = resource.child_ids.sorted(
                key=lambda child: (child.sequence or 0, child.name or '', child.id)
            )
            is_leaf_node = not children
            if (
                (
                    (is_root and include_root_question)
                    or (
                        not is_root
                        and (not only_leaf_nodes or is_leaf_node)
                    )
                )
                and resource.question
            ):
                content = self._prepare_question_html(resource, seen_images)
                if content:
                    page_break_before = bool(
                        entries and page_break_after_each_resource
                    )
                    if entries and entries[-1]['is_root'] and page_break_after_root:
                        page_break_before = True
                    title = effective_name if include_resource_name else ''
                    if include_resource_name and show_root_question_heading_only:
                        _, root_label, _ = self.env[
                            'aps.exam.paper.import'
                        ]._resolve_page_label(title, 'question', False, False)
                        if not root_label:
                            root_match = re.match(r'^(Q\d+)', title, re.IGNORECASE)
                            if root_match:
                                root_label = root_match.group(1).upper()
                        if root_label:
                            title = (
                                root_label
                                if root_label != last_root_question_label
                                else ''
                            )
                            last_root_question_label = root_label
                        else:
                            title = title if not entries else ''
                            last_root_question_label = None
                    entries.append({
                        'title': title,
                        'content': content,
                        'body': self._with_question_title(
                            content,
                            title,
                            resource_id=resource.id if include_id else None,
                        ),
                        'page_break_before': page_break_before,
                        'is_root': is_root,
                    })

            if depth >= depth_to_print:
                continue
            for child in reversed(children):
                if child.id not in path:
                    child_name = child.name or ''
                    child_custom_name = custom_name_by_parent_child.get(
                        (resource.id, child.id),
                    )
                    child_substitutions = substitutions
                    if child_custom_name:
                        if child_name:
                            child_substitutions = substitutions + [
                                (child_name, child_custom_name),
                            ]
                        child_name = child_custom_name
                    else:
                        for original, replacement in sorted(
                            substitutions,
                            key=lambda substitution: len(substitution[0]),
                            reverse=True,
                        ):
                            if child_name.startswith(original):
                                child_name = replacement + child_name[len(original):]
                                break
                    stack.append((
                        child,
                        depth + 1,
                        path | {child.id},
                        False,
                        child_name,
                        child_substitutions,
                    ))

        return [
            {
                'title': entry['title'],
                'content': entry['content'],
                'body': entry['body'],
                'page_break_before': entry['page_break_before'],
            }
            for entry in entries
        ]

    @api.model
    def _get_custom_name_by_parent_child(self, root):
        tree_resources = root | root._get_all_descendants()
        custom_parent_ids = tree_resources.mapped('parent_ids') | tree_resources
        custom_names = self.env['aps.resource.custom.name'].search([
            ('resource_id', 'in', tree_resources.ids),
            ('parent_resource_id', 'in', custom_parent_ids.ids),
        ])
        return {
            (custom_name.parent_resource_id.id, custom_name.resource_id.id):
                custom_name.custom_name
            for custom_name in custom_names
        }

    @api.model
    def _get_report_values(self, docids, data=None):
        data = data or {}
        resource_ids = (
            docids
            or data.get('resource_ids')
            or self.env.context.get('active_ids', [])
        )
        resources = self.env['aps.resources'].browse(resource_ids).exists()
        if len(resources) != 1:
            raise UserError(_('Print a Question Tree for one resource at a time.'))

        depth_to_print = data.get('depth_to_print', 1)
        if (
            isinstance(depth_to_print, bool)
            or not isinstance(depth_to_print, int)
            or depth_to_print < 0
        ):
            raise UserError(_('Depth to Print must be a non-negative integer.'))
        report_options = {
            'depth_to_print': depth_to_print,
            'include_id': data.get('include_id', False),
            'include_root_question': data.get('include_root_question', True),
            'include_resource_name': data.get('include_resource_name', True),
            'show_root_question_heading_only': data.get(
                'show_root_question_heading_only', False,
            ),
            'page_break_after_root': data.get('page_break_after_root', False),
            'page_break_after_each_resource': data.get(
                'page_break_after_each_resource',
                False,
            ),
            'only_leaf_nodes': data.get('only_leaf_nodes', False),
        }
        question_entries = self._collect_question_entries(
            resources,
            report_options,
        )
        if not question_entries:
            raise UserError(
                _('No Question HTML is available for the selected resource tree.')
            )

        return {
            'doc_ids': resources.ids,
            'doc_model': 'aps.resources',
            'docs': resources,
            'question_entries': question_entries,
            'include_page_numbers': data.get('include_page_numbers', True),
            'include_id': data.get('include_id', False),
        }