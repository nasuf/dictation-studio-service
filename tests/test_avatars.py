"""DiceBear avatars map to the copies the site hosts, at login and in the one-off migration."""
from auth import avatars
from jobs import migrate_avatars

from test_auth_login import VALID_SUPABASE_TOKEN, VERIFIED_EMAIL, auth_client  # noqa: F401

DICEBEAR = 'https://api.dicebear.com/6.x/adventurer/svg?seed='
LEGACY = next(iter(avatars.LEGACY_SEEDS))


def test_picked_avatar_maps_to_its_number():
    assert avatars.hosted(DICEBEAR + '7') == 'https://www.dictationstudio.com/avatars/7.svg'


def test_random_seed_with_a_copy_maps_to_legacy():
    assert avatars.hosted(DICEBEAR + LEGACY) == f'https://www.dictationstudio.com/avatars/legacy/{LEGACY}.svg'


def test_other_avatars_are_unchanged():
    for avatar in [None, '', 'https://lh3.googleusercontent.com/a/x', DICEBEAR + '0.123',
                   DICEBEAR + '../x', DICEBEAR + '7&size=64', 'https://www.dictationstudio.com/avatars/3.svg']:
        assert avatars.hosted(avatar) == avatar


def test_login_saves_the_hosted_avatar(auth_client, redis):  # noqa: F811
    _, client = auth_client
    for path in ['/auth/login', '/auth/userinfo']:
        resp = client.post(path, json={'username': 'u', 'avatar': DICEBEAR + '3',
                                       'supabase_access_token': VALID_SUPABASE_TOKEN})
        assert resp.status_code == 200, resp.json
        assert redis.hget(f'user:{VERIFIED_EMAIL}', 'avatar') == 'https://www.dictationstudio.com/avatars/3.svg'
        redis.delete(f'user:{VERIFIED_EMAIL}')


def test_migration(redis):
    redis.hset('user:a@x.test', mapping={'email': 'a@x.test', 'avatar': DICEBEAR + LEGACY})
    redis.hset('user:b@x.test', mapping={'email': 'b@x.test', 'avatar': 'https://lh3.googleusercontent.com/a/x'})
    redis.hset('user:c@x.test', mapping={'email': 'c@x.test', 'avatar': DICEBEAR + '0.5'})

    assert migrate_avatars.migrate(dry_run=True) == {'users': 3, 'moved': 1, 'left_on_dicebear': 1}
    assert redis.hget('user:a@x.test', 'avatar') == DICEBEAR + LEGACY

    migrate_avatars.migrate()
    assert redis.hget('user:a@x.test', 'avatar').endswith(f'/avatars/legacy/{LEGACY}.svg')
    assert redis.hget('user:b@x.test', 'avatar') == 'https://lh3.googleusercontent.com/a/x'
    assert migrate_avatars.migrate()['moved'] == 0
