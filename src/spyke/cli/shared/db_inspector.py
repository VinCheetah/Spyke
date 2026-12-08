"""Generic SQLAlchemy database schema, browsing, and read-only query helpers for the CLI."""

from __future__ import annotations

import difflib
import json
import re
import time
from dataclasses import dataclass
from datetime import date, datetime
from datetime import time as dt_time
from enum import Enum
from typing import Any

from rich.markup import escape
from sqlalchemy import (
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    Integer,
    MetaData,
    Numeric,
    String,
    Table,
    Text,
    Time,
    cast,
    func,
    inspect,
    or_,
    select,
    text,
)
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.sql.elements import ColumnElement

# Ordered table catalog: table_name -> (category, description)
TABLE_CATALOG: dict[str, tuple[str, str]] = {
    "season": ("Référentiels", "Saisons sportives (du 1er septembre au 31 août)"),
    "entity": ("Référentiels", "Instances FFVB (commissions nationales, ligues, comités)"),
    "address": ("Référentiels", "Adresses postales et coordonnées géographiques"),
    "club": ("Référentiels", "Clubs affiliés à la FFVB"),
    "venue": ("Référentiels", "Gymnases et salles de match"),
    "person": ("Référentiels", "Joueurs, entraîneurs et arbitres (licenciés ou non)"),
    "competition": ("Compétitions", "Compétitions par saison et organisateur"),
    "pool": ("Compétitions", "Poules / divisions d'une compétition"),
    "team": ("Compétitions", "Identités canoniques d'équipes de clubs"),
    "team_season": ("Compétitions", "Engagements d'équipes dans une poule/saison"),
    "match": ("Matchs & FDME", "Rencontres (calendrier FFVB + feuilles de match FDME)"),
    "match_set": ("Matchs & FDME", "Sets joués par match (scores, durées, 1er service)"),
    "match_set_team": ("Matchs & FDME", "Formations de départ I..VI et services par set"),
    "match_set_substitution": ("Matchs & FDME", "Remplacements enregistrés durant un set"),
    "match_set_timeout": ("Matchs & FDME", "Temps-morts demandés durant un set"),
    "match_player": ("Matchs & FDME", "Joueurs inscrits sur la feuille de match"),
    "match_coach": ("Matchs & FDME", "Officiels / entraîneurs d'équipe (EA, EB, ...)"),
    "match_referee": ("Matchs & FDME", "Corps arbitral et officiels de table"),
    "match_sanction": ("Matchs & FDME", "Sanctions disciplinaires enregistrées en match"),
    "match_statistics": ("Statistiques", "Analyse globale et indicateurs de dynamique par match"),
    "team_match_statistics": ("Statistiques", "Statistiques détaillées d'une équipe sur un match"),
    "player_match_statistics": ("Statistiques", "Statistiques individuelles d'un joueur par match"),
    "player_season_statistics": ("Statistiques", "Statistiques agrégées d'un joueur par saison"),
    "player_career_statistics": ("Statistiques", "Statistiques agrégées carrière d'un joueur"),
    "team_season_statistics": ("Statistiques", "Classement et bilan d'une équipe par poule/saison"),
    "team_statistics": ("Statistiques", "Bilan multi-saisons d'une équipe canonique"),
    "coach_season_statistics": ("Statistiques", "Statistiques d'un coach par équipe et saison"),
    "coach_career_statistics": ("Statistiques", "Statistiques carrière d'un coach / officiel"),
    "referee_season_statistics": ("Statistiques", "Statistiques d'un arbitre par saison"),
    "referee_career_statistics": ("Statistiques", "Statistiques carrière d'un arbitre"),
    "club_season_statistics": ("Statistiques", "Bilan agrégé d'un club sur une saison"),
    "club_statistics": ("Statistiques", "Bilan agrégé multi-saisons d'un club"),
    "pool_statistics": ("Statistiques", "Indicateurs et physionomie d'une poule"),
    "competition_statistics": ("Statistiques", "Indicateurs agrégés d'une compétition"),
    "entity_season_statistics": ("Statistiques", "Statistiques d'une entité FFVB sur une saison"),
    "entity_statistics": ("Statistiques", "Statistiques globales multi-saisons d'une entité FFVB"),
    "import_run": ("Audit & Suivi", "Historique des exécutions d'import / ingestion"),
    "import_step": ("Audit & Suivi", "Étapes détaillées par exécution d'ingestion"),
    "import_error": ("Audit & Suivi", "Erreurs et avertissements capturés à l'ingestion"),
    "external_identifier": ("Audit & Suivi", "Table de correspondance identifiants externes/internes"),
    "entity_resolution": ("Audit & Suivi", "Décisions et scores de rapprochement d'entités"),
    "alembic_version": ("Audit & Suivi", "Version courante des migrations Alembic"),
}

_CATEGORY_ORDER: dict[str, int] = {
    "Référentiels": 0,
    "Compétitions": 1,
    "Matchs & FDME": 2,
    "Statistiques": 3,
    "Audit & Suivi": 4,
    "Autre": 5,
}

_READONLY_LEADING_KEYWORDS = frozenset({"SELECT", "WITH", "EXPLAIN", "PRAGMA"})
_FORBIDDEN_WRITE_KEYWORDS = frozenset(
    {
        "INSERT",
        "UPDATE",
        "DELETE",
        "DROP",
        "ALTER",
        "CREATE",
        "REPLACE",
        "TRUNCATE",
        "ATTACH",
        "DETACH",
        "VACUUM",
        "REINDEX",
        "GRANT",
        "REVOKE",
    }
)

_WHERE_PATTERN = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*(!=|>=|<=|=|>|<|~)\s*(.+?)\s*$")


@dataclass(frozen=True, slots=True)
class TableOverview:
    name: str
    category: str
    description: str
    row_count: int
    column_count: int


@dataclass(frozen=True, slots=True)
class ColumnSchemaInfo:
    name: str
    type_name: str
    nullable: bool
    default: str | None
    primary_key: bool
    foreign_keys: list[str]


@dataclass(frozen=True, slots=True)
class IndexSchemaInfo:
    name: str
    columns: list[str]
    unique: bool


@dataclass(frozen=True, slots=True)
class TableSchemaInfo:
    name: str
    category: str
    description: str
    row_count: int
    columns: list[ColumnSchemaInfo]
    indexes: list[IndexSchemaInfo]
    referenced_by: list[str]


@dataclass(frozen=True, slots=True)
class BrowseResult:
    table_name: str
    columns: list[str]
    rows: list[dict[str, Any]]
    total_count: int
    offset: int


@dataclass(frozen=True, slots=True)
class QueryResult:
    columns: list[str]
    rows: list[dict[str, Any]]
    duration_ms: float
    truncated: bool


def serialize_value(value: Any) -> Any:
    """Convert database cell values into JSON-serializable primitives."""
    if value is None:
        return None
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dt_time):
        return value.strftime("%H:%M:%S")
    if isinstance(value, (bytes, bytearray)):
        return f"<{len(value)} bytes>"
    return value


def format_cell(value: Any, *, wide: bool = False, max_len: int = 48) -> str:
    """Format a database cell cleanly for Rich tables with markup escaping."""
    if value is None:
        return "[dim]—[/dim]"
    if isinstance(value, bool):
        return "[green]✓[/green]" if value else "[dim]✗[/dim]"
    if isinstance(value, Enum):
        return escape(str(value.value))
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dt_time):
        return value.strftime("%H:%M")
    if isinstance(value, (dict, list)):
        text_val = json.dumps(value, ensure_ascii=False)
    elif isinstance(value, (bytes, bytearray)):
        return f"[dim]<{len(value)} o>[/dim]"
    else:
        text_val = str(value)

    text_val = text_val.replace("\r\n", " ").replace("\n", " ")
    if not wide and len(text_val) > max_len:
        text_val = text_val[: max_len - 1] + "…"
    return escape(text_val)


def _ordered_table_names(existing_tables: set[str]) -> list[str]:
    catalog_order = {name: idx for idx, name in enumerate(TABLE_CATALOG)}
    return sorted(
        existing_tables,
        key=lambda t: (
            _CATEGORY_ORDER.get(TABLE_CATALOG.get(t, ("Autre", ""))[0], 99),
            catalog_order.get(t, 999),
            t,
        ),
    )


def resolve_table_name(engine: Engine, table_name: str) -> str:
    """Resolve a table name case-insensitively or raise ValueError with suggestions."""
    insp = inspect(engine)
    existing = set(insp.get_table_names())
    if table_name in existing:
        return table_name

    lowered = {t.lower(): t for t in existing}
    if table_name.lower() in lowered:
        return lowered[table_name.lower()]

    suggestions = difflib.get_close_matches(table_name.lower(), list(lowered.keys()), n=3, cutoff=0.5)
    hint = f" Suggestions : {', '.join(lowered[s] for s in suggestions)}." if suggestions else ""
    raise ValueError(f"Table inconnue : {table_name!r}.{hint}")


def get_tables_overview(engine: Engine, *, non_empty: bool = False) -> list[TableOverview]:
    """Return row counts, column counts, and descriptions for all existing tables."""
    insp = inspect(engine)
    existing = set(insp.get_table_names())
    ordered = _ordered_table_names(existing)

    metadata = MetaData()
    metadata.reflect(bind=engine, only=ordered)

    results: list[TableOverview] = []
    with engine.connect() as conn:
        for name in ordered:
            table = metadata.tables[name]
            count = int(conn.execute(select(func.count()).select_from(table)).scalar() or 0)
            if non_empty and count == 0:
                continue
            category, description = TABLE_CATALOG.get(name, ("Autre", "Table SQL"))
            results.append(
                TableOverview(
                    name=name,
                    category=category,
                    description=description,
                    row_count=count,
                    column_count=len(table.columns),
                )
            )
    return results


def get_table_schema(engine: Engine, table_name: str | None = None) -> list[TableSchemaInfo]:
    """Inspect column, index, and foreign key metadata for one or all tables."""
    insp = inspect(engine)
    existing = set(insp.get_table_names())

    if table_name is not None:
        resolved = resolve_table_name(engine, table_name)
        targets = [resolved]
    else:
        targets = _ordered_table_names(existing)

    # Build reverse FK map across all existing tables
    referenced_by: dict[str, list[str]] = {t: [] for t in existing}
    for src in sorted(existing):
        for fk in insp.get_foreign_keys(src):
            ref_table = fk.get("referred_table")
            if ref_table and ref_table in referenced_by:
                cols = ", ".join(fk.get("constrained_columns") or [])
                referenced_by[ref_table].append(f"{src}.{cols}")

    metadata = MetaData()
    metadata.reflect(bind=engine, only=targets)

    schemas: list[TableSchemaInfo] = []
    with engine.connect() as conn:
        for name in targets:
            pk_info = insp.get_pk_constraint(name)
            pk_cols = set(pk_info.get("constrained_columns") or [])

            fk_map: dict[str, list[str]] = {}
            for fk in insp.get_foreign_keys(name):
                ref_table = fk.get("referred_table") or "?"
                ref_cols = fk.get("referred_columns") or []
                for idx, local_col in enumerate(fk.get("constrained_columns") or []):
                    target_col = ref_cols[idx] if idx < len(ref_cols) else "?"
                    fk_map.setdefault(local_col, []).append(f"{ref_table}.{target_col}")

            cols_info: list[ColumnSchemaInfo] = []
            for col in insp.get_columns(name):
                col_name = str(col["name"])
                default_val = col.get("default")
                cols_info.append(
                    ColumnSchemaInfo(
                        name=col_name,
                        type_name=str(col["type"]),
                        nullable=bool(col.get("nullable", True)),
                        default=str(default_val) if default_val is not None else None,
                        primary_key=col_name in pk_cols,
                        foreign_keys=fk_map.get(col_name, []),
                    )
                )

            indexes: list[IndexSchemaInfo] = []
            seen_idx_cols: set[tuple[str, ...]] = set()
            for idx in insp.get_indexes(name):
                idx_cols = [str(c) for c in (idx.get("column_names") or [])]
                seen_idx_cols.add(tuple(idx_cols))
                indexes.append(
                    IndexSchemaInfo(
                        name=str(idx.get("name") or ""),
                        columns=idx_cols,
                        unique=bool(idx.get("unique", False)),
                    )
                )
            for uq in insp.get_unique_constraints(name):
                uq_cols = [str(c) for c in (uq.get("column_names") or [])]
                if tuple(uq_cols) not in seen_idx_cols:
                    indexes.append(
                        IndexSchemaInfo(
                            name=str(uq.get("name") or "UNIQUE"),
                            columns=uq_cols,
                            unique=True,
                        )
                    )

            row_count = int(conn.execute(select(func.count()).select_from(metadata.tables[name])).scalar() or 0)
            category, description = TABLE_CATALOG.get(name, ("Autre", "Table SQL"))
            schemas.append(
                TableSchemaInfo(
                    name=name,
                    category=category,
                    description=description,
                    row_count=row_count,
                    columns=cols_info,
                    indexes=indexes,
                    referenced_by=sorted(referenced_by.get(name, [])),
                )
            )
    return schemas


def _coerce_filter_value(col: Column[Any], raw_val: str) -> Any:
    stripped = raw_val.strip()
    if len(stripped) >= 2 and (
        (stripped.startswith("'") and stripped.endswith("'"))
        or (stripped.startswith('"') and stripped.endswith('"'))
    ):
        stripped = stripped[1:-1]

    if stripped.lower() in {"null", "none"}:
        return None
    if isinstance(col.type, Boolean):
        low = stripped.lower()
        if low in {"1", "true", "oui", "yes", "vrai"}:
            return True
        if low in {"0", "false", "non", "no", "faux"}:
            return False
        raise ValueError(f"Valeur booléenne invalide pour {col.name!r} : {raw_val!r}")
    if isinstance(col.type, Integer):
        return int(stripped)
    if isinstance(col.type, (Float, Numeric)):
        return float(stripped)
    if isinstance(col.type, DateTime):
        return datetime.fromisoformat(stripped)
    if isinstance(col.type, Date):
        return date.fromisoformat(stripped)
    if isinstance(col.type, Time):
        return dt_time.fromisoformat(stripped)
    return stripped


def parse_where_clauses(table: Table, clauses: list[str]) -> list[ColumnElement[bool]]:
    """Parse safe ``col<op>value`` filter clauses against reflected table columns."""
    predicates: list[ColumnElement[bool]] = []
    for clause in clauses:
        match = _WHERE_PATTERN.match(clause)
        if not match:
            raise ValueError(
                f"Filtre invalide {clause!r}. Format attendu : colonne=valeur "
                "(opérateurs supportés : =, !=, >, >=, <, <=, ~)."
            )
        col_name, op, raw_val = match.groups()
        if col_name not in table.c:
            available = ", ".join(table.c.keys())
            raise ValueError(f"Colonne inconnue {col_name!r} dans {table.name!r}. Colonnes : {available}")

        col = table.c[col_name]
        if op == "~":
            predicates.append(cast(col, Text).ilike(f"%{raw_val.strip()}%"))
            continue

        val = _coerce_filter_value(col, raw_val)
        if val is None:
            if op == "=":
                predicates.append(col.is_(None))
            elif op == "!=":
                predicates.append(col.is_not(None))
            else:
                raise ValueError(f"Opérateur {op!r} incompatible avec NULL pour {col_name!r}.")
            continue

        if op == "=":
            predicates.append(col == val)
        elif op == "!=":
            predicates.append(col != val)
        elif op == ">":
            predicates.append(col > val)
        elif op == ">=":
            predicates.append(col >= val)
        elif op == "<":
            predicates.append(col < val)
        elif op == "<=":
            predicates.append(col <= val)
    return predicates


def browse_table(
    engine: Engine,
    table_name: str,
    *,
    columns: list[str] | None = None,
    where: list[str] | None = None,
    search: str | None = None,
    order_by: str | None = None,
    desc: bool = False,
    limit: int | None = 25,
    offset: int = 0,
    row_id: str | None = None,
) -> BrowseResult:
    """Query rows from any table with column projection, filters, search, and pagination."""
    resolved = resolve_table_name(engine, table_name)
    metadata = MetaData()
    table = Table(resolved, metadata, autoload_with=engine)

    all_col_names = list(table.c.keys())
    selected_col_names: list[str]
    if columns:
        selected_col_names = []
        for item in columns:
            for part in item.split(","):
                c = part.strip()
                if not c:
                    continue
                if c not in table.c:
                    raise ValueError(f"Colonne inconnue {c!r} dans {resolved!r}. Colonnes : {', '.join(all_col_names)}")
                if c not in selected_col_names:
                    selected_col_names.append(c)
        if not selected_col_names:
            selected_col_names = all_col_names
    else:
        selected_col_names = all_col_names

    predicates: list[ColumnElement[bool]] = []
    if row_id is not None:
        pk_cols = list(table.primary_key.columns)
        if not pk_cols:
            raise ValueError(f"La table {resolved!r} n'a pas de clé primaire.")
        pk_col = pk_cols[0]
        predicates.append(pk_col == _coerce_filter_value(pk_col, row_id))

    if where:
        predicates.extend(parse_where_clauses(table, where))

    if search:
        text_cols = [col for col in table.c if isinstance(col.type, (String, Text))]
        if text_cols:
            pattern = f"%{search.strip()}%"
            predicates.append(or_(*(col.ilike(pattern) for col in text_cols)))

    selected_cols = [table.c[name] for name in selected_col_names]
    stmt = select(*selected_cols)
    count_stmt = select(func.count()).select_from(table)
    if predicates:
        stmt = stmt.where(*predicates)
        count_stmt = count_stmt.where(*predicates)

    if order_by:
        if order_by not in table.c:
            raise ValueError(f"Colonne de tri inconnue {order_by!r} dans {resolved!r}.")
        sort_col = table.c[order_by]
    else:
        pk_cols = list(table.primary_key.columns)
        sort_col = pk_cols[0] if pk_cols else table.c[all_col_names[0]]

    stmt = stmt.order_by(sort_col.desc() if desc else sort_col.asc())
    if offset > 0:
        stmt = stmt.offset(offset)
    if limit is not None:
        stmt = stmt.limit(limit)

    with engine.connect() as conn:
        total_count = int(conn.execute(count_stmt).scalar() or 0)
        mappings = conn.execute(stmt).mappings().all()
        rows = [{k: row[k] for k in selected_col_names} for row in mappings]

    return BrowseResult(
        table_name=resolved,
        columns=selected_col_names,
        rows=rows,
        total_count=total_count,
        offset=offset,
    )


def _strip_sql_comments_and_strings(sql: str) -> tuple[str, str]:
    """Return (leading_stripped_sql, sql_without_literals_or_comments)."""
    cleaned = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    cleaned = re.sub(r"--[^\n]*", " ", cleaned)
    leading = cleaned.strip()
    no_strings = re.sub(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"", " '' ", leading)
    return leading, no_strings


def validate_readonly_sql(sql: str) -> str:
    """Validate that a SQL statement is single-statement and strictly read-only."""
    raw = sql.strip()
    if not raw:
        raise ValueError("La requête SQL est vide.")

    leading, no_strings = _strip_sql_comments_and_strings(raw)
    if not leading:
        raise ValueError("La requête SQL est vide.")

    # Allow a single trailing semicolon, reject multi-statement payloads
    no_trailing = no_strings.rstrip().rstrip(";").strip()
    if ";" in no_trailing:
        raise ValueError("Une seule instruction SQL est autorisée par requête.")

    first_token_match = re.match(r"^\s*([A-Za-z]+)", leading)
    first_kw = first_token_match.group(1).upper() if first_token_match else ""
    if first_kw not in _READONLY_LEADING_KEYWORDS:
        allowed = ", ".join(sorted(_READONLY_LEADING_KEYWORDS))
        raise ValueError(f"Seules les requêtes en lecture seule ({allowed}) sont autorisées (reçu : {first_kw!r}).")

    tokens = {tok.upper() for tok in re.findall(r"\b[A-Za-z_]+\b", no_trailing)}
    forbidden = tokens & _FORBIDDEN_WRITE_KEYWORDS
    if forbidden:
        raise ValueError(f"Mot-clé non autorisé en lecture seule : {', '.join(sorted(forbidden))}.")

    return raw.rstrip().rstrip(";")


def execute_readonly_query(engine: Engine, sql: str, *, limit: int | None = 100) -> QueryResult:
    """Execute a validated read-only SQL query and return bounded rows and timing."""
    stmt_sql = validate_readonly_sql(sql)
    backend = make_url(str(engine.url)).get_backend_name()

    t0 = time.perf_counter()
    with engine.connect() as conn:
        if backend == "sqlite":
            conn.execute(text("PRAGMA query_only = ON;"))
        elif backend == "postgresql":
            conn.execute(text("SET TRANSACTION READ ONLY;"))

        try:
            result = conn.execute(text(stmt_sql))
            columns = list(result.keys())
            if limit is not None:
                fetched = result.fetchmany(limit + 1)
                truncated = len(fetched) > limit
                fetched = fetched[:limit]
            else:
                fetched = result.fetchall()
                truncated = False
            rows = [{col: row[idx] for idx, col in enumerate(columns)} for row in fetched]
        finally:
            conn.rollback()
            if backend == "sqlite":
                conn.execute(text("PRAGMA query_only = OFF;"))

    duration_ms = (time.perf_counter() - t0) * 1000.0
    return QueryResult(columns=columns, rows=rows, duration_ms=duration_ms, truncated=truncated)
