"""Parsers for FFVolley response payloads."""

from spyke.infrastructure.ffvb.parsers.fdme import FdmeParser
from spyke.infrastructure.ffvb.parsers.json_referentials import JsonReferentialParser

__all__ = ["FdmeParser", "JsonReferentialParser"]
