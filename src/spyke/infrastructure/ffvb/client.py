from __future__ import annotations

import inspect
import json
from collections.abc import Callable
from functools import wraps
from types import TracebackType
from typing import Any, ParamSpec, Self, cast
from urllib.parse import urlencode

from spyke.config import settings
from spyke.domain.entities import Season
from spyke.domain.enums import ArchiveMode, Echelon, RawDataCategory
from spyke.infrastructure.ffvb.bulk_calendar import BulkCalendarDownloader, CalendarDownloadConfig
from spyke.infrastructure.ffvb.bulk_documents import BulkDocumentDownloader, DocumentBatchConfig
from spyke.infrastructure.ffvb.bulk_fdme import BulkFdmeDownloader, FdmeDownloadConfig
from spyke.infrastructure.ffvb.endpoints import FfvbEndpoints
from spyke.infrastructure.sources.concurrency import ConcurrencyMode
from spyke.infrastructure.sources.http import HttpDocument, SourceHttpClient
from spyke.infrastructure.storage.service import ArchiveService

P = ParamSpec("P")


def archive(category: RawDataCategory) -> Callable[[Callable[P, HttpDocument]], Callable[P, HttpDocument]]:
    def decorator(func: Callable[P, HttpDocument]) -> Callable[P, HttpDocument]:
        sig = inspect.signature(func)

        @wraps(func)
        def wrapper(*args: P.args, **kwargs: P.kwargs) -> HttpDocument:
            bound = sig.bind(*args, **kwargs)
            bound.apply_defaults()
            ffvb_client = cast("FfvbClient", bound.arguments["self"])
            params: dict[str, Any] = {
                key: value for key, value in bound.arguments.items() if key != "self"
            }
            service = ffvb_client.archive
            match ffvb_client.archive_mode:
                case ArchiveMode.USE:
                    document = service.load(params=params, category=category)
                    if document is not None:
                        return document
                    document = func(*args, **kwargs)
                    service.save(document=document, category=category, params=params)
                    return document
                case ArchiveMode.REFRESH:
                    document = func(*args, **kwargs)
                    service.save(document=document, category=category, params=params)
                    return document
                case ArchiveMode.OFFLINE:
                    document = service.load(params=params, category=category)
                    if document is not None:
                        return document
                    raise ValueError(f"Document not found in archive for category {category}.")
                case ArchiveMode.DISABLED:
                    return func(*args, **kwargs)

        return wrapper

    return decorator


class FfvbClient:
    """Acquisition facade for FFVolley referential documents and bulk downloaders."""

    def __init__(
        self,
        http: SourceHttpClient | None = None,
        endpoints: FfvbEndpoints | None = None,
        *,
        archive: ArchiveService | None = None,
        archive_mode: ArchiveMode = ArchiveMode.USE,
    ) -> None:
        self.http = http or SourceHttpClient(settings.ffvb_base_url, timeout=float(settings.ffvb_timeout))
        self.endpoints = endpoints or FfvbEndpoints()
        self._owns_archive = archive is None
        self.archive = archive or ArchiveService()
        self.archive_mode: ArchiveMode = archive_mode

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        """Close the HTTP client and owned archive resources."""
        self.http.close()
        if self._owns_archive:
            self.archive.close()

    @archive(category=RawDataCategory.ENTITIES)
    def fetch_entities(self) -> HttpDocument:
        return self.http.fetch(self.endpoints.entities)

    @archive(category=RawDataCategory.CLUBS)
    def fetch_club(self, id_club: str) -> HttpDocument:
        """Fetch a club's information."""
        params = self.endpoints.entities_directory_params.copy()
        params["id_club"] = id_club
        return self.http.post(self.endpoints.clubs, params=params)

    @archive(category=RawDataCategory.ENTITIES_CODE)
    def fetch_entities_directory(self) -> HttpDocument:
        """Fetch the FFVB directory page listing all entities."""
        return self.http.post(
            self.endpoints.entities_directory,
            params=self.endpoints.entities_directory_params.copy(),
        )

    @archive(category=RawDataCategory.ENTITY)
    def fetch_entity_directory(self, entity_code: str, entity_type: Echelon) -> HttpDocument:
        """Fetch a league or committee directory page.

        ``entity_code`` is the numeric code used by the FFVB directory form.
        """
        params = self.endpoints.entities_directory_params.copy()
        match entity_type:
            case Echelon.DEPARTEMENTAL:
                params["ws_new_comit"] = entity_code
            case Echelon.REGIONAL:
                params["ws_new_ligue"] = entity_code
            case _:
                raise ValueError(f"Unsupported entity type for directory fetch: {entity_type}")
        return self.http.post(self.endpoints.clubs, params=params)

    @archive(category=RawDataCategory.COMPETITIONS)
    def fetch_competitions(self, entity_code: str, season: Season) -> HttpDocument:
        params = {
            "saison": season.code,
            "codent": entity_code,
        }
        return self.http.fetch(self.endpoints.competitions, params=params)

    @archive(category=RawDataCategory.CALENDAR)
    def fetch_calendar_export(
        self,
        entity_code: str,
        season: Season,
        pool_code: str | None = None,
    ) -> HttpDocument:
        """Fetch the structured FFVB calendar export for one entity."""
        params = {
            "saison": season.code,
            "codent": entity_code,
            "calend": "COMPLET",
        }
        if pool_code:
            params["poule"] = pool_code
        return self.http.fetch(
            self.endpoints.calendar_export,
            params=params,
            timeout=settings.ffvb_export_timeout,
        )

    @archive(category=RawDataCategory.ADDRESSIER)
    def fetch_addressier(self, entity_code: str, season: Season, pool_codes: list[str]) -> HttpDocument:
        """Fetch the FFVB addressier for one entity and season."""
        params = {
            "wss_get_saison": season.code,
            "codent": entity_code,
            "typ_edition": "E",
            "adr_poule[]": pool_codes,
        }
        return self.http.post(self.endpoints.clubs_adressier, params=params)

    @archive(category=RawDataCategory.FDME)
    def fetch_fdme(self, entity_code: str, season: Season, match_code: str, competition: str) -> HttpDocument:
        """Fetch the FFVB FDME for one match."""
        params = {
            "saison": season.code,
            "codent": entity_code,
            "codmatch": match_code,
        }
        return self.http.fetch(self.endpoints.fdme, params=params)

    def match_sheet_url(self, entity_code: str, season: Season, match_code: str) -> str:
        """Build the canonical FFVB FDME URL for a discovered match."""
        query = urlencode({"saison": season.code, "codent": entity_code, "codmatch": match_code})
        return f"{self.http.base_url}{self.endpoints.fdme}?{query}"

    def create_calendar_downloader(
        self,
        *,
        engine_name: str | None = None,
        concurrency: int | None = None,
        heavy_concurrency: int | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        force: bool = False,
        current_season_ttl_seconds: float | None = None,
    ) -> BulkCalendarDownloader:
        """Create a configured ``BulkCalendarDownloader`` sharing this client's archive and mode."""
        config = CalendarDownloadConfig(
            base_url=self.http.base_url,
            endpoint=self.endpoints.calendar_export,
            archive_mode=self.archive_mode,
            engine_name=engine_name or settings.ffvb_http_engine,
            concurrency=concurrency if concurrency is not None else settings.ffvb_calendar_concurrency,
            heavy_concurrency=(
                heavy_concurrency if heavy_concurrency is not None else settings.ffvb_calendar_heavy_concurrency
            ),
            timeout=timeout if timeout is not None else settings.ffvb_export_timeout,
            max_retries=max_retries if max_retries is not None else settings.ffvb_retries,
            force=force,
            current_season_ttl_seconds=(
                current_season_ttl_seconds
                if current_season_ttl_seconds is not None
                else float(settings.ffvb_calendar_ttl_seconds)
            ),
        )
        return BulkCalendarDownloader(config=config, archive=self.archive)

    def create_fdme_downloader(
        self,
        *,
        engine_name: str | None = None,
        concurrency_mode: ConcurrencyMode | str | None = None,
        max_concurrency: int | None = None,
        min_concurrency: int | None = None,
        timeout: float | None = None,
        retries: int | None = None,
        force: bool = False,
    ) -> BulkFdmeDownloader:
        """Create a configured ``BulkFdmeDownloader`` sharing this client's archive and mode."""
        config = FdmeDownloadConfig(
            base_url=self.http.base_url,
            endpoint=self.endpoints.fdme,
            archive_mode=self.archive_mode,
            engine_name=engine_name or settings.ffvb_http_engine,
            concurrency_mode=concurrency_mode or settings.ffvb_concurrency_mode,
            max_concurrency=max_concurrency if max_concurrency is not None else settings.ffvb_fdme_concurrency,
            min_concurrency=min_concurrency if min_concurrency is not None else settings.ffvb_fdme_min_concurrency,
            timeout=timeout if timeout is not None else float(settings.ffvb_timeout),
            retries=retries if retries is not None else settings.ffvb_retries,
            force=force,
        )
        return BulkFdmeDownloader(config=config, archive=self.archive)

    def create_document_downloader(
        self,
        *,
        engine_name: str | None = None,
        concurrency_mode: ConcurrencyMode | str | None = None,
        max_concurrency: int | None = None,
        min_concurrency: int | None = None,
        timeout: float | None = None,
        retries: int | None = None,
        force: bool = False,
    ) -> BulkDocumentDownloader:
        """Create a configured ``BulkDocumentDownloader`` for referential GET/POST batches."""
        config = DocumentBatchConfig(
            base_url=self.http.base_url,
            archive_mode=self.archive_mode,
            engine_name=engine_name or settings.ffvb_http_engine,
            concurrency_mode=concurrency_mode or settings.ffvb_concurrency_mode,
            max_concurrency=(
                max_concurrency if max_concurrency is not None else settings.ffvb_referential_concurrency
            ),
            min_concurrency=(
                min_concurrency if min_concurrency is not None else settings.ffvb_referential_min_concurrency
            ),
            timeout=timeout if timeout is not None else float(settings.ffvb_timeout),
            retries=retries if retries is not None else settings.ffvb_retries,
            force=force,
        )
        return BulkDocumentDownloader(config=config, archive=self.archive)


def decode_json(document: HttpDocument) -> Any:
    """Decode a JSON source response with a source-specific error message."""
    try:
        return json.loads(document.body)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"Invalid JSON response from {document.url}") from error
