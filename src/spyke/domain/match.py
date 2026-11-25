"""Compatibility imports for match persistence models.

The canonical SQLAlchemy mappings live in the infrastructure layer.  Keeping
these imports here avoids a second, conflicting set of table declarations.
"""

from spyke.infrastructure.database.models.models import MatchModel, MatchSetModel, TeamModel, TeamSeasonModel

__all__ = ["MatchModel", "MatchSetModel", "TeamModel", "TeamSeasonModel"]
