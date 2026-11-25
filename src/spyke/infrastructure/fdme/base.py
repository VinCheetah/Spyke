from dataclasses import dataclass
from typing import Protocol

from spyke.infrastructure.ffvb.dto import FdmeRecord
from spyke.infrastructure.ffvb.parsers.base import BaseParser
from spyke.infrastructure.sources.http import HttpDocument



class FdmeParser(BaseParser[FdmeRecord]):
    """Parser for FDME documents."""

    def parse(self, document: HttpDocument) -> FdmeRecord:
        