# Spyke

Plateforme de collecte, d'analyse statistique et d'exploration des données volleyball FFVB & LNV.

## Architecture des bases de données

- **`data/archive/archive.db`** (`ArchiveService`) : archive brute des documents téléchargés (référentiels HTML, calendriers CSV, adressiers, PDF FDME, rapports LNV DataProject) indexés par clé et SHA-256.
- **`data/cache/reference_cache.db`** (`ReferenceCacheStore`) : cache auxiliaire persistant (géocodage BAN/Nominatim, métadonnées clubs, décisions de logos) indépendant de la base principale afin de survivre aux réinitialisations.
- **`data/spyke.db`** (SQLite WAL ou PostgreSQL via `SPYKE_DATABASE_URL`) : base canonique, tables analytiques, rôles joueurs, actualités et snapshots UI précalculés.

## Commandes principales

```bash
# 1. Télécharger et archiver les données FFVB/LNV
uv run spyke import -s 25/26 --all-entities

# 2. Actualiser la base (incrémental : ingestion, géo, logos, stats, rôles, actus, précalcul UI)
uv run spyke db refresh -s 25/26

# 3. Inspecter l'état des couches de la base ou optimiser le WAL SQLite
uv run spyke db layers
uv run spyke db optimize --vacuum

# 4. Lancer l'interface web interactive
uv run spyke serve --open
```

## Qualité & Tests

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run pyright
```
