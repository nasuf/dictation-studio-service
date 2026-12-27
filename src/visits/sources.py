"""Where a visitor came from: a site's host, the utm_source of a link, or one of the page's own words
(direct, invite, articles). It comes from the browser, so it is only ever a short label."""
import re

UNKNOWN = 'other'
FIELD = 'signup_source'
_LABEL = re.compile(r'[a-z0-9][a-z0-9._-]{0,59}')


def clean(value):
    label = value.strip().lower() if isinstance(value, str) else ''
    return label if _LABEL.fullmatch(label) else UNKNOWN
