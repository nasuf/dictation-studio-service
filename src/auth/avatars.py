"""Sign-up avatars are DiceBear "Adventurer" pictures kept with the site (dictation-studio-ui/public/avatars),
so no avatar loads from api.dicebear.com. Logins still send the DiceBear address saved in an account's
Supabase profile; saving it as is would undo the migration, so it is mapped to the hosted copy here."""
import re

SITE = 'https://www.dictationstudio.com'
_DICEBEAR = re.compile(r'https://api\.dicebear\.com/6\.x/adventurer/svg\?seed=([^&#]+)')
# Seeds the sign-up page offers, and the random ones of accounts made before the avatars were hosted
_PICKED = re.compile(r'\d{1,2}')
_RANDOM = re.compile(r'0\.\d{1,20}')


def hosted(avatar):
    """The hosted address of a DiceBear avatar we keep a copy of, else the avatar unchanged."""
    match = _DICEBEAR.fullmatch(avatar or '')
    if not match:
        return avatar
    seed = match.group(1)
    if _PICKED.fullmatch(seed):
        return f'{SITE}/avatars/{int(seed)}.svg'
    if _RANDOM.fullmatch(seed) and seed in LEGACY_SEEDS:
        return f'{SITE}/avatars/legacy/{seed}.svg'
    return avatar


# The random seeds in use when the avatars were copied (2026-12-24); each has legacy/<seed>.svg
LEGACY_SEEDS = frozenset(
{
    '0.057656644925315303',
    '0.14451135642622837',
    '0.16114252225313797',
    '0.1679776610162218',
    '0.23270316973304395',
    '0.23664675195640628',
    '0.252874760056082',
    '0.26298631169678366',
    '0.2711926997118974',
    '0.29199058497973507',
    '0.2924540802305321',
    '0.35139899428493215',
    '0.3752747675880097',
    '0.3753129375048111',
    '0.39672079437398344',
    '0.436480962651126',
    '0.4380475585747856',
    '0.4486127949553296',
    '0.4929396729640656',
    '0.5005614787363314',
    '0.5100756355487658',
    '0.5128199637256129',
    '0.5229866838611938',
    '0.5372463679894435',
    '0.5756762665790631',
    '0.648754367563272',
    '0.6717778499886068',
    '0.6888315076117159',
    '0.7590552965252583',
    '0.7652043426398879',
    '0.7799767321240231',
    '0.7868169946040312',
    '0.8069944824000183',
    '0.8117604715914883',
    '0.8392073936119089',
    '0.8439963118571031',
    '0.8644240034935807',
    '0.8765162594346749',
    '0.8765179942832091',
    '0.9121600385219489',
    '0.9318232878869818',
})
