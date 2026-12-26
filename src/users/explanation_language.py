"""The language a user reads AI explanations in (sentence analysis, overviews, word meanings, dictation
summaries). The user picks it at sign-up or in their profile, and it doesn't follow the interface
language, so switching the interface doesn't regenerate anything. A new account starts with DEFAULT.
Accounts from before the choice existed have none stored and get it from their interface language."""
from users import repository

FIELD = 'explanation_language'
EXPLANATION_LANGUAGES = ('en', 'zh', 'zhTraditional', 'ja', 'ko', 'es', 'fr', 'de')
DEFAULT = 'en'


def is_valid(value):
    return value in EXPLANATION_LANGUAGES


def from_ui_language(ui_language):
    """Chinese interfaces read Chinese explanations, the rest English."""
    return ui_language if ui_language in ('zh', 'zhTraditional') else DEFAULT


def of_user(user_data):
    """The explanation language stored in a user hash, or the one derived from its interface language."""
    stored = (user_data or {}).get(FIELD)
    return stored if is_valid(stored) else from_ui_language((user_data or {}).get('language'))


def for_email(email):
    return of_user(repository.get_user_data(email))
