import re
from abc import ABC
from typing import Any, Generic, TypeVar

from bs4 import BeautifulSoup, Tag

from spyke.infrastructure.ffvb.dto import Record
from spyke.infrastructure.sources.http import HttpDocument

T_RecordType = TypeVar("T_RecordType", bound=Record)


class BaseParser(Generic[T_RecordType], ABC):
    def clean(self, record: T_RecordType) -> T_RecordType:
        """Clean a record by normalizing its string attributes."""
        raise NotImplementedError("Subclasses must implement the clean method.")

    def parse(self, document: Any) -> list[T_RecordType]:
        """Parse a document and return a list of records.

        Args:
            document (HttpDocument): The document to parse.
        """
        raise NotImplementedError("Subclasses must implement the parse method.")

    def parse_record(self, document: Any) -> T_RecordType:
        """Parse a document and return a single record.

        Args:
            document (HttpDocument): The document to parse.
        """
        raise NotImplementedError("Subclasses must implement the parse_record method.")

    def enrich(self, records: list[T_RecordType], document: Any) -> None:
        """Enrich a record with additional details from a document.

        Args:
            record (Record): The record to enrich.
            document (HttpDocument): The document containing additional details.

        Returns:
            list[Record]: The enriched records.
        """
        raise NotImplementedError("Subclasses must implement the enrich method.")

    @staticmethod
    def _clean_str(val: str | None) -> str | None:
        """Clean a string by stripping whitespace and returning None if empty.

        Args:
            val (str | None): The string to clean.

        Returns:
            str | None: The cleaned string, or None if it's empty.
        """
        if val is None:
            return None
        cleaned = val.strip()
        return cleaned if cleaned else None

    def _clean_int(self, val: str | None) -> int | None:
        """Clean a string and convert it to an integer, returning None if empty or invalid.

        Args:
            val (str | None): The string to clean and convert.

        Returns:
            int | None: The cleaned integer, or None if the string is empty or invalid.
        """
        cleaned_str = self._clean_str(val)
        if cleaned_str and cleaned_str.isdigit():
            return int(cleaned_str)
        return None

    @staticmethod
    def clean_text(element: Tag | None) -> str | None:
        """Return normalized text, or None when empty."""
        if element is None:
            return None

        text = re.sub(r"\s+", " ", element.get_text(" ", strip=True))
        return text or None


class HttpDocumentParser(BaseParser[T_RecordType]):
    T_RecordType = TypeVar("T_RecordType", bound=Record)

    def parse(self, document: HttpDocument) -> list[T_RecordType]:
        """Parse a document and return a list of records.

        Args:
            document (HttpDocument): The document to parse.
        """
        raise NotImplementedError("Subclasses must implement the parse method.")

    def enrich(self, records: list[T_RecordType], document: HttpDocument) -> None:
        """Enrich a record with additional details from a document.

        Args:
            record (Record): The record to enrich.
            document (HttpDocument): The document containing additional details.

        Returns:
            list[Record]: The enriched records.
        """
        raise NotImplementedError("Subclasses must implement the enrich method.")

    def enrich_record(self, record: T_RecordType, document: HttpDocument) -> None:
        """Enrich a record with additional details from a document.

        Args:
            record (Record): The record to enrich.
            document (HttpDocument): The document containing additional details.
        Returns:
            Record: The enriched record.
        """
        raise NotImplementedError("Subclasses must implement the enrich_record method.")

    @staticmethod
    def get_soup(document: HttpDocument) -> Any:
        """Convert an HTTP document to a BeautifulSoup object with accurate French FFVB encoding.

        FFVB pages are predominantly Windows-1252 / ISO-8859-1 and frequently omit
        ``<meta charset>``.  Passing raw bytes directly to ``BeautifulSoup`` can
        cause ``charset-normalizer`` to guess Central European ``cp1250`` (turning
        ``è`` into ``č``).  We therefore honor explicit UTF-8 metadata/BOM or valid
        UTF-8 first, and otherwise decode explicitly as ``cp1252``.
        """
        raw = document.body
        ctype = (document.content_type or "").lower()
        head = raw[:1500].decode("ascii", errors="ignore").lower()
        if "utf-8" in ctype or "utf8" in ctype or "utf-8" in head or "utf8" in head or raw.startswith(b"\xef\xbb\xbf"):
            text = raw.decode("utf-8-sig", errors="replace")
        else:
            try:
                # Only treat as UTF-8 if it is strictly valid AND contains non-ASCII UTF-8 sequences
                # when no cp1252 meta charset is declared.
                if "windows-1252" not in head and "iso-8859-1" not in head:
                    decoded_utf8 = raw.decode("utf-8")
                    text = decoded_utf8
                else:
                    text = raw.decode("cp1252", errors="replace")
            except UnicodeDecodeError:
                text = raw.decode("cp1252", errors="replace")
        return BeautifulSoup(text, "lxml")

    def find_heading(self, soup: BeautifulSoup | Tag, title: str) -> Tag:
        """Find a unique section heading cell by its visible text."""
        matches = [td for td in soup.find_all("td") if self.clean_text(td) == title]
        if len(matches) != 1:
            raise ValueError(f"Expected one heading {title!r}, found {len(matches)}")
        return matches[0]

    @staticmethod
    def _email(node: Tag) -> str | None:
        link = node.find("a", href=re.compile(r"^mailto:", re.I))
        if link is None:
            return None
        href = link.get("href")
        return href[7:].strip() if isinstance(href, str) else None

    @staticmethod
    def _website(node: Tag) -> str | None:
        # Le lien peut etre https ou http ou // s'adapter à tout les cas est important
        link = node.find("a", href=re.compile(r"^(https?://|//)", re.I))
        if link is None:
            return None
        href = link.get("href")
        return href.strip() if isinstance(href, str) else None

    def get_grandparent(self, tag: Tag | None) -> Tag | None:
        """Get the grandparent of a BeautifulSoup tag."""
        if tag is None:
            return None
        if (parent := tag.parent) is None:
            return None
        if (grandparent := parent.parent) is None:
            return None
        return grandparent


class CsvParser(HttpDocumentParser[T_RecordType]):
    def _safe_get(self, row: list[str], index: int, default: str | None = None) -> str | None:
        """Safely get a value from a CSV row by index."""
        if index < 0 or index >= len(row):
            return default
        return self._clean_str(row[index]) or default

    def _safe_get_int(self, row: list[str], index: int, default: int | None = None) -> int | None:
        """Safely get an integer value from a CSV row by index."""
        if index < 0 or index >= len(row):
            return default
        return self._clean_int(row[index]) or default
