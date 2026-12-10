from collections import Counter

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError


class APSResource(models.Model):
    _inherit = 'aps.resources'

    is_exam_builder_exam = fields.Boolean(compute='_compute_is_exam_builder_exam')

    @api.depends('type_id.name')
    def _compute_is_exam_builder_exam(self):
        for resource in self:
            resource.is_exam_builder_exam = resource.type_id.name == 'Exam'

    @api.model
    def _exam_builder_check_teacher(self):
        if not self.env.user.has_group('aps_sis.group_aps_teacher'):
            raise AccessError(_('Only APEX teachers can use the Exam Builder.'))

    @api.model
    def _exam_builder_ids(self, values):
        if (
            not isinstance(values, list)
            or any(type(value) is not int or value <= 0 for value in values)
            or len(values) != len(set(values))
        ):
            raise UserError(_('Expected a list of distinct resource IDs.'))
        return values

    def _exam_builder_check_exam(self, operation='read'):
        self._exam_builder_check_teacher()
        self.ensure_one()
        if not self.exists():
            raise UserError(_('This exam no longer exists.'))
        self.check_access(operation)
        if not self.is_exam_builder_exam:
            raise UserError(_('Select a resource whose type is Exam.'))

    @api.model
    def get_exam_builder_options(self):
        self._exam_builder_check_teacher()
        return {
            'exams': [
                {'value': exam.id, 'label': exam.display_name}
                for exam in self.search([('type_id.name', '=', 'Exam')], order='display_name, id')
            ],
            'tags': [
                {'value': tag.id, 'label': tag.name}
                for tag in self.env['aps.resource.tags'].search([], order='name, id')
            ],
            'types': [
                {'value': resource_type.id, 'label': resource_type.name}
                for resource_type in self.env['aps.resource.types'].search([])
            ],
            'subjects': [
                {'value': subject.id, 'label': subject.display_name}
                for subject in self.env['aps.subject'].search([], order='name, id')
            ],
            'form_view_id': self.env.ref('aps_sis.view_aps_resources_form').id,
        }

    def action_open_exam_builder(self):
        self._exam_builder_check_exam()
        action = self.env['ir.actions.client']._for_xml_id('aps_sis.action_aps_exam_builder')
        action['context'] = {'exam_resource_id': self.id}
        return action

    def _exam_builder_graph(self):
        resources = self
        frontier = self
        while frontier:
            frontier.check_access('read')
            children = frontier.mapped('child_ids')
            children.check_access('read')
            frontier = children - resources
            resources |= children
        return {
            resource.id: resource.child_ids.sorted(
                key=lambda child: (child.sequence, child.id)
            ).ids
            for resource in resources
        }, resources

    def _exam_builder_tree(self):
        graph, resources = self._exam_builder_graph()
        by_id = {resource.id: resource for resource in resources}
        counts = Counter()

        def build(resource_id, path):
            if resource_id in path:
                raise UserError(_('The linked resources contain a cycle. Fix it in the resource form.'))
            resource = by_id[resource_id]
            path = [*path, resource_id]
            counts[resource_id] += 1
            return {
                **resource._exam_builder_resource_data(),
                'key': '-'.join(map(str, path)),
                'path': path[1:],
                'children': [build(child_id, path) for child_id in graph[resource_id]],
            }

        tree = [build(resource_id, [self.id]) for resource_id in graph[self.id]]
        return tree, counts

    def _exam_builder_resource_data(self):
        self.ensure_one()
        return {
            'id': self.id,
            'display_name': self.display_name,
            'marks': self.marks,
            'sequence': self.sequence,
            'description': self.description or '',
            'tags': [{'id': tag.id, 'name': tag.name} for tag in self.tag_ids],
        }

    def get_exam_builder_data(
        self, tag_ids=None, type_ids=None, offset=0, subject_ids=None, child_filter='all',
    ):
        self._exam_builder_check_exam()
        tag_ids = self._exam_builder_ids(tag_ids if tag_ids is not None else [])
        type_ids = self._exam_builder_ids(type_ids if type_ids is not None else [])
        subject_ids = self._exam_builder_ids(subject_ids if subject_ids is not None else [])
        if child_filter not in ('all', 'has_children', 'without_children'):
            raise UserError(_('Select a valid linked-resources filter.'))
        for model, record_ids in (
            ('aps.resource.tags', tag_ids), ('aps.resource.types', type_ids),
            ('aps.subject', subject_ids),
        ):
            records = self.env[model].browse(record_ids).exists()
            if len(records) != len(record_ids):
                raise UserError(_('A selected filter no longer exists. Refresh the builder.'))
            records.check_access('read')
        if type(offset) is not int or offset < 0 or offset % 50:
            raise UserError(_('Invalid resource page.'))
        tree, counts = self._exam_builder_tree()
        # Ancestors must never be offered: linking one would create a cycle.
        ancestors = self
        frontier = self
        while frontier:
            frontier = frontier.mapped('parent_ids') - ancestors
            ancestors |= frontier
        domain = [('id', 'not in', list(counts) + ancestors.ids)]
        if tag_ids:
            domain.append(('tag_ids', 'in', tag_ids))
        if type_ids:
            domain.append(('type_id', 'in', type_ids))
        if subject_ids:
            domain.append(('subjects', 'in', subject_ids))
        if child_filter == 'has_children':
            domain.append(('child_ids', '!=', False))
        elif child_filter == 'without_children':
            domain.append(('child_ids', '=', False))
        candidates = self.search(domain, order='display_name, id', offset=offset, limit=50)
        return {
            'exam': self._exam_builder_resource_data(),
            'tree': tree,
            'occurrences': dict(counts),
            'root_ids': self.child_ids.sorted(key=lambda child: (child.sequence, child.id)).ids,
            'candidates': [resource._exam_builder_resource_data() for resource in candidates],
            'candidate_count': self.search_count(domain),
        }

    def _exam_builder_lock(self, expected_root_ids):
        self._exam_builder_check_exam('write')
        self._exam_builder_ids(expected_root_ids)
        # Serialize link mutations so concurrent builders cannot overwrite each other.
        self.flush_recordset(['child_ids'])
        self.env.cr.execute('SELECT id FROM aps_resources WHERE id = %s FOR UPDATE', [self.id])
        self.invalidate_recordset(['child_ids'])
        if self.child_ids.sorted(key=lambda child: (child.sequence, child.id)).ids != expected_root_ids:
            raise UserError(_('The exam links or order changed. Refresh the builder and try again.'))

    def _exam_builder_set_links(self, resources):
        detached = self.child_ids - resources
        self.write({
            'child_ids': [fields.Command.set(resources.ids)],
            'has_child_resources': 'yes' if resources else 'no',
        })
        for resource in detached:
            if resource.primary_parent_id == self:
                resource.check_access('write')
                resource.write({'primary_parent_id': resource.parent_ids[:1].id or False})

    def exam_builder_add(self, resource_ids, expected_root_ids):
        self._exam_builder_lock(expected_root_ids)
        resource_ids = self._exam_builder_ids(resource_ids)
        if not resource_ids:
            raise UserError(_('Select resources to add.'))
        resources = self.browse(resource_ids).exists()
        if len(resources) != len(resource_ids):
            raise UserError(_('One of the selected resources no longer exists.'))
        resources.check_access('read')
        _tree, counts = self._exam_builder_tree()
        if self.id in resource_ids or set(resource_ids) & set(counts):
            raise UserError(_('A selected resource is already included in the exam.'))
        for resource in resources:
            graph, _records = resource._exam_builder_graph()
            if self.id in graph:
                raise UserError(_('Adding this resource would create a cycle.'))
            resource._exam_builder_tree()
        self._exam_builder_set_links(self.child_ids | resources)
        return True

    def exam_builder_remove(self, path, mode, expected_root_ids):
        self._exam_builder_lock(expected_root_ids)
        self._exam_builder_ids(path)
        if not path or mode not in ('tree', 'child'):
            raise UserError(_('Invalid resource removal.'))
        graph, _resources = self._exam_builder_graph()
        previous = self.id
        for resource_id in path:
            if resource_id not in graph.get(previous, []):
                raise UserError(_('This resource path changed. Refresh the builder and try again.'))
            previous = resource_id
        if mode == 'child' and len(path) < 2:
            raise UserError(_('Only a child resource can be removed using this option.'))
        self._exam_builder_tree()
        roots = self.child_ids - self.browse(path[0])
        if mode == 'child':
            target_id = path[-1]
            contains_target = {}

            def contains(resource_id):
                if resource_id not in contains_target:
                    contains_target[resource_id] = resource_id == target_id or any(
                        contains(child_id) for child_id in graph[resource_id]
                    )
                return contains_target[resource_id]

            def retained(resource_id):
                if resource_id == target_id:
                    return []
                if not contains(resource_id):
                    return [resource_id]
                return [
                    retained_id
                    for child_id in graph[resource_id]
                    for retained_id in retained(child_id)
                ]

            replacement_ids = list(dict.fromkeys(retained(path[0])))
            roots |= self.browse(replacement_ids)
            ordered_ids = []
            for root_id in expected_root_ids:
                for resource_id in replacement_ids if root_id == path[0] else [root_id]:
                    if resource_id not in ordered_ids:
                        ordered_ids.append(resource_id)
            self.browse(ordered_ids).check_access('write')
            for sequence, resource in enumerate(self.browse(ordered_ids), start=1):
                resource.write({'sequence': sequence * 10})
        self._exam_builder_set_links(roots)
        return True

    def exam_builder_reorder(self, resource_ids, expected_root_ids):
        self._exam_builder_lock(expected_root_ids)
        self._exam_builder_ids(resource_ids)
        if set(resource_ids) != set(self.child_ids.ids):
            raise UserError(_('Only the complete first-level resource list can be reordered.'))
        resources = self.browse(resource_ids)
        resources.check_access('write')
        for sequence, resource in enumerate(resources, start=1):
            resource.write({'sequence': sequence * 10})
        return True
