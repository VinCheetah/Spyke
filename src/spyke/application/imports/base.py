from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Generic, TypeVar

from spyke.infrastructure.database.models.base import Base
from spyke.infrastructure.database.session import Session
from spyke.infrastructure.ffvb.client import FfvbClient
from spyke.infrastructure.ffvb.dto import Record


@dataclass(frozen=True)
class ImportSummary:
    """Counters returned by one idempotent referential import."""

    seen: int
    created: int
    updated: int


T_RecordType = TypeVar("T_RecordType", bound=Record)
T_ModelType = TypeVar("T_ModelType", bound=Base)


# La classe abstraite devient générique
class BaseImporter(ABC, Generic[T_RecordType, T_ModelType]):
    """Base class for all importers."""

    def __init__(self, session: Session, client: FfvbClient) -> None:
        self.session: Session = session
        self.client: FfvbClient = client
