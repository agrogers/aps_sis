def migrate(cr, version):
    cr.execute(
        """
        UPDATE aps_resource_tags
        SET name = %s
        WHERE name ILIKE %s
        """,
        ('OCR Required Visible', 'OCR Required Primary'),
    )
