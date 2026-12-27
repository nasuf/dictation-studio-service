"""Admin statistics: channel and video counts, video breakdown by visibility, refined flag and channel."""
import logging

from admin import repository

logger = logging.getLogger(__name__)


def totals():
    """Returns (channel_count, video_count)."""
    channel_count = repository.count_channels()
    video_count = repository.count_videos()
    logger.info(f"Admin stats retrieved: {channel_count} channels, {video_count} videos")
    return channel_count, video_count


def video_analytics():
    """Returns (summary, per-channel stats sorted by total_videos descending)."""
    total_videos = 0
    public_videos = 0
    private_videos = 0
    refined_videos = 0
    channel_stats = {}

    for video_key, video_data in repository.iter_videos():
        # Every key counts towards the total, even an empty hash or a malformed key
        total_videos += 1
        if not video_data:
            continue

        key_parts = video_key.split(':')
        if len(key_parts) < 3:
            continue
        channel_id = key_parts[1]

        stats = channel_stats.setdefault(channel_id, {
            'channel_id': channel_id,
            'total_videos': 0,
            'public_videos': 0,
            'private_videos': 0,
            'refined_videos': 0
        })
        stats['total_videos'] += 1

        # Anything that isn't public (private, hidden, ...) counts as private
        if video_data.get('visibility', 'private').lower() == 'public':
            public_videos += 1
            stats['public_videos'] += 1
        else:
            private_videos += 1
            stats['private_videos'] += 1

        if video_data.get('is_refined', 'false').lower() == 'true':
            refined_videos += 1
            stats['refined_videos'] += 1

    channel_analytics = []
    for channel_id, stats in channel_stats.items():
        channel_data = repository.get_channel(channel_id)
        unknown = f'Unknown Channel ({channel_id})'
        channel_analytics.append({**stats, 'channel_name': channel_data.get('name', unknown) if channel_data else unknown})
    channel_analytics.sort(key=lambda x: x['total_videos'], reverse=True)

    logger.info(f"Analytics retrieved: {total_videos} total videos, {len(channel_analytics)} channels")
    summary = {
        "total_videos": total_videos,
        "public_videos": public_videos,
        "private_videos": private_videos,
        "refined_videos": refined_videos,
        "unrefined_videos": total_videos - refined_videos
    }
    return summary, channel_analytics


def listening_analytics():
    """Whether the second listen is used and helps, and what follows the practice of a type of difference."""
    return {'weeks': repository.listening_weeks(12), 'drills': repository.listening_drills(28),
            'reports': repository.listening_report_counts()}
