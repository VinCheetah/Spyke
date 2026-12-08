"""Infrastructure adapters for club logo scraping, extraction, validation, and local caching."""

from spyke.infrastructure.logos.image_utils import (
    ImageMetadata,
    async_download_image,
    club_logos_dir,
    delete_club_logo_file,
    download_image_sync,
    inspect_image_bytes,
    logos_archive_dir,
    save_club_logo_file,
)
from spyke.infrastructure.logos.volleybox import VolleyboxClient, VolleyboxClubDetail, VolleyboxClubEntry
from spyke.infrastructure.logos.website_extractor import (
    WebsiteLogoCandidate,
    extract_website_logo_candidates,
    fetch_website_logos,
    normalize_club_website,
    normalize_website_domain,
)

__all__ = [
    "ImageMetadata",
    "VolleyboxClient",
    "VolleyboxClubDetail",
    "VolleyboxClubEntry",
    "WebsiteLogoCandidate",
    "async_download_image",
    "club_logos_dir",
    "delete_club_logo_file",
    "download_image_sync",
    "extract_website_logo_candidates",
    "fetch_website_logos",
    "inspect_image_bytes",
    "logos_archive_dir",
    "normalize_club_website",
    "normalize_website_domain",
    "save_club_logo_file",
]
