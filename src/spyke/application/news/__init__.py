"""Recent match highlights (Actualités) criteria registry and digest generator."""

from spyke.application.news.personalized import PersonalizedNewsService
from spyke.application.news.registry import (
    NEWS_CRITERIA_REGISTRY,
    NewsCriterion,
    get_criteria_registry_summary,
    get_criterion,
)
from spyke.application.news.service import NewsDigestReport, NewsGenerationService, get_active_news

__all__ = [
    "NEWS_CRITERIA_REGISTRY",
    "NewsCriterion",
    "NewsDigestReport",
    "NewsGenerationService",
    "PersonalizedNewsService",
    "get_active_news",
    "get_criteria_registry_summary",
    "get_criterion",
]
