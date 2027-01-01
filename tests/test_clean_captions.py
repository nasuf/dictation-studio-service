"""Subtitle format leftovers: kept out on the way in, and removed from what is stored without losing anything."""
import json

import pytest

from content import transcript_versions
from content.difficulty import transcript_hash
from content.transcript_utils import clean_caption, parse_srt_file
from jobs import clean_captions


@pytest.mark.parametrize(('raw', 'clean'), [
    ('Bonjour à tous\\h!', 'Bonjour à tous !'), ('Guten Tag,\\h\\h', 'Guten Tag,'), ('ce\\hnouvel épisode', 'ce nouvel épisode'),
    ('{\\an2}"Well, it’s a weak case."', '"Well, it’s a weak case."'), ('one\\Ntwo', 'one two'),
    ('<i>Oliver y Benji</i> ,', 'Oliver y Benji ,'), ('<font color="#fff">Hi</font>', 'Hi'), ('\u200b\u200b1단계', '1단계'),
    # Not formatting
    ('다들 <STARBOY>', '다들 <STARBOY>'), ('a < b and c > d', 'a < b and c > d'), ('{laughs} 50/50', '{laughs} 50/50'),
    ('👩\u200d🍳 cooks', '👩\u200d🍳 cooks')])
def test_only_the_subtitle_format_is_removed(raw, clean):
    assert clean_caption(raw) == clean


def test_an_uploaded_file_comes_in_clean(tmp_path):
    path = tmp_path / 'x.srt'
    path.write_text('1\n00:00:01,000 --> 00:00:02,500\n{\\an8}Bonjour\\h!\n<i>Ça va ?</i>\n', encoding='utf-8')
    assert parse_srt_file(path) == [{'start': 1.0, 'end': 2.5, 'transcript': 'Bonjour ! Ça va ?'}]


@pytest.fixture
def stored(resource_redis):
    def add(video, lines, **fields):
        raw = json.dumps([dict(start=i, end=i + 1, transcript=t) for i, t in enumerate(lines)])
        resource_redis.hset(f'video:ch:{video}', mapping={
            'video_id': video, 'visibility': 'private', 'transcript': raw, 'is_refined': 'true', 'refined_at': '5',
            'refine_version': 'v7.2', 'refine_method': 'auto', 'title': video, **fields})
        return raw
    return add


def lines(redis, video, field='transcript'):
    return [row['transcript'] for row in json.loads(redis.hget(f'video:ch:{video}', field))]


def test_cleaning_keeps_times_versions_and_the_refined_mark(stored, resource_redis, tmp_path, capsys):
    before = stored('dirty', ['Bonjour\\h!', 'Rien  à changer'], original_transcript=json.dumps([dict(start=0, end=1, transcript='x\\hy')]))
    stored('clean', ['Rien  à changer'])
    public = stored('open', ['{\\an2}"Well,"'], visibility='public')
    backup = str(tmp_path / 'backup.json')

    clean_captions.main([])
    assert resource_redis.hget('video:ch:dirty', 'transcript') == before and 'ch:open' in capsys.readouterr().out
    assert clean_captions.apply(backup) == 1
    record = resource_redis.hgetall('video:ch:dirty')
    assert lines(resource_redis, 'dirty') == ['Bonjour !', 'Rien  à changer'] and lines(resource_redis, 'dirty', 'original_transcript') == ['x y']
    assert json.loads(record['transcript'])[1]['start'] == 1
    assert (record['is_refined'], record['refined_at'], record['refine_version'], record['refine_method']) == ('true', '5', 'v7.2', 'auto')
    assert resource_redis.hget('video:ch:open', 'transcript') == public
    # Whoever began before stays on the edition they know
    assert resource_redis.hget(transcript_versions.keys('ch', 'dirty')[0], transcript_hash(before)) == before
    with pytest.raises(SystemExit):
        clean_captions.apply(backup)

    assert clean_captions.restore(backup) == 1
    assert resource_redis.hget('video:ch:dirty', 'transcript') == before
    assert lines(resource_redis, 'dirty', 'original_transcript') == ['x\\hy']


def test_public_videos_only_when_asked_and_later_edits_survive_a_restore(stored, resource_redis, tmp_path):
    stored('open', ['{\\an2}"Well,"'], visibility='public')
    backup = str(tmp_path / 'backup.json')
    assert clean_captions.apply(backup, public=True) == 1 and lines(resource_redis, 'open') == ['"Well,"']
    edited = json.dumps([dict(start=0, end=1, transcript='Edited')])
    resource_redis.hset('video:ch:open', 'transcript', edited)
    assert clean_captions.restore(backup) == 0 and resource_redis.hget('video:ch:open', 'transcript') == edited
