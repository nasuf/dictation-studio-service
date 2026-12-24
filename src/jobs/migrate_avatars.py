"""Point accounts' DiceBear avatars at the copies the site hosts (see auth/avatars.py). Run once:
docker exec dictation-studio-service python -m jobs.migrate_avatars --dry-run
docker exec dictation-studio-service python -m jobs.migrate_avatars
"""
import logging
import sys

from auth import avatars, repository

logging.basicConfig(level=logging.INFO)


def migrate(dry_run=False):
    """Rewrite each avatar that has a hosted copy. Returns the counts."""
    counts = {'users': 0, 'moved': 0, 'left_on_dicebear': 0}
    for user in repository.iter_users():
        counts['users'] += 1
        avatar = user.get('avatar')
        new = avatars.hosted(avatar)
        if new != avatar:
            counts['moved'] += 1
            if not dry_run:
                repository.set_user_field(user['email'], 'avatar', new)
        elif avatar and 'api.dicebear.com' in avatar:
            counts['left_on_dicebear'] += 1
            logging.info(f"No hosted copy for {user.get('email')}: {avatar}")
    return counts


if __name__ == '__main__':
    print(migrate(dry_run='--dry-run' in sys.argv[1:]))
