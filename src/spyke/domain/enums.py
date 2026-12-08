"""
Énumérations métier pour PyVolley.
"""

from enum import StrEnum


class Gender(StrEnum):
    """Genre de la compétition ou de l'équipe."""

    MASCULIN = "MASCULIN"
    FEMININ = "FEMININ"
    MIXTE = "MIXTE"


class Category(StrEnum):
    """Catégorie d'âge FFVB."""

    SENIOR = "SENIOR"
    M21 = "M21"
    M18 = "M18"
    M15 = "M15"
    M13 = "M13"
    M11 = "M11"
    JEUNES = "JEUNES"
    VETERAN = "VETERAN"


class Division(StrEnum):
    """Niveau d'échelon de compétition."""

    PRO_A = "PRO A"
    PRO_B = "PRO B"
    SUPERCOUPE = "SUPERCOUPE"
    ELITE = "ELITE"
    ELITE_AVENIR = "ELITE AVENIR"
    NATIONALE_1 = "NATIONALE 1"
    NATIONALE_2 = "NATIONALE 2"
    NATIONALE_3 = "NATIONALE 3"
    NATIONALE = "NATIONALE"
    COUPE_DE_FRANCE = "COUPE DE FRANCE"
    COUPE_DE_FRANCE_BEACH = "COUPE DE FRANCE BEACH"
    COUPE_DE_FRANCE_ASSIS = "COUPE DE FRANCE ASSIS"
    COUPE_DE_FRANCE_SOURD = "COUPE DE FRANCE SOURD"
    COUPE_DE_FRANCE_JEUNES = "COUPE DE FRANCE JEUNES"
    PRE_NATIONALE = "PRE NATIONALE"
    REGIONALE_1 = "REGIONALE 1"
    REGIONALE = "REGIONALE"
    REGIONALE_2 = "REGIONALE 2"
    REGIONALE_3 = "REGIONALE 3"
    REGIONALE_4 = "REGIONALE 4"
    JEUNES_ELITE = "JEUNES ELITE"
    JEUNES_REGIONALE = "JEUNES REGIONALE"
    PRE_REGIONALE = "PRE REGIONALE"
    DEPARTEMENTALE_1 = "DEPARTEMENTALE 1"
    DEPARTEMENTALE = "DEPARTEMENTALE"
    DEPARTEMENTALE_2 = "DEPARTEMENTALE 2"
    DEPARTEMENTALE_3 = "DEPARTEMENTALE 3"
    DEPARTEMENTALE_4 = "DEPARTEMENTALE 4"
    JEUNES_DEPARTEMENTALE = "JEUNES DEPARTEMENTALE"
    LOISIR = "LOISIR"
    UNKNOWN = "UNKNOWN"


class Echelon(StrEnum):
    INTERNATIONAL = "INTERNATIONAL"
    NATIONAL = "NATIONAL"
    REGIONAL = "REGIONAL"
    DEPARTEMENTAL = "DEPARTEMENTAL"


class TypeSanction(StrEnum):
    """Type de sanction sportive FFVB."""

    AVERTISSEMENT = "A"  # Carton jaune
    PENALITE = "P"  # Carton rouge = point adverse
    EXPULSION = "E"  # Exclusion du set
    DISQUALIFICATION = "D"  # Exclusion du match


class RoleReferee(StrEnum):
    """Rôle de l'arbitre sur une feuille de match."""

    PREMIER = "1er"
    SECOND = "2ème"
    MARQUEUR = "Marqueur"
    MARQUEUR_ASSISTANT = "Marqueur assistant"
    RESPONSABLE_SALLE = "Responsable de salle"
    JUGE_LIGNE = "Juge de ligne"


class RolePlayer(StrEnum):
    """Rôles officiels et tactiques d'un joueur de volleyball."""

    PASSEUR = "PASSEUR"
    POINTU = "POINTU"
    CENTRAL = "CENTRAL"
    RECEPTIONNEUR_ATTAQUANT = "RECEPTIONNEUR_ATTAQUANT"
    LIBERO = "LIBERO"
    POLYVALENT = "POLYVALENT"
    INDETERMINE = "INDETERMINE"


class RoleCoach(StrEnum):
    """Rôle d'un officiel d'équipe sur une feuille de match FFVB."""

    EA = "EA"  # Entraîneur principal
    EB = "EB"  # Entraîneur adjoint 1
    EC = "EC"  # Entraîneur adjoint 2 / chef
    ME = "ME"  # Médecin
    SO = "SO"  # Soigneur / Kinésithérapeute
    OTHER = "OTHER"

    @classmethod
    def from_raw(cls, label: str | None) -> "RoleCoach":
        """Normalize a raw FDME official role code into a RoleCoach value."""
        if not label:
            return cls.OTHER
        cleaned = label.strip().upper().rstrip(".")
        if cleaned in cls.__members__:
            return cls[cleaned]
        if cleaned in {"ENTRAINEUR", "COACH"}:
            return cls.EA
        if cleaned in {"ASSISTANT", "ADJOINT"}:
            return cls.EB
        return cls.OTHER


class Side(StrEnum):
    """Côté d'une équipe sur le terrain."""

    HOME = "HOME"
    AWAY = "AWAY"


class MatchStatus(StrEnum):
    """Statut d'un match de volleyball."""

    SCHEDULED = "SCHEDULED"
    PLAYED = "PLAYED"
    POSTPONED = "POSTPONED"
    CANCELLED = "CANCELLED"
    FORFEIT = "FORFEIT"
    DOUBLE_FORFEIT = "DOUBLE_FORFEIT"
    PENALTY = "PENALTY"
    EXEMPT = "EXEMPT"
    UNKNOWN = "UNKNOWN"


class PlayFormat(StrEnum):
    """Format de jeu d'une compétition de volleyball."""

    SIX_VS_SIX = "6x6"
    FOUR_VS_FOUR = "4x4"
    THREE_VS_THREE = "3x3"
    TWO_VS_TWO = "2x2"


class PlayVariant(StrEnum):
    """Variante de jeu d'une compétition de volleyball."""

    STANDARD = "Standard"
    SOURD = "Sourd"
    ASSIS = "Assis"
    BEACH = "Beach"


class ResolutionStatus(StrEnum):
    """Confidence state when an external record is linked to a canonical entity."""

    MATCH = "MATCH"
    PROBABLE = "PROBABLE"
    AMBIGUOUS = "AMBIGUOUS"
    UNRESOLVED = "UNRESOLVED"


class RawDataCategory(StrEnum):
    """Type de données brutes importées depuis un fichier source."""

    CALENDAR = "CALENDAR"
    COMPETITIONS = "COMPETITIONS"
    FDME = "FDME"
    POOL_FDME = "POOL_FDME"
    CLUBS = "CLUBS"
    ENTITIES = "ENTITIES"
    ENTITIES_CODE = "ENTITIES_CODE"
    ENTITY = "ENTITY"
    ADDRESSIER = "ADDRESSIER"
    LNV_STATS = "LNV_STATS"


class AddressCategory(StrEnum):
    """Catégorie structurelle d'une adresse postale française normalisée."""

    COMPLETE = "COMPLETE"
    BUILDING_CITY = "BUILDING_CITY"
    PO_BOX_CITY = "PO_BOX_CITY"
    CITY_ONLY = "CITY_ONLY"
    STREET_ONLY = "STREET_ONLY"
    INVALID = "INVALID"


class GeocodingPrecision(StrEnum):
    """Granularité de géocodage obtenue pour une adresse ou une salle."""

    HOUSENUMBER = "housenumber"
    STREET = "street"
    LOCALITY = "locality"
    MUNICIPALITY = "municipality"
    MANUAL = "manual"


class ArchiveMode(StrEnum):
    DISABLED = "DISABLED"  # Toujours effectuer la requête HTTP
    USE = "USE"  # Lire le cache, sinon télécharger
    REFRESH = "REFRESH"  # Télécharger et remplacer le cache
    OFFLINE = "OFFLINE"  # Cache obligatoire, aucune requête HTTP
