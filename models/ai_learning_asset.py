import base64
import binascii
import hashlib
import logging
import re
from html import unescape
from urllib.parse import urlsplit

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.mimetypes import guess_mimetype


_IMAGE_TAG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_IMAGE_SRC_RE = re.compile(
    r"""(?P<prefix>\bsrc\s*=\s*)(?P<quote>["'])(?P<source>[^"']*)(?P=quote)""",
    re.IGNORECASE,
)
_ATTACHMENT_IMAGE_PATH_RE = re.compile(
    r"^/web/(?:image|content)/(?:ir\.attachment/)?(\d+)(?:[-/].*)?$"
)
_FIELD_IMAGE_PATH_RE = re.compile(
    r"^/web/image/([\w.]+)/(\d+)/(\w+)(?:/.*)?$"
)
_IMAGE_DATA_URI_RE = re.compile(
    r"^data:(image/[\w.+-]+);base64,([A-Za-z0-9+/=\r\n]+)$",
    re.IGNORECASE,
)
_RATING_VALUES = ("great", "ok", "wrong", "ugly", "unhelpful")
_logger = logging.getLogger(__name__)


class APSLearningAsset(models.Model):
    _name = 'aps.learning.asset'
    _description = 'Reusable Learning Asset'
    _order = 'name, id'

    name = fields.Char(
        string='Name',
        required=True,
        index=True,
    )
    image = fields.Image(
        string='Image',
        required=False,
        max_width=2048,
        max_height=2048,
    )
    source_attachment_id = fields.Many2one(
        'ir.attachment',
        string='Source Attachment',
        index=True,
        ondelete='cascade',
        copy=False,
        help='Existing image storage referenced by this asset; the image bytes are not copied.',
    )
    source_model = fields.Char(index=True, copy=False)
    source_res_id = fields.Integer(index=True, copy=False)
    source_field = fields.Char(index=True, copy=False)
    image_preview = fields.Image(
        string='Image Preview',
        compute='_compute_image_preview',
        max_width=2048,
        max_height=2048,
    )
    image_url = fields.Char(compute='_compute_image_url')
    rating_ids = fields.One2many(
        'aps.learning.asset.rating',
        'asset_id',
        string='Ratings',
        groups='aps_sis.group_aps_manager',
    )
    rating_average = fields.Float(
        string='Average Rating',
        compute='_compute_rating_summary',
        store=True,
        digits=(16, 2),
    )
    rating_count = fields.Integer(
        string='Rating Count',
        compute='_compute_rating_summary',
        store=True,
    )
    description = fields.Text(
        help=(
            'Describe the learning topic or what the image explains. '
            'Do not include student answers or private chat details in shared assets.'
        ),
    )
    alt_text = fields.Char(
        string='Alternative Text',
        help='Briefly describe the image for learners using assistive technology.',
    )
    topic = fields.Char(
        index=True,
        help='A concise topic label used to find and reuse this asset.',
    )
    subject_ids = fields.Many2many(
        'aps.subject',
        'aps_learning_asset_subject_rel',
        'asset_id',
        'subject_id',
        string='Subjects',
    )
    creation_method = fields.Selection(
        [
            ('ai_tutor', 'AI Tutor Generated'),
            ('manual', 'Manually Added'),
        ],
        string='Creation Method',
        required=True,
        default='manual',
        index=True,
    )
    generated_at = fields.Datetime(
        string='Generated At',
        index=True,
    )
    generation_model = fields.Char(
        string='Generation Model',
        help='Model name recorded as provenance when AI Tutor generated this image.',
    )
    generation_cost = fields.Float(
        string='Generation Cost',
        digits=(16, 6),
        readonly=True,
        copy=False,
        help='Provider-reported cost, or the model estimate when actual cost is unavailable.',
    )
    generation_cost_basis = fields.Selection(
        [
            ('provider_reported', 'Provider Reported'),
            ('estimated', 'Estimated'),
            ('unavailable', 'Unavailable'),
        ],
        string='Cost Basis',
        readonly=True,
        copy=False,
        default='unavailable',
    )
    tutor_owner_id = fields.Many2one(
        'res.users',
        string='Tutor Owner',
        index=True,
        ondelete='cascade',
        help='Private tutor-generated assets are visible only to this user.',
    )
    origin_model = fields.Char(
        string='Origin Model',
        index=True,
        groups='aps_sis.group_aps_teacher',
        help='Technical model name for the record that prompted asset creation; informational only.',
    )
    origin_res_id = fields.Integer(
        string='Origin Record ID',
        index=True,
        groups='aps_sis.group_aps_teacher',
        help='Record ID for the origin context; this is not a foreign-key relationship.',
    )
    context_model = fields.Char(
        string='Context Model',
        index=True,
        groups='aps_sis.group_aps_teacher',
        help='Technical model name of the record that initiated the tutor session.',
    )
    context_res_id = fields.Integer(
        string='Context Record ID',
        index=True,
        groups='aps_sis.group_aps_teacher',
        help='Record ID of the initiating context; this is not a foreign-key relationship.',
    )
    active = fields.Boolean(
        default=True,
        help='Archived assets are excluded from normal searches and future reuse.',
    )

    _sql_constraints = [
        (
            'source_attachment_unique',
            'unique(source_attachment_id)',
            'An attachment can be linked to only one learning asset.',
        ),
        (
            'source_field_unique',
            'unique(source_model, source_res_id, source_field)',
            'An image field can be linked to only one learning asset.',
        ),
    ]

    @api.constrains('origin_model', 'origin_res_id')
    def _check_origin_reference(self):
        for asset in self:
            if asset.origin_model or asset.origin_res_id:
                if not asset.origin_model or not asset.origin_res_id or asset.origin_res_id < 1:
                    raise ValidationError(
                        _('Origin Model and a positive Origin Record ID must be provided together.')
                    )

    @api.constrains('image', 'source_attachment_id', 'source_model', 'source_res_id', 'source_field')
    def _check_image_source(self):
        for asset in self:
            has_field_source = bool(
                asset.source_model or asset.source_res_id or asset.source_field
            )
            if has_field_source and not (
                asset.source_model and asset.source_res_id and asset.source_field
            ):
                raise ValidationError(
                    _('Source Model, Source Record ID, and Source Field must be provided together.')
                )
            if asset.source_attachment_id and has_field_source:
                raise ValidationError(
                    _('Choose either a source attachment or a source image field, not both.')
                )
            if not (asset.image or asset.source_attachment_id or has_field_source):
                raise ValidationError(_('A learning asset must reference an image.'))

    @api.constrains('source_attachment_id')
    def _check_source_attachment_unique(self):
        for asset in self.filtered('source_attachment_id'):
            duplicate = self.sudo().search_count([
                ('id', '!=', asset.id),
                ('source_attachment_id', '=', asset.source_attachment_id.id),
            ])
            if duplicate:
                raise ValidationError(_('An attachment can be linked to only one learning asset.'))

    @api.constrains('source_model', 'source_res_id', 'source_field')
    def _check_source_field_unique(self):
        for asset in self.filtered('source_model'):
            duplicate = self.sudo().search_count([
                ('id', '!=', asset.id),
                ('source_model', '=', asset.source_model),
                ('source_res_id', '=', asset.source_res_id),
                ('source_field', '=', asset.source_field),
            ])
            if duplicate:
                raise ValidationError(_('An image field can be linked to only one learning asset.'))

    @api.constrains('context_model', 'context_res_id')
    def _check_context_reference(self):
        for asset in self:
            if asset.context_model or asset.context_res_id:
                if not asset.context_model or not asset.context_res_id or asset.context_res_id < 1:
                    raise ValidationError(
                        _('Context Model and a positive Context Record ID must be provided together.')
                    )

    @api.depends('image', 'source_attachment_id', 'source_model', 'source_res_id', 'source_field')
    def _compute_image_preview(self):
        for asset in self:
            if asset.image:
                asset.image_preview = asset.with_context(bin_size=False).image
            elif asset.source_attachment_id:
                asset.image_preview = asset.source_attachment_id.datas
            elif asset.source_model and asset.source_res_id and asset.source_field:
                source = self.env[asset.source_model].browse(asset.source_res_id).exists()
                if source:
                    source.check_access('read')
                    source.check_field_access_rights('read', [asset.source_field])
                    asset.image_preview = source[asset.source_field]
                else:
                    asset.image_preview = False
            else:
                asset.image_preview = False

    @api.depends('image', 'source_attachment_id', 'source_model', 'source_res_id', 'source_field')
    def _compute_image_url(self):
        for asset in self:
            if asset.source_attachment_id:
                asset.image_url = '/web/image/ir.attachment/%s/datas' % asset.source_attachment_id.id
            elif asset.source_model and asset.source_res_id and asset.source_field:
                asset.image_url = '/web/image/%s/%s/%s' % (
                    asset.source_model,
                    asset.source_res_id,
                    asset.source_field,
                )
            elif asset.image:
                asset.image_url = '/web/image/aps.learning.asset/%s/image' % asset.id
            else:
                asset.image_url = False

    @api.depends('rating_ids.score')
    def _compute_rating_summary(self):
        if not self:
            return
        ratings = self.env['aps.learning.asset.rating'].sudo().search([
            ('asset_id', 'in', self.ids),
        ])
        totals = {}
        for rating in ratings:
            total, count = totals.get(rating.asset_id.id, (0, 0))
            totals[rating.asset_id.id] = (total + rating.score, count + 1)
        for asset in self:
            total, count = totals.get(asset.id, (0, 0))
            asset.rating_average = round(total / count, 2) if count else 0.0
            asset.rating_count = count

    def _get_image_attachment(self):
        self.ensure_one()
        if self.source_attachment_id:
            return self.source_attachment_id
        return self.env['ir.attachment'].sudo().search([
            ('res_model', '=', self._name),
            ('res_id', '=', self.id),
            ('res_field', '=', 'image'),
        ], limit=1)

    def _get_image_bytes(self):
        self.ensure_one()
        self.check_access('read')
        if self.source_attachment_id:
            attachment = self.source_attachment_id
            attachment.check_access('read')
            image_bytes = attachment.raw
        elif self.source_model and self.source_res_id and self.source_field:
            source = self.env[self.source_model].browse(self.source_res_id).exists()
            if not source:
                raise UserError(_('The image source record no longer exists.'))
            source.check_access('read')
            source.check_field_access_rights('read', [self.source_field])
            value = source[self.source_field]
            if not value:
                raise UserError(_('The image source no longer contains an image.'))
            image_bytes = value if isinstance(value, bytes) else base64.b64decode(value)
        else:
            image = self.with_context(bin_size=False).image
            if not image:
                raise UserError(_('The learning asset no longer contains an image.'))
            image_bytes = base64.b64decode(image)
        if not image_bytes:
            raise UserError(_('The image data could not be read.'))
        return image_bytes

    def _get_image_data_url(self):
        self.ensure_one()
        image_bytes = self._get_image_bytes()
        attachment = self._get_image_attachment()
        mime_type = (
            attachment.mimetype
            if attachment and (attachment.mimetype or '').startswith('image/')
            else guess_mimetype(image_bytes)
        )
        if not mime_type or not mime_type.startswith('image/') or mime_type == 'image/svg+xml':
            raise UserError(_('The image has an unsupported format.'))
        return 'data:%s;base64,%s' % (
            mime_type,
            base64.b64encode(image_bytes).decode('ascii'),
        )

    @api.model
    def _get_or_create_for_attachment(self, attachment, name=None):
        attachment.ensure_one()
        attachment.check_access('read')
        if not (attachment.mimetype or '').startswith('image/'):
            raise UserError(_('The attachment is not an image.'))
        if attachment.res_model == self._name and attachment.res_field == 'image':
            asset = self.sudo().browse(attachment.res_id).exists().with_user(self.env.user)
            if asset:
                asset.check_access('read')
                return asset
        asset = self.sudo().search([
            ('source_attachment_id', '=', attachment.id),
        ], limit=1)
        if asset:
            asset = asset.with_user(self.env.user)
            asset.check_access('read')
            return asset
        asset = self.sudo().create({
            'name': name or attachment.name or _('Image'),
            'source_attachment_id': attachment.id,
            'creation_method': 'manual',
        }).with_user(self.env.user)
        asset.check_access('read')
        return asset

    @api.model
    def _get_or_create_for_source_field(self, source, field_name, name=None):
        source.ensure_one()
        source.check_access('read')
        source.check_field_access_rights('read', [field_name])
        image_field = source._fields.get(field_name)
        if not image_field or image_field.type != 'binary':
            raise UserError(_('The image URL does not point to a binary image field.'))
        value = source[field_name]
        if not value:
            raise UserError(_('The image source field is empty.'))
        asset = self.sudo().search([
            ('source_model', '=', source._name),
            ('source_res_id', '=', source.id),
            ('source_field', '=', field_name),
        ], limit=1)
        if asset:
            asset = asset.with_user(self.env.user)
            asset.check_access('read')
            return asset
        attachment = self.env['ir.attachment'].sudo().search([
            ('res_model', '=', source._name),
            ('res_id', '=', source.id),
            ('res_field', '=', field_name),
        ], limit=1)
        if attachment:
            return self._get_or_create_for_attachment(
                attachment.with_user(self.env.user), name=name
            )
        asset = self.sudo().create({
            'name': name or source.display_name or field_name,
            'source_model': source._name,
            'source_res_id': source.id,
            'source_field': field_name,
            'creation_method': 'manual',
        }).with_user(self.env.user)
        asset.check_access('read')
        return asset

    @api.model
    def _get_or_create_from_image_source(self, source, source_record=None, name=None):
        source = unescape((source or '').strip())
        data_match = _IMAGE_DATA_URI_RE.fullmatch(source)
        if data_match:
            if not source_record:
                raise UserError(_('Inline images must be attached to a source record.'))
            source_record.ensure_one()
            source_record.check_access('read')
            try:
                image_bytes = base64.b64decode(data_match.group(2), validate=True)
            except (ValueError, binascii.Error) as exc:
                raise ValidationError(_('The inline image contains invalid base64 data.')) from exc
            if not image_bytes:
                raise ValidationError(_('The inline image is empty.'))
            mime_type = data_match.group(1).lower()
            if mime_type == 'image/jpg':
                mime_type = 'image/jpeg'
            if guess_mimetype(image_bytes) != mime_type:
                raise ValidationError(_('The inline image format does not match its data.'))
            checksum = hashlib.sha256(image_bytes).hexdigest()[:16]
            extension = mime_type.split('/', 1)[1].replace('jpeg', 'jpg')
            existing_attachments = self.env['ir.attachment'].sudo().search([
                ('checksum', '=', hashlib.sha1(image_bytes).hexdigest()),
                ('mimetype', '=like', 'image/%'),
            ])
            for existing_attachment in existing_attachments:
                existing_attachment = existing_attachment.with_user(self.env.user)
                try:
                    existing_attachment.check_access('read')
                except AccessError:
                    continue
                if existing_attachment.raw == image_bytes:
                    return self._get_or_create_for_attachment(
                        existing_attachment,
                        name=name,
                    )
            attachment = self.env['ir.attachment'].search([
                ('checksum', '=', hashlib.sha1(image_bytes).hexdigest()),
                ('res_model', '=', source_record._name),
                ('res_id', '=', source_record.id),
            ], limit=1)
            if not attachment:
                source_record.check_access('write')
                attachment = self.env['ir.attachment'].create({
                    'name': name or '%s-%s.%s' % (source_record._name, checksum, extension),
                    'type': 'binary',
                    'datas': base64.b64encode(image_bytes).decode('ascii'),
                    'mimetype': mime_type,
                    'res_model': source_record._name,
                    'res_id': source_record.id,
                })
            return self._get_or_create_for_attachment(attachment, name=name)

        parsed = urlsplit(source)
        if parsed.scheme or parsed.netloc:
            return self.browse()
        attachment_match = _ATTACHMENT_IMAGE_PATH_RE.fullmatch(parsed.path)
        if attachment_match:
            attachment = self.env['ir.attachment'].browse(int(attachment_match.group(1))).exists()
            if not attachment:
                record_label = (
                    '%s,%s' % (source_record._name, source_record.id)
                    if source_record
                    else 'unknown source record'
                )
                _logger.warning(
                    'Ignoring missing HTML image attachment %s referenced by %s',
                    attachment_match.group(1),
                    record_label,
                )
                return self.browse()
            return self._get_or_create_for_attachment(attachment, name=name)
        field_match = _FIELD_IMAGE_PATH_RE.fullmatch(parsed.path)
        if field_match:
            model_name, record_id, field_name = field_match.groups()
            if model_name not in self.env.registry.models:
                raise UserError(_('The image source model does not exist.'))
            source_record = self.env[model_name].browse(int(record_id)).exists()
            if not source_record:
                raise UserError(_('The image source record no longer exists.'))
            if model_name == self._name and field_name in ('image', 'image_preview'):
                source_record.check_access('read')
                return source_record
            return self._get_or_create_for_source_field(
                source_record, field_name, name=name
            )
        return self.browse()

    @api.model
    def _prepare_html_image_assets(self, html_value, source_record=None):
        html_value = str(html_value or '')
        if not html_value or '<img' not in html_value.lower():
            return html_value, self.browse()
        assets = self.browse()
        updated_html = html_value
        inline_assets = {}

        for image_match in reversed(list(_IMAGE_TAG_RE.finditer(html_value))):
            tag = image_match.group(0)
            source_match = _IMAGE_SRC_RE.search(tag)
            if not source_match:
                continue
            source = unescape(source_match.group('source').strip())
            cache_key = source if source.startswith('data:image/') else False
            asset = inline_assets.get(cache_key) if cache_key else False
            if not asset:
                asset = self._get_or_create_from_image_source(
                    source,
                    source_record=source_record,
                    name=(source_record.display_name if source_record else False),
                )
            if not asset:
                continue
            assets |= asset
            if cache_key:
                inline_assets[cache_key] = asset
                attachment = asset.source_attachment_id
                replacement = '/web/image/ir.attachment/%s/datas' % attachment.id
                new_tag = (
                    tag[:source_match.start()]
                    + source_match.group('prefix')
                    + source_match.group('quote')
                    + replacement
                    + source_match.group('quote')
                    + tag[source_match.end():]
                )
                updated_html = (
                    updated_html[:image_match.start()]
                    + new_tag
                    + updated_html[image_match.end():]
                )
        return updated_html, assets

    @api.model
    def _sync_html_image_assets(self, records, field_names):
        if self.env.context.get('_skip_learning_asset_image_sync'):
            return
        for record in records:
            values = {}
            for field_name in field_names:
                field = record._fields.get(field_name)
                if not field or field.type != 'html':
                    continue
                html_value = record[field_name] or ''
                updated_html, _assets = self._prepare_html_image_assets(
                    html_value,
                    source_record=record,
                )
                if updated_html != html_value:
                    values[field_name] = updated_html
            if values:
                record.with_context(
                    _skip_learning_asset_image_sync=True,
                    _skip_image_processing=True,
                ).write(values)

    def _rate_for_current_user(self, selections):
        self.ensure_one()
        self.check_access('read')
        self._get_image_bytes()
        if (
            not isinstance(selections, list)
            or any(not isinstance(value, str) or value not in _RATING_VALUES for value in selections)
            or len(set(selections)) != len(selections)
            or (('great' in selections or 'ok' in selections) and len(selections) != 1)
        ):
            raise ValidationError(_('Choose Great, OK, or one or more negative ratings.'))
        rating_values = [value for value in _RATING_VALUES if value in selections]
        Rating = self.env['aps.learning.asset.rating'].sudo()
        rating = Rating.search([
            ('asset_id', '=', self.id),
            ('user_id', '=', self.env.uid),
        ], limit=1)
        if not rating_values:
            rating.unlink()
            return []
        if rating:
            rating.write({'rating_json': rating_values})
        else:
            Rating.create({
                'asset_id': self.id,
                'user_id': self.env.uid,
                'rating_json': rating_values,
            })
        return rating_values

    def _get_current_user_rating(self):
        self.ensure_one()
        self.check_access('read')
        rating = self.env['aps.learning.asset.rating'].sudo().search([
            ('asset_id', '=', self.id),
            ('user_id', '=', self.env.uid),
        ], limit=1)
        return rating.rating_json or [] if rating else []


class APSLearningAssetRating(models.Model):
    _name = 'aps.learning.asset.rating'
    _description = 'Learning Asset User Rating'
    _order = 'id'

    asset_id = fields.Many2one(
        'aps.learning.asset',
        required=True,
        index=True,
        ondelete='cascade',
    )
    user_id = fields.Many2one(
        'res.users',
        required=True,
        index=True,
        ondelete='cascade',
    )
    rating_json = fields.Json(
        required=True,
        default=list,
        help='Great, OK, and/or negative reasons selected by this user.',
    )
    score = fields.Integer(compute='_compute_score', store=True)

    _sql_constraints = [
        (
            'asset_user_unique',
            'unique(asset_id, user_id)',
            'Each user can rate an image only once.',
        ),
    ]

    @api.depends('rating_json')
    def _compute_score(self):
        for rating in self:
            selections = rating.rating_json or []
            if 'great' in selections:
                rating.score = 2
            elif 'ok' in selections:
                rating.score = 1
            else:
                rating.score = -sum(
                    value in ('wrong', 'ugly', 'unhelpful')
                    for value in selections
                )
