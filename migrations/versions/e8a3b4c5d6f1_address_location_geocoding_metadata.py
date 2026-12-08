"""address_location_geocoding_metadata

Revision ID: e8a3b4c5d6f1
Revises: c4d7a1e39b12
Create Date: 2026-11-30 11:45:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e8a3b4c5d6f1"
down_revision: str | Sequence[str] | None = "c4d7a1e39b12"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("address", sa.Column("po_box", sa.String(length=64), nullable=True))
    op.add_column("address", sa.Column("cedex", sa.String(length=64), nullable=True))
    op.add_column("address", sa.Column("insee_code", sa.String(length=16), nullable=True))
    op.add_column(
        "address",
        sa.Column(
            "category",
            sa.Enum(
                "COMPLETE",
                "BUILDING_CITY",
                "PO_BOX_CITY",
                "CITY_ONLY",
                "STREET_ONLY",
                "INVALID",
                name="addresscategory",
                native_enum=False,
            ),
            nullable=True,
        ),
    )
    op.add_column("address", sa.Column("normalized_key", sa.String(length=512), nullable=True))
    op.add_column("address", sa.Column("geocoded_label", sa.String(length=512), nullable=True))
    op.add_column("address", sa.Column("geocoder", sa.String(length=32), nullable=True))
    op.add_column("address", sa.Column("geocoder_score", sa.Float(), nullable=True))
    op.add_column("address", sa.Column("geocoder_precision", sa.String(length=32), nullable=True))
    op.add_column("address", sa.Column("geocoded_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(op.f("ix_address_insee_code"), "address", ["insee_code"], unique=False)
    op.create_index(op.f("ix_address_normalized_key"), "address", ["normalized_key"], unique=False)

    op.add_column("venue", sa.Column("geocoder_precision", sa.String(length=32), nullable=True))


def downgrade() -> None:
    op.drop_column("venue", "geocoder_precision")
    op.drop_index(op.f("ix_address_normalized_key"), table_name="address")
    op.drop_index(op.f("ix_address_insee_code"), table_name="address")
    op.drop_column("address", "geocoded_at")
    op.drop_column("address", "geocoder_precision")
    op.drop_column("address", "geocoder_score")
    op.drop_column("address", "geocoder")
    op.drop_column("address", "geocoded_label")
    op.drop_column("address", "normalized_key")
    op.drop_column("address", "category")
    op.drop_column("address", "insee_code")
    op.drop_column("address", "cedex")
    op.drop_column("address", "po_box")
