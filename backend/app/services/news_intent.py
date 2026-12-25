"""Local recency policy; no model call is needed to choose a news window."""
import re


def news_time_range(question: str) -> str | None:
    text = question.lower()
    # Explicit historical requests must not silently become current-news searches.
    if re.search(r'\b(?:19|20)\d{2}\b', text):
        return None
    news = re.search(r'\b(news|actualités?|nouvelles)\b', text)
    recent = re.search(r"\b(latest|recent|current|today|dernières?|récentes?|aujourd'hui)\b", text)
    if not (news and recent):
        return None
    if re.search(r"\b(today|aujourd'hui)\b", text):
        return 'day'
    if re.search(r'\b(month|mois)\b', text):
        return 'month'
    return 'week'
