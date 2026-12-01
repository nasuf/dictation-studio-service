"""User submissions reviewed by admins: channel recommendations, feedback messages and
video error reports. Each is stored as a JSON list on the submitting user's hash."""
import base64
import json
import logging
import time
import uuid
from datetime import datetime, timezone

from users import repository
from users.errors import UserError

logger = logging.getLogger(__name__)

VALID_ERROR_TYPES = ['transcript_error', 'timing_error', 'missing_content', 'other']
VALID_REPORT_STATUSES = ['pending', 'resolved', 'rejected']
REPORT_REQUIRED_FIELDS = ['channelId', 'channelName', 'videoId', 'videoTitle', 'errorType', 'description']


def _require_user(email):
    user_data = repository.get_user_data(email)
    if not user_data:
        raise UserError("User not found", 404)
    return user_data


def _load_list(user_data, field):
    try:
        return json.loads(user_data.get(field, '[]'))
    except json.JSONDecodeError:
        return []


# Channel recommendations

def get_recommendations(user_email):
    recommendations = _load_list(_require_user(user_email), 'channel_recommendations')
    logger.info(f"Retrieved channel recommendations for user: {user_email}")
    return recommendations


def submit_recommendation(user_email, data):
    if 'link' not in data:
        raise UserError("Channel link is required", 400)
    if 'language' not in data:
        raise UserError("Channel language is required", 400)

    recommendations = _load_list(_require_user(user_email), 'channel_recommendations')
    new_recommendation = {
        'id': f"REC_{str(int(time.time()*1000))}",
        'name': data['name'],
        'link': data['link'],
        'submittedAt': int(datetime.now(timezone.utc).timestamp() * 1000),
        'status': 'pending',
        'language': data['language']
    }
    recommendations.append(new_recommendation)
    repository.set_json_field(user_email, 'channel_recommendations', recommendations)

    logger.info(f"Channel recommendation submitted by user: {user_email}")
    return new_recommendation


def list_all_recommendations():
    """Every user's recommendations tagged with userEmail, newest first."""
    all_recommendations = []
    for user_email, user_data in repository.iter_users():
        try:
            if 'channel_recommendations' in user_data:
                recommendations = json.loads(user_data['channel_recommendations'])
                for recommendation in recommendations:
                    recommendation['userEmail'] = user_email
                all_recommendations.extend(recommendations)
        except Exception as e:
            logger.error(f"Error processing recommendations for user {user_email}: {str(e)}")
            continue

    all_recommendations.sort(key=lambda x: x.get('submittedAt', ''), reverse=True)
    logger.info("Admin retrieved all channel recommendations")
    return all_recommendations


def review_recommendation(recommendation_id, update_data, admin_email):
    """Approve (creating the channel) or reject a recommendation. Returns (message, recommendation)."""
    for user_email, user_data in repository.iter_users():
        if 'channel_recommendations' not in user_data:
            continue
        recommendations = json.loads(user_data['channel_recommendations'])
        for recommendation in recommendations:
            if recommendation.get('id') != recommendation_id:
                continue

            if 'status' in update_data:
                recommendation['status'] = update_data['status']

            if update_data['status'] == 'approved':
                channel_id = update_data['channelId']
                if repository.channel_exists(channel_id):
                    logger.error(f"Channel {channel_id} already exists in redis")
                    recommendation['status'] = 'rejected'
                    recommendation['reason'] = 'Channel already exists'
                    repository.set_json_field(user_email, 'channel_recommendations', recommendations)
                    return "Recommendation rejected successfully", recommendation

                recommendation['status'] = 'approved'
                repository.set_json_field(user_email, 'channel_recommendations', recommendations)
                repository.save_channel(channel_id, {
                    'id': channel_id,
                    'name': update_data['name'],
                    'image_url': update_data['imageUrl'],
                    'visibility': update_data['visibility'],
                    'link': update_data['link'],
                    'language': update_data['language']
                })
                logger.info(f"Admin {admin_email} saved channel info for channel {channel_id} according to recommendation {recommendation_id} by user {user_email}")
                return "Recommendation approved successfully", recommendation

            recommendation['status'] = 'rejected'
            recommendation['reason'] = update_data.get('reason', 'No reason provided')
            repository.set_json_field(user_email, 'channel_recommendations', recommendations)
            return "Recommendation rejected successfully", recommendation

    raise UserError("Recommendation not found", 404)


# Feedback messages (user and admin messages share one thread on the user's hash)

def _save_images(files):
    """Store uploaded images as data URLs and return their attachment ids."""
    image_ids = []
    for file in files:
        if file and file.filename:
            base64_content = base64.b64encode(file.read()).decode('utf-8')
            mime_type = file.content_type or 'application/octet-stream'
            img_id = str(uuid.uuid4())
            repository.save_attachment(img_id, f"data:{mime_type};base64,{base64_content}")
            image_ids.append(img_id)
    return image_ids


def add_feedback(user_email, message, files, sender, sender_type):
    """Append a message to the user's feedback thread. sender_type is "user" or "admin"."""
    user_data = _require_user(user_email)
    feedback_messages = _load_list(user_data, 'feedback_messages')
    if sender is None and sender_type == 'user':
        sender = user_data.get('username')

    timestamp = int(time.time() * 1000)
    new_feedback = {
        'id': f"FB_{timestamp}",
        'sender': sender,
        'senderType': sender_type,
        'message': message,
        'email': user_email,
        'timestamp': timestamp,
        'images': _save_images(files)
    }
    feedback_messages.append(new_feedback)
    repository.set_json_field(user_email, 'feedback_messages', feedback_messages)
    return new_feedback


def get_feedback(user_email):
    """The user's feedback thread with attachment ids replaced by their data URLs."""
    feedback_messages = _load_list(_require_user(user_email), 'feedback_messages')
    for fb in feedback_messages:
        if 'images' in fb and isinstance(fb['images'], list):
            image_urls = []
            for img_id in fb['images']:
                try:
                    data_url = repository.get_attachment(img_id)
                    if data_url:
                        image_urls.append(data_url)
                except Exception as e:
                    logger.error(f"Error fetching image {img_id}: {str(e)}")
            fb['images'] = image_urls

    logger.info(f"Retrieved feedback messages for user: {user_email}")
    return feedback_messages


def list_feedback_users():
    """[{email, timestamp of latest message}] for every user with feedback."""
    feedback_user_list = []
    for user_email, user_data in repository.iter_users():
        try:
            if 'feedback_messages' in user_data:
                feedback_messages = json.loads(user_data['feedback_messages'])
                latest_timestamp = max(fb.get('timestamp', 0) for fb in feedback_messages)
                feedback_user_list.append({'email': user_email, 'timestamp': latest_timestamp})
        except Exception as e:
            logger.error(f"Error processing feedback for user {user_email}: {str(e)}")
            continue

    logger.info("Admin retrieved all feedback messages")
    return feedback_user_list


# Video error reports

def submit_error_report(user_email, data):
    if not all(field in data for field in REPORT_REQUIRED_FIELDS):
        raise UserError("Missing required fields", 400)
    if data['errorType'] not in VALID_ERROR_TYPES:
        raise UserError("Invalid error type", 400)
    if not repository.video_exists(data['channelId'], data['videoId']):
        raise UserError("Video not found", 404)
    user_data = _require_user(user_email)

    timestamp = int(time.time() * 1000)
    report_id = f"VER_{timestamp}_{user_email.replace('@', '_').replace('.', '_')}"
    error_report = {
        'id': report_id,
        'channelId': data['channelId'],
        'channelName': data['channelName'],
        'videoId': data['videoId'],
        'videoTitle': data['videoTitle'],
        'userEmail': user_email,
        'userName': user_data.get('username', 'Unknown User'),
        'errorType': data['errorType'],
        'description': data['description'].strip(),
        'status': 'pending',
        'timestamp': timestamp
    }
    video_error_reports = _load_list(user_data, 'video_error_reports')
    video_error_reports.append(error_report)
    repository.set_json_field(user_email, 'video_error_reports', video_error_reports)

    logger.info(f"Video error report submitted by user: {user_email} for video: {data['videoId']}")
    return report_id


def get_error_reports(user_email, channel_id=None, video_id=None):
    reports = _load_list(_require_user(user_email), 'video_error_reports')
    filtered_reports = [
        report for report in reports
        if (not channel_id or report.get('channelId') == channel_id)
        and (not video_id or report.get('videoId') == video_id)
    ]
    filtered_reports.sort(key=lambda x: x.get('timestamp', 0), reverse=True)
    logger.info(f"Retrieved {len(filtered_reports)} video error reports for user: {user_email}")
    return filtered_reports


def list_all_error_reports():
    all_reports = []
    for user_email, user_data in repository.iter_users():
        if 'video_error_reports' not in user_data:
            continue
        try:
            all_reports.extend(json.loads(user_data['video_error_reports']))
        except json.JSONDecodeError:
            continue

    all_reports.sort(key=lambda x: x.get('timestamp', 0), reverse=True)
    logger.info(f"Admin retrieved {len(all_reports)} video error reports")
    return all_reports


def update_error_report(report_id, new_status, admin_response=None):
    if new_status not in VALID_REPORT_STATUSES:
        raise UserError("Invalid status", 400)

    for user_email, user_data in repository.iter_users():
        if 'video_error_reports' not in user_data:
            continue
        try:
            user_reports = json.loads(user_data['video_error_reports'])
        except json.JSONDecodeError:
            continue
        for report in user_reports:
            if report.get('id') != report_id:
                continue
            report['status'] = new_status
            if new_status in ['resolved', 'rejected']:
                report['resolvedAt'] = int(time.time() * 1000)
            if admin_response:
                report['adminResponse'] = admin_response
            repository.set_json_field(user_email, 'video_error_reports', user_reports)
            logger.info(f"Admin updated video error report {report_id} to status: {new_status}")
            return

    raise UserError("Video error report not found", 404)
