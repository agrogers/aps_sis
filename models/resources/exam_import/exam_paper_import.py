"""Core model for IGCSE exam paper imports: fields, shared helpers, and lifecycle.

Workflow logic lives in sibling modules that extend this model:
- exam_render.py  : PDF page rendering
- exam_analyse.py : AI vision analysis of rendered pages
- exam_detect.py  : section detection from page analyses
- exam_build.py   : resource building and section image cropping
- exam_ocr.py     : OCR of section images
- exam_section.py / exam_page.py / exam_run.py / exam_resource.py : related models
"""
import logging
import re
from io import BytesIO

from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

_logger = logging.getLogger(__name__)


class APSExamPaperImport(models.Model):
    _name = 'aps.exam.paper.import'
    _description = 'IGCSE Exam Paper Import'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'create_date desc'

    _CROP_LEFT = 75
    _CROP_TOP = 85
    _CROP_RIGHT = 75
    _CROP_BOTTOM = 100

    name = fields.Char(required=True, tracking=True)
    resource_id = fields.Many2one(
        'aps.resources', string='Exam Resource', required=True,
        ondelete='cascade', index=True, tracking=True,
    )
    question_attachment_id = fields.Many2one(
        'ir.attachment', string='Question PDF', required=True,
        ondelete='restrict', readonly=True,
    )
    mark_scheme_attachment_id = fields.Many2one(
        'ir.attachment', string='Mark Scheme PDF', required=True,
        ondelete='restrict', readonly=True,
    )
    state = fields.Selection([
        ('draft', 'Draft'),
        ('uploaded', 'Rendered'),
        ('analysing', 'Analysed'),
        ('building', 'Resources Built'),
        ('completed', 'Completed'),
    ], default='draft', required=True, tracking=True)
    has_issues = fields.Boolean(default=False, readonly=True, copy=False)
    ocr_started = fields.Boolean(default=False, readonly=True, copy=False)
    progress = fields.Integer(default=0, tracking=True)
    error_message = fields.Text(readonly=True)
    parser_version = fields.Char(default='1.0', readonly=True)
    ai_model_id = fields.Many2one(
        'aps.ai.model', string='Vision Analysis Model',
        domain="[('enabled', '=', True), ('provider_id.enabled', '=', True), ('supports_vision', '=', True), ('model_key', 'not ilike', '%:batch')]",
        help='Vision-capable model used to detect question regions. It must return JSON only.',
    )
    single_page_ai_model_id = fields.Many2one(
        'aps.ai.model', string='Individual Page Vision Model',
        domain="[('enabled', '=', True), ('provider_id.enabled', '=', True), ('supports_vision', '=', True), ('model_key', 'not ilike', '%:batch')]",
        help='Optional vision-capable model used when analysing an individual page. Defaults to the main vision model.',
    )
    ocr_ai_model_id = fields.Many2one(
        'aps.ai.model', string='OCR Vision Model',
        domain="[('enabled', '=', True), ('provider_id.enabled', '=', True), ('supports_vision', '=', True), ('supports_ocr', '=', True), ('model_key', 'not ilike', '%:batch')]",
        help='Optional vision-capable OCR model used to convert imported question and mark-scheme images to text.',
    )
    analysis_scope = fields.Selection([
        ('all', 'All Pages'),
        ('pending', 'Not Completed (Pending or Failed)'),
    ], default='all', required=True, string='Pages Scope',
        help='Controls which rendered pages the "Analyse Pages" and "OCR" buttons process.')
    render_dpi = fields.Integer(default=300, required=True)
    batch_processing = fields.Boolean(
        string='Batch Processing',
        help='Submit page analysis and section OCR requests through OpenRouter Batch. '
        'The highest-priority enabled batch model with the required capabilities will be used.',
    )
    crop_margin_left = fields.Integer(
        string='Left', default=_CROP_LEFT, required=True,
        help='Reference pixels at a 1500 px page height; scaled to the rendered page size.',
    )
    crop_margin_right = fields.Integer(
        string='Right', default=_CROP_RIGHT, required=True,
        help='Reference pixels at a 1500 px page height; scaled to the rendered page size.',
    )
    crop_margin_top = fields.Integer(
        string='Top', default=_CROP_TOP, required=True,
        help='Reference pixels at a 1500 px page height; scaled to the rendered page size.',
    )
    crop_margin_bottom = fields.Integer(
        string='Bottom', default=_CROP_BOTTOM, required=True,
        help='Reference pixels at a 1500 px page height; scaled to the rendered page size.',
    )
    page_ids = fields.One2many('aps.exam.paper.page', 'import_id', string='Rendered Pages')
    page_count = fields.Integer(compute='_compute_counts')
    section_ids = fields.One2many('aps.exam.paper.section', 'import_id', string='Detected Sections')
    section_count = fields.Integer(compute='_compute_counts')
    child_resource_count = fields.Integer(compute='_compute_child_resource_count')
    started_at = fields.Datetime(readonly=True)
    completed_at = fields.Datetime(readonly=True)

    _CROP_Y_ADJUSTMENT = 6
    _CROP_REFERENCE_HEIGHT_PIXELS = 1500
    _SECTION_CROP_MIN_HEIGHT = 150
    _WEBP_QUALITY = 80
    _WEBP_METHOD = 6
    _LABEL_Y_TOLERANCE = 0.025
    _CONTINUATION_TOP_LIMIT = 0.20

    _sql_constraints = [
        ('resource_import_unique', 'unique(resource_id, question_attachment_id, mark_scheme_attachment_id)',
         'This pair of PDFs has already been imported for the resource.'),
    ]

    def write(self, vals):
        if 'state' in vals and 'has_issues' not in vals:
            vals = dict(vals, has_issues=False, error_message=False)
        return super().write(vals)

    def _record_issue(self, stage, details):
        self.ensure_one()
        details = str(details)
        self.write({'has_issues': True, 'error_message': details})
        body = Markup('<p><strong>%s issue:</strong></p><pre>%s</pre>') % (
            escape(stage), escape(details),
        )
        self.message_post(body=body, subtype_xmlid='mail.mt_note')

    def _clear_issues(self):
        self.write({'has_issues': False, 'error_message': False})

    def _execute_workflow_action(self, stage, callback):
        self.ensure_one()
        try:
            with self.env.cr.savepoint():
                result = callback()
        except Exception as exc:
            _logger.exception(
                'Exam paper import %s stage failed for %s',
                stage, self.display_name,
            )
            self._record_issue(stage, exc)
            return self._notification(
                _('Issue during %s') % stage,
                _('See the chatter for details: %s') % exc,
                'danger',
                next=self._open_form(),
            )
        self._clear_issues()
        return result

    @api.constrains(
        'crop_margin_left', 'crop_margin_right', 'crop_margin_top', 'crop_margin_bottom',
    )
    def _check_crop_margins(self):
        for record in self:
            if any(record[field_name] < 0 for field_name in (
                'crop_margin_left', 'crop_margin_right',
                'crop_margin_top', 'crop_margin_bottom',
            )):
                raise ValidationError(_('Crop margins must be zero or greater.'))

    @api.depends('section_ids', 'page_ids')
    def _compute_counts(self):
        for record in self:
            record.section_count = len(record.section_ids)
            record.page_count = len(record.page_ids)

    @api.depends('resource_id', 'resource_id.child_ids')
    def _compute_child_resource_count(self):
        for record in self:
            record.child_resource_count = len(record._get_descendant_resources())

    def _get_descendant_resources(self):
        """Return all descendants (children, grandchildren, etc.) of the exam paper resource."""
        self.ensure_one()
        descendants = self.env['aps.resources']
        frontier = self.resource_id.child_ids
        while frontier:
            descendants |= frontier
            frontier = frontier.child_ids - descendants
        return descendants

    def action_open_child_resources(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Child Resources'),
            'res_model': 'aps.resources',
            'view_mode': 'list,form',
            'domain': [('id', 'in', self._get_descendant_resources().ids)],
        }

    def _get_batch_ai_model(self, require_ocr=False):
        self.ensure_one()
        model = self.env['aps.ai.model']._get_batch_generation_candidate(
            require_vision=True,
            require_ocr=require_ocr,
        )
        if not model:
            if require_ocr:
                raise UserError(_(
                    'No enabled OpenRouter Batch model with vision and OCR support is configured.'
                ))
            raise UserError(_(
                'No enabled OpenRouter Batch model with vision support is configured.'
            ))
        return model

    @api.model
    def create_from_resource(self, resource):
        """Create an import job from attachments linked to an existing resource.

        Filenames are deliberately used only for selecting the two source files;
        stable section keys are used later for idempotent resource creation.
        """
        resource.ensure_one()
        if not resource.exists():
            raise UserError(_('The exam-paper resource no longer exists.'))
        attachments = self.env['ir.attachment'].search([
            ('res_model', '=', resource._name),
            ('res_id', '=', resource.id),
            ('type', '=', 'binary'),
        ])
        question = attachments.filtered(lambda a: 'que' in (a.name or '').casefold())
        mark_scheme = attachments.filtered(
            lambda a: any(marker in (a.name or '').casefold() for marker in ('rms', 'msc'))
        )
        if len(question) != 1 or len(mark_scheme) != 1:
            raise UserError(_(
                'Exactly one question-paper attachment containing "que" and one '
                'mark-scheme attachment containing "rms" or "msc" are required. '
                'Found %s and %s.'
            ) % (len(question), len(mark_scheme)))
        if question.mimetype not in ('application/pdf', 'application/octet-stream'):
            raise ValidationError(_('The question-paper attachment must be a PDF.'))
        if mark_scheme.mimetype not in ('application/pdf', 'application/octet-stream'):
            raise ValidationError(_('The mark-scheme attachment must be a PDF.'))
        existing = self.search([
            ('resource_id', '=', resource.id),
            ('question_attachment_id', '=', question.id),
            ('mark_scheme_attachment_id', '=', mark_scheme.id),
        ], limit=1)
        if existing:
            return existing
        previous = self.search([], order='create_date desc, id desc', limit=1)
        return self.create({
            'name': resource.name or _('IGCSE Exam Paper'),
            'resource_id': resource.id,
            'question_attachment_id': question.id,
            'mark_scheme_attachment_id': mark_scheme.id,
            'state': 'draft',
            'ai_model_id': previous.ai_model_id.id or False,
            'single_page_ai_model_id': previous.single_page_ai_model_id.id or False,
            'ocr_ai_model_id': previous.ocr_ai_model_id.id or False,
            'analysis_scope': previous.analysis_scope or 'all',
            'batch_processing': previous.batch_processing,
        })

    def action_open_detected_sections(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Detected Sections'),
            'res_model': 'aps.exam.paper.section',
            'view_mode': 'list,form',
            'domain': [('import_id', '=', self.id)],
        }

    def action_open_rendered_pages(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Rendered Pages'),
            'res_model': 'aps.exam.paper.page',
            'view_mode': 'list,form',
            'domain': [('import_id', '=', self.id)],
        }

    def action_open_question_identifiers(self):
        return {
            'type': 'ir.actions.act_window',
            'name': _('Identifiers...'),
            'res_model': 'aps.exam.paper.question.identifier',
            'view_mode': 'list,form',
            'target': 'current',
        }

    @staticmethod
    def _normalise_key(value):
        return re.sub(r'[^a-z0-9]', '', value.casefold()).removeprefix('q')

    @staticmethod
    def _normalise_identifier_component(value, hierarchy_level):
        component = re.sub(r'[^a-z0-9]', '', (value or '').casefold())
        if hierarchy_level == 1 and component.startswith('q') and component[1:].isdigit():
            component = component[1:]
        return component

    @staticmethod
    def _label_hierarchy_level(label):
        value = (label or '').casefold()
        if '.' in value:
            return 3
        if re.search(r'\d+[a-z](?:$|[^a-z])', value):
            return 2
        return 1

    @staticmethod
    def _attachment_bytes(attachment):
        return attachment.raw or b''

    def _scaled_crop_margin(self, pixels, page):
        if not page.height:
            return pixels
        return round(pixels * page.height / self._CROP_REFERENCE_HEIGHT_PIXELS)

    def _encode_webp(self, image):
        output = BytesIO()
        try:
            from PIL import Image, WebPImagePlugin
            Image.init()
            image.save(output, format='WEBP', quality=self._WEBP_QUALITY, method=self._WEBP_METHOD)
        except (OSError, ValueError) as exc:
            raise UserError(_('WebP encoding requires Pillow with WebP support.')) from exc
        return output.getvalue()

    def _open_form(self):
        return {
            'type': 'ir.actions.act_window', 'res_model': self._name,
            'res_id': self.id, 'view_mode': 'form', 'target': 'current',
            # The web client's _preprocessAction calls views.map(...), so the
            # views list must always be present on a returned act_window.
            'views': [(False, 'form')],
        }

    def _notification(self, title, message, msg_type='info', next=None):
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'title': title, 'message': message, 'type': msg_type, 'next': next,
        }}
