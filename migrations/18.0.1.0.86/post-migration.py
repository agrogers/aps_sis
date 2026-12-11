from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    asset_model = env["aps.learning.asset"]
    for model_name in ("aps.resources", "aps.resource.submission"):
        model = env[model_name].with_context(active_test=False)
        html_fields = [
            field_name
            for field_name, field in model._fields.items()
            if field.type == "html" and not field.related
        ]
        if not html_fields:
            continue
        last_id = 0
        while True:
            records = model.search(
                [("id", ">", last_id)],
                order="id",
                limit=200,
            )
            if not records:
                break
            asset_model._sync_html_image_assets(records, html_fields)
            last_id = records[-1].id
