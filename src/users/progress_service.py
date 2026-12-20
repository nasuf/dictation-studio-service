"""Dictation progress, practice duration and usage statistics."""
import json
import logging
import time
from datetime import datetime, timedelta, timezone

from content.errors import ContentError
from content.transcript_versions import for_learner
from content.difficulty import transcript_hash
from users import repository
from users.errors import UserError

logger = logging.getLogger(__name__)

EMPTY_DURATION_DATA = '{"duration": 0, "channels": {}, "date": {}}'


def _require_user(email):
    user_data = repository.get_user_data(email)
    if not user_data:
        raise UserError("User not found", 404)
    return user_data


def _today_start_ms():
    """Epoch milliseconds for the start of today in UTC, as a string key."""
    now_utc = datetime.now(timezone.utc)
    today_start_utc = datetime(now_utc.year, now_utc.month, now_utc.day, tzinfo=timezone.utc)
    return str(int(today_start_utc.timestamp() * 1000))


def _edition(email, channel_id, video_id, *, saving=False, expected=None):
    video = repository.get_video(channel_id, video_id)
    if not video:
        raise UserError("Video not found", 404)
    try:
        selected = for_learner(email, channel_id, video_id, video, expected=expected,
                               legacy_save=saving and expected is None)
    except ContentError as exc:
        raise UserError(exc.message, exc.status) from exc
    if not selected.get('transcript'):
        return {}
    return {'transcriptVersion': transcript_hash(selected['transcript'])}


def save_progress(user_email, progress_data):
    """Check the edition before saving the attempt and counters together."""
    channel_id = progress_data['channelId']
    video_id = progress_data['videoId']
    version = _edition(user_email, channel_id, video_id, saving=True, expected=progress_data.get('transcriptVersion'))
    user = repository._user_key(user_email)
    key = f"{channel_id}:{video_id}"
    result = {}

    def txn(pipe):
        if not pipe.exists(user):
            raise UserError("User not found", 404)
        raw, times = pipe.hmget(user, ['dictation_progress', 'duration_data'])
        records = json.loads(raw or '{}')
        record = records.get(key, {})
        if record.get('transcriptVersion') and record['transcriptVersion'] != version.get('transcriptVersion'):
            raise UserError("Different transcript edition. Reopen the exercise.", 409)
        records[key] = {**record, **version, **{field: progress_data[field] for field in
                                             ('userInput', 'currentTime', 'overallCompletion')}}
        duration = json.loads(times or EMPTY_DURATION_DATA)
        delta = progress_data['duration']
        duration['duration'] += delta
        channel = duration['channels'].setdefault(channel_id, {"duration": 0, "videos": {}})
        channel['duration'] += delta
        channel['videos'][video_id] = channel['videos'].get(video_id, 0) + delta
        today = _today_start_ms()
        duration['date'][today] = duration['date'].get(today, 0) + delta
        result.update(videoDuration=channel['videos'][video_id], channelTotalDuration=channel['duration'],
                      totalDuration=duration['duration'], dailyDuration=duration['date'][today])
        pipe.multi()
        pipe.hset(user, mapping={'dictation_progress': json.dumps(records), 'duration_data': json.dumps(duration)})

    repository.redis_user_client.transaction(txn, user)
    return result


def get_video_progress(user_email, channel_id, video_id):
    if not repository.video_exists(channel_id, video_id):
        raise UserError("Video not found", 404)
    user_data = _require_user(user_email)

    progress = json.loads(user_data.get('dictation_progress', '{}')).get(f"{channel_id}:{video_id}")
    if not progress:
        return {"channelId": channel_id, "videoId": video_id, "userInput": "", "currentTime": 0, "overallCompletion": 0}

    logger.info(f"Retrieved dictation progress for user: {user_email}, channel: {channel_id}, video: {video_id}")
    return {
        "channelId": channel_id,
        "videoId": video_id,
        **({'transcriptVersion': progress['transcriptVersion']} if 'transcriptVersion' in progress else {}),
        "userInput": progress['userInput'],
        "currentTime": progress['currentTime'],
        "overallCompletion": progress['overallCompletion']
    }


def get_channel_completion(user_email, channel_id):
    """({video_id: overallCompletion} for every video in the channel, 0 if not started,
    [video_id] of the started ones). A video is started once it has a progress record, which
    opening it on the quota creates at 0%."""
    if not repository.channel_exists(channel_id):
        raise UserError("Channel not found", 404)
    user_data = _require_user(user_email)

    dictation_progress = json.loads(user_data.get('dictation_progress', '{}'))
    channel_progress = {}
    started = []
    for video_id in repository.iter_channel_video_ids(channel_id):
        record = dictation_progress.get(f"{channel_id}:{video_id}")
        channel_progress[video_id] = (record or {}).get('overallCompletion', 0)
        if record is not None:
            started.append(video_id)

    logger.info(f"Retrieved dictation progress for user: {user_email}, channel: {channel_id}")
    return channel_progress, started


def get_started_channel_progress(user_email, channel_id):
    """[{videoId, overallCompletion}] for the videos in the channel the user has progress for."""
    user_data = _require_user(user_email)
    channel_progress = []
    for key, value in json.loads(user_data.get('dictation_progress', '{}')).items():
        if key.startswith(f"{channel_id}:"):
            channel_progress.append({'videoId': key.split(':')[1], 'overallCompletion': value['overallCompletion']})

    logger.info(f"Retrieved all dictation progress for user: {user_email}, channel: {channel_id}")
    return channel_progress


def get_all_progress(user_email):
    """Every started video, joined with channel and video details. That includes videos opened on
    the quota and not typed in yet, so the user can see which ones they already have."""
    user_data = _require_user(user_email)

    all_progress = []
    for key, value in json.loads(user_data.get('dictation_progress', '{}')).items():
        channel_id, video_id = key.split(':')

        channel_info = repository.get_channel(channel_id)
        if not channel_info:
            continue
        video_info = repository.get_video(channel_id, video_id)
        if not video_info:
            continue

        all_progress.append({
            'channelId': channel_id,
            'channelName': channel_info.get('name', channel_id),
            'videoId': video_id,
            'videoTitle': video_info.get('title', 'Unknown Title'),
            'videoLink': video_info.get('link', ''),
            'overallCompletion': value.get('overallCompletion', 0)
        })
    return all_progress


def get_durations(user_email):
    user_data = _require_user(user_email)
    duration_data = json.loads(user_data.get('duration_data', EMPTY_DURATION_DATA))
    logger.info(f"Retrieved total and daily durations for user: {user_email}")
    return {
        "totalDuration": duration_data.get('duration', 0),
        "dailyDurations": duration_data.get('date', {})
    }


def init_video_progress(user_email, channel_id, video_id):
    """Create empty progress for a newly registered video, keeping any existing progress."""
    edition = _edition(user_email, channel_id, video_id)
    user = repository._user_key(user_email)
    key = f"{channel_id}:{video_id}"

    def txn(pipe):
        if not pipe.exists(user):
            return
        records = json.loads(pipe.hget(user, 'dictation_progress') or '{}')
        if key in records:
            return
        records[key] = {**edition, 'userInput': {}, 'currentTime': int(time.time() * 1000), 'overallCompletion': 0}
        pipe.multi()
        pipe.hset(user, 'dictation_progress', json.dumps(records))

    repository.redis_user_client.transaction(txn, user)


def get_usage_stats(days):
    """Daily active users, practice duration and sign-ups for the last `days` days (UTC)."""
    now_utc = datetime.now(timezone.utc)
    # From today going back (days-1) days, so exactly `days` days are covered
    end_date_for_range = now_utc.date()
    start_date_for_range = end_date_for_range - timedelta(days=days-1)
    start_date = datetime.combine(start_date_for_range, datetime.min.time()).replace(tzinfo=timezone.utc)

    daily_stats = {}
    total_active_users = set()
    total_duration = 0
    daily_new_users = {}  # Track new user registrations by date

    for user_email, user_data in repository.iter_users():
        try:
            if 'created_at' in user_data:
                try:
                    created_dt = datetime.fromtimestamp(int(user_data['created_at']) / 1000, tz=timezone.utc)
                    if start_date <= created_dt <= now_utc:
                        date_key = created_dt.strftime('%Y-%m-%d')
                        daily_new_users[date_key] = daily_new_users.get(date_key, 0) + 1
                except (ValueError, TypeError) as e:
                    logger.warning(f"Error processing created_at timestamp for {user_email}: {str(e)}")

            if 'duration_data' in user_data:
                date_data = json.loads(user_data['duration_data']).get('date', {})
                for date_timestamp_str, duration in date_data.items():
                    try:
                        date_dt = datetime.fromtimestamp(int(date_timestamp_str) / 1000, tz=timezone.utc)
                        if not (start_date <= date_dt <= now_utc):
                            continue
                        date_key = date_dt.strftime('%Y-%m-%d')
                        stats = daily_stats.setdefault(date_key, {'date': date_key, 'activeUsers': set(), 'totalDuration': 0})
                        # Only count a user as active if they actually practised
                        if duration > 0:
                            stats['activeUsers'].add(user_email)
                            stats['totalDuration'] += duration
                            total_active_users.add(user_email)
                            total_duration += duration
                    except (ValueError, TypeError) as e:
                        logger.warning(f"Error processing date timestamp {date_timestamp_str}: {str(e)}")
                        continue
        except Exception as e:
            logger.error(f"Error processing user data for {user_email}: {str(e)}")
            continue

    # Fill in missing dates with zero values
    current_date = start_date_for_range
    while current_date <= end_date_for_range:
        date_key = current_date.strftime('%Y-%m-%d')
        daily_stats.setdefault(date_key, {'date': date_key, 'activeUsers': set(), 'totalDuration': 0})
        current_date += timedelta(days=1)

    dates = sorted(daily_stats.keys())
    return {
        'summary': {
            'totalActiveUsers': len(total_active_users),
            'totalDuration': total_duration,
            'avgDailyDuration': total_duration / days if days > 0 else 0,
            'totalNewUsers': sum(daily_new_users.values()),
            'period': f'Last {days} days'
        },
        'dailyActiveUsers': [{'date': d, 'activeUsers': len(daily_stats[d]['activeUsers'])} for d in dates],
        'dailyDuration': [{'date': d, 'duration': daily_stats[d]['totalDuration']} for d in dates],
        'dailyNewUsers': [{'date': d, 'newUsers': daily_new_users.get(d, 0)} for d in dates]
    }
