"""Store the videos' audio difficulty metrics, then grade every video now rather than when it is next
listed. Run in the service container:
docker exec dictation-studio-service python -m jobs.regrade_difficulty [AUDIO_METRICS_JSON]
AUDIO_METRICS_JSON: {"channel_id:video_id": {"wpm": ..., "clarity": ...}}, measured offline by running
Whisper on each video's audio. Videos it doesn't list keep the audio metrics they have.
"""
import json
import sys
from collections import Counter

from content import difficulty, repository


def main(metrics_path=None):
    metrics = json.load(open(metrics_path)) if metrics_path else {}
    languages = {channel_id: channel.get('language') for channel_id, channel in repository.iter_channels()}
    stored, levels = 0, Counter()
    for channel_id, video in repository.iter_all_videos():
        video_id = video.get('video_id')
        if not video_id:
            continue
        audio = metrics.get(f"{channel_id}:{video_id}")
        if audio:
            value = json.dumps({'wpm': audio['wpm'], 'clarity': audio['clarity']})
            repository.set_video_field(channel_id, video_id, 'audio_metrics', value)
            video['audio_metrics'] = value
            stored += 1
        grade, new_value = difficulty.cached_grade(video, languages.get(channel_id))
        if new_value:
            repository.set_video_field(channel_id, video_id, 'difficulty', new_value)
        levels[(grade or {}).get('level')] += 1
    return {'audio_metrics_stored': stored, 'levels': {str(k): v for k, v in sorted(levels.items(), key=str)}}


if __name__ == '__main__':
    print(json.dumps(main(sys.argv[1] if len(sys.argv) > 1 else None)))
