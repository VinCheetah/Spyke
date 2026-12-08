""" """

from functools import lru_cache
from pathlib import Path
from typing import Any, ClassVar, Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """ """

    model_config: ClassVar[SettingsConfigDict] = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "env_prefix": "SPYKE_",
        "case_sensitive": False,
        "extra": "ignore",
    }

    # Environnement
    env: Literal["development", "production", "test"] = "development"
    debug: bool = False

    # Chemins - Calculés dynamiquement dans __init__ pour garantir le bon chemin
    base_dir: Path = Path(__file__).parent.parent.parent.parent
    data_dir: Path = Path("")
    archive_dir: Path = Path("")
    cache_dir: Path = Path("")
    logs_dir: Path = Path("")

    # Base de données principale (données canoniques volley)
    # PostgreSQL: postgresql://user:password@localhost:5432/spyke
    # SQLite: sqlite:///absolute/path/to/data/spyke.db
    database_url: str = ""

    # Base de données de l'archive (indépendante de la base principale)
    # Par défaut: sqlite:///absolute/path/to/data/archive/archive.db
    archive_database_url: str = ""

    # Base de données annexe de cache persistant (géocodage, clubs, logos)
    # Indépendante de spyke.db afin de survivre à un reset complet
    # Par défaut: sqlite:///absolute/path/to/data/cache/reference_cache.db
    cache_database_url: str = ""

    # PostgreSQL spécifique (optionnel, pour construction dynamique de l'URL)
    postgres_host: str | None = None
    postgres_port: int = 5432
    postgres_user: str | None = None
    postgres_password: str | None = None
    postgres_db: str = "spyke"

    # FFVB Scraping
    ffvb_base_url: str = "https://www.ffvbbeach.org/ffvbapp/"
    ffvb_request_delay: float = 0.05  # Délai entre requêtes (secondes)
    ffvb_timeout: int = 30
    ffvb_export_timeout: float = 90.0  # Timeout long pour les gros exports CSV (MySQL FFVB)
    ffvb_http_engine: Literal["pycurl", "httpx"] = "pycurl"
    ffvb_concurrency_mode: Literal["aimd", "gradient", "static"] = "aimd"
    ffvb_fdme_concurrency: int = 16
    ffvb_fdme_min_concurrency: int = 4
    ffvb_calendar_concurrency: int = 6
    ffvb_calendar_heavy_concurrency: int = 2
    ffvb_calendar_ttl_seconds: int = 3600  # Durée de vie du cache calendrier saison actuelle (1 heure)
    ffvb_referential_concurrency: int = 12
    ffvb_referential_min_concurrency: int = 4
    ffvb_addressier_concurrency: int = 6
    ffvb_retries: int = 3

    # Serveur Web & Authentification
    web_host: str = "127.0.0.1"
    web_port: int = 8000
    secret_key: str = "dev-secret-key-change-in-production"
    session_cookie_name: str = "spyke_session"
    session_ttl_days: int = 30
    session_cookie_secure: bool = False

    # OAuth2 / OpenID Connect (Connexion directe Google / Gmail, Microsoft, ...)
    google_client_id: str | None = None
    google_client_secret: str | None = None
    microsoft_client_id: str | None = None
    microsoft_client_secret: str | None = None
    oauth_redirect_base_url: str | None = None

    # Logging
    log_level: str = "INFO"
    log_file: str = "logs/spyke.log"

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)

        # Calculer les chemins absolus
        self.base_dir = Path(__file__).parent.parent.parent.parent.resolve()
        self.data_dir = self.base_dir / "data"
        self.archive_dir = self.data_dir / "archive"
        self.cache_dir = self.data_dir / "cache"
        self.logs_dir = self.base_dir / "logs"

        # Créer les dossiers nécessaires
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.archive_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)

        # Construire l'URL de base de données (si non fournie explicitement)
        if not self.database_url:
            if self.postgres_host and self.postgres_user:
                # PostgreSQL
                self.database_url = self._build_postgres_url()
            else:
                # SQLite avec chemin absolu
                db_path = self.data_dir / "spyke.db"
                self.database_url = f"sqlite:///{db_path}"

        if not self.archive_database_url:
            archive_db_path = self.archive_dir / "archive.db"
            self.archive_database_url = f"sqlite:///{archive_db_path}"

        if not self.cache_database_url:
            cache_db_path = self.cache_dir / "reference_cache.db"
            self.cache_database_url = f"sqlite:///{cache_db_path}"

    def _build_postgres_url(self) -> str:
        """Construit l'URL PostgreSQL depuis les variables individuelles."""
        password_part = f":{self.postgres_password}" if self.postgres_password else ""
        return f"postgresql://{self.postgres_user}{password_part}@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"

    @property
    def is_development(self) -> bool:
        return self.env == "development"

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def is_test(self) -> bool:
        return self.env == "test"

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgresql")


@lru_cache
def get_settings() -> Settings:
    """Retourne l'instance singleton des settings."""
    return Settings()


# Instance globale
settings = get_settings()
