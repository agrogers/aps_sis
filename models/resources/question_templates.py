from odoo import api, fields, models, _
from odoo.tools.float_utils import float_compare


_QUESTION_TEMPLATE_TYPE_XMLID = 'aps_sis.resource_type_question_template'
_TEMPLATE_BOOLEAN_FIELDS = (
    'ai_use_model_answer',
    'ai_use_question',
    'ai_use_notes',
    'ai_use_supporting_resources',
    'ai_targeted_feedback',
    'ai_toc',
    'ai_summary',
    'ai_analysis',
    'ai_table_of_results',
    'ai_merge_responses',
    'ai_merge_response_chunks',
)
_BUILD_DEFAULT_BOOLEAN_FIELDS = (
    'ai_use_model_answer',
    'ai_use_question',
    'ai_summary',
    'ai_table_of_results',
    'ai_targeted_feedback',
    'ai_analysis',
)


class APSResourceQuestionTemplates(models.Model):
    _inherit = 'aps.resources'

    is_question_template = fields.Boolean(
        compute='_compute_is_question_template',
    )

    @api.depends('type_id')
    def _compute_is_question_template(self):
        template_type = self.env.ref(
            _QUESTION_TEMPLATE_TYPE_XMLID,
            raise_if_not_found=False,
        )
        for resource in self:
            resource.is_question_template = bool(
                template_type and resource.type_id == template_type
            )

    def _find_question_templates(self, marks=None):
        self.ensure_one()
        if self.is_question_template:
            return []

        template_type = self.env.ref(
            _QUESTION_TEMPLATE_TYPE_XMLID,
            raise_if_not_found=False,
        )
        if not template_type:
            return []

        target_marks = self.marks if marks is None else marks
        matching_templates = []
        seen_resources = set()
        seen_templates = set()
        ancestor = self
        while ancestor and ancestor.id not in seen_resources:
            seen_resources.add(ancestor.id)
            templates = ancestor.supporting_resource_ids.filtered(
                lambda template: (
                    template.type_id == template_type
                    and template.id not in seen_templates
                    and float_compare(
                        template.marks or 0.0,
                        target_marks or 0.0,
                        precision_digits=1,
                    ) == 0
                )
            ).sorted(key=lambda template: (template.sequence or 0, template.id))
            matching_templates.extend(templates)
            seen_templates.update(templates.ids)
            ancestor = ancestor.primary_parent_id
        return matching_templates

    def _question_template_values(self, templates, replace_build_defaults=False):
        self.ensure_one()
        templates = list(templates)
        if not templates:
            return {}

        values = {}
        existing_tag_ids = set(self.tag_ids.ids)
        template_tag_ids = {
            tag_id
            for template in templates
            for tag_id in template.tag_ids.ids
        }
        new_tag_ids = sorted(template_tag_ids - existing_tag_ids)
        if new_tag_ids:
            values['tag_ids'] = [(4, tag_id) for tag_id in new_tag_ids]

        existing_prompt_ids = set(self.ai_prompt_ids.ids)
        template_prompt_ids = {
            prompt_id
            for template in templates
            for prompt_id in template.ai_prompt_ids.ids
        }
        new_prompt_ids = sorted(template_prompt_ids - existing_prompt_ids)
        if new_prompt_ids:
            values['ai_prompt_ids'] = [(4, prompt_id) for prompt_id in new_prompt_ids]

        for field_name in _TEMPLATE_BOOLEAN_FIELDS:
            if any(getattr(template, field_name) for template in templates):
                values[field_name] = True
        if replace_build_defaults:
            for field_name in _BUILD_DEFAULT_BOOLEAN_FIELDS:
                values[field_name] = any(
                    getattr(template, field_name) for template in templates
                )

        template_action = next(
            (
                template.ai_action
                for template in templates
                if template.ai_action and template.ai_action != 'none'
            ),
            False,
        )
        if replace_build_defaults:
            values['ai_action'] = template_action or 'none'
        elif self.ai_action == 'none' and template_action:
            values['ai_action'] = template_action

        if not self.ai_model_id and not self.ai_model_ids:
            model_template = next(
                (
                    template for template in templates
                    if template.ai_model_id or template.ai_model_ids
                ),
                None,
            )
            if model_template:
                if model_template.ai_model_id:
                    values['ai_model_id'] = model_template.ai_model_id.id
                if model_template.ai_model_ids:
                    values['ai_model_ids'] = [
                        (6, 0, model_template.ai_model_ids.ids),
                    ]

        if not self.ai_instructions:
            instruction_template = next(
                (
                    template for template in templates
                    if template.ai_instructions
                    and template.ai_instructions.strip()
                ),
                None,
            )
            if instruction_template:
                values['ai_instructions'] = instruction_template.ai_instructions

        return values

    def action_apply_question_templates(self):
        pending = list(self)
        visited_ids = set()
        question_resources = self.browse()
        while pending:
            resource = pending.pop()
            if resource.id in visited_ids:
                continue
            visited_ids.add(resource.id)
            pending.extend(resource.child_ids)
            if (
                not resource.is_question_template
                and resource.has_question != 'no'
            ):
                question_resources |= resource

        matched_count = 0
        for resource in question_resources:
            templates = resource._find_question_templates()
            if not templates:
                continue
            matched_count += 1
            values = resource._question_template_values(templates)
            if values:
                resource.write(values)

        unmatched_count = len(question_resources) - matched_count
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': _('Question Templates Applied'),
                'message': _(
                    'Templates matched %s question(s); %s question(s) had no matching template.'
                ) % (matched_count, unmatched_count),
                'type': 'success' if matched_count else 'warning',
            },
        }
