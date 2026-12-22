"""User configuration and the missed-words notebook."""
import json
import logging

from insights import repository as insights_repository, word_contexts
from payments import plans
from users import explanation_language, repository
from users.errors import UserError

logger = logging.getLogger(__name__)

# The only user fields a client may write through POST /user/config.
# Everything else (role, plan, quota, progress...) is server-managed.
USER_CONFIG_FIELDS = {'language', 'dictation_config', explanation_language.FIELD}


def _require_user(email):
    user_data = repository.get_user_data(email)
    if not user_data:
        raise UserError("User not found", 404)
    return user_data


def _update_nested_dict(d, u):
    for k, v in u.items():
        if isinstance(v, dict):
            d[k] = _update_nested_dict(d.get(k, {}), v)
        else:
            d[k] = v
    return d


def update_config(user_email, config_data):
    """Merge dict values into the stored ones, replace everything else. Returns the new config."""
    if not isinstance(config_data, dict):
        raise UserError("Invalid configuration", 400)
    forbidden = sorted(set(config_data) - USER_CONFIG_FIELDS)
    if forbidden:
        logger.warning(f"User {user_email} tried to write non-config fields: {forbidden}")
        raise UserError(f"Fields not allowed: {', '.join(forbidden)}", 400)
    if explanation_language.FIELD in config_data and not explanation_language.is_valid(
            config_data[explanation_language.FIELD]):
        raise UserError("Unsupported explanation language", 400)

    user_data = _require_user(user_email)
    # Keep the explanation language of a user who never picked one when their interface language changes
    if 'language' in config_data and explanation_language.FIELD not in config_data \
            and not user_data.get(explanation_language.FIELD):
        repository.set_field(user_email, explanation_language.FIELD, explanation_language.of_user(user_data))

    for key, value in config_data.items():
        if isinstance(value, (dict, list)):
            try:
                existing_dict = json.loads(user_data.get(key, '{}'))
            except json.JSONDecodeError:
                existing_dict = {}
            updated_value = _update_nested_dict(existing_dict, value) if isinstance(value, dict) else value
            repository.set_json_field(user_email, key, updated_value)
        else:
            repository.set_field(user_email, key, value)

    logger.info(f"Updated configuration for user: {user_email}")
    return _public_info(user_email)


def get_config(user_email):
    _require_user(user_email)
    logger.info(f"Retrieved configuration for user: {user_email}")
    return _public_info(user_email)


def _public_info(user_email):
    info = repository.get_public_user_info(user_email)
    info[explanation_language.FIELD] = explanation_language.of_user(info)
    return plans.attach_plan(info, user_email)


def list_all_users():
    """Every user hash with JSON fields decoded (admin view)."""
    users = []
    all_plans = plans.get_all_plans()
    for email, user_data in repository.iter_users():
        user_info = {}
        for k, v in user_data.items():
            try:
                user_info[k] = json.loads(v)
            except json.JSONDecodeError:
                user_info[k] = v
        users.append(plans.with_plan(user_info, all_plans.get(email)))
    logger.info(f"Retrieved information for {len(users)} users")
    return users


# Missed words are stored as {language: [words]}; older records are a flat list.

def detect_word_language(word):
    """Guess the language from the first character's Unicode block."""
    if not word:
        return "other"

    char_code = ord(word[0])

    # Chinese character range
    if 0x4e00 <= char_code <= 0x9fff:
        return "zh"
    # Japanese character ranges (Hiragana, Katakana)
    elif (0x3040 <= char_code <= 0x309f) or (0x30a0 <= char_code <= 0x30ff):
        return "ja"
    # Korean character range (Hangul)
    elif 0xac00 <= char_code <= 0xd7a3:
        return "ko"
    # Basic Latin alphabet and common English characters
    elif (0x0020 <= char_code <= 0x007f) or (0x0080 <= char_code <= 0x00ff):
        return "en"
    # Other languages/scripts
    else:
        return "other"


def _group_by_language(words, struct=None, dedupe=True, language=None):
    struct = {} if struct is None else struct
    for word in words:
        lang_words = struct.setdefault(language or detect_word_language(word), [])
        if not dedupe or word not in lang_words:
            lang_words.append(word)
    return struct


def _flatten(struct):
    """Flat list for backward compatibility with older clients."""
    return [word for lang_words in struct.values() for word in lang_words]


def add_missed_words(user_email, words, context=None):
    if not all(isinstance(w, str) and w.strip() for w in words):
        raise UserError("Invalid words", 400)
    user_data = _require_user(user_email)
    try:
        missed_words_struct = json.loads(user_data.get('missed_words', '[]'))
        if not isinstance(missed_words_struct, dict):
            # Old list format, convert to structured format
            old_words = missed_words_struct if isinstance(missed_words_struct, list) else []
            missed_words_struct = _group_by_language(old_words)
    except json.JSONDecodeError:
        missed_words_struct = {}

    language = word_contexts.save(user_email, words, context) if context is not None else None
    _group_by_language(words, missed_words_struct, language=language)
    repository.set_json_field(user_email, 'missed_words', missed_words_struct)

    logger.info(f"Updated missed words for user: {user_email}")
    return _flatten(missed_words_struct), missed_words_struct


def get_missed_words(user_email):
    """Returns (flat list, structured dict). Migrates old list records to the structured format."""
    user_data = _require_user(user_email)
    try:
        missed_words = json.loads(user_data.get('missed_words', '[]'))
    except json.JSONDecodeError:
        logger.warning(f"Failed to parse missed words for user: {user_email}")
        return [], {}

    if not isinstance(missed_words, dict):
        old_words = missed_words if isinstance(missed_words, list) else []
        missed_words = _group_by_language(old_words, dedupe=False)
        repository.set_json_field(user_email, 'missed_words', missed_words)

    logger.info(f"Retrieved missed words for user: {user_email}")
    return _flatten(missed_words), missed_words


def delete_missed_words(user_email, words):
    """Returns (flat list, structured dict) after removing the words."""
    user_data = _require_user(user_email)
    if not all(isinstance(w, str) for w in words):
        raise UserError("Invalid words", 400)
    insights_repository.delete_word_contexts(user_email, words)
    words_to_delete = set(words)
    try:
        missed_words_struct = json.loads(user_data.get('missed_words', '[]'))
    except json.JSONDecodeError:
        repository.set_json_field(user_email, 'missed_words', {})
        return [], {}

    if not isinstance(missed_words_struct, dict):
        # Old list format stays a list
        old_words = set(missed_words_struct if isinstance(missed_words_struct, list) else [])
        updated_words = list(old_words - words_to_delete)
        repository.set_json_field(user_email, 'missed_words', updated_words)
        return updated_words, {}

    # Remove the words and drop languages left empty
    missed_words_struct = {
        lang: [word for word in lang_words if word not in words_to_delete]
        for lang, lang_words in missed_words_struct.items()
    }
    missed_words_struct = {lang: lang_words for lang, lang_words in missed_words_struct.items() if lang_words}
    repository.set_json_field(user_email, 'missed_words', missed_words_struct)

    logger.info(f"Deleted specified words for user: {user_email}")
    return _flatten(missed_words_struct), missed_words_struct
