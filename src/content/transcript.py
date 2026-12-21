"""HTTP layer for transcripts: fetch, edit, restore, summary, filters, refined flag.
The logic lives in transcript_service.py."""
import json
import logging

from flask import request, jsonify
from flask_restx import Resource, fields
from flask_jwt_extended import get_jwt_identity, jwt_required

from content import refinement, repository, transcript_service, transcript_versions
from content.errors import ContentError
from content.difficulty import transcript_hash
from content.namespace import ns
from core.auth_helpers import admin_required, is_admin
from payments.plans import check_dictation_quota
from content.transcript_service import apply_filters_to_transcript  # noqa: F401  re-exported for callers and tests
from content.transcript_utils import download_transcript_from_youtube_transcript_api, get_video_id

logger = logging.getLogger(__name__)

youtube_url_model = ns.model('YouTubeURL', {
    'url': fields.String(required=True, description='YouTube video URL')
})

transcript_update_model = ns.model('TranscriptUpdate', {
    'index': fields.Integer(required=True, description='Index of the transcript item to update'),
    'start': fields.Float(required=True, description='Start time of the transcript item'),
    'end': fields.Float(required=True, description='End time of the transcript item'),
    'transcript': fields.String(required=True, description='Updated transcript text')
})

full_transcript_update_model = ns.model('FullTranscriptUpdate', {
    'transcript': fields.List(fields.Nested(ns.model('TranscriptItem', {
        'start': fields.Float(required=True, description='Start time of the transcript item'),
        'end': fields.Float(required=True, description='End time of the transcript item'),
        'transcript': fields.String(required=True, description='Transcript text')
    })))
})

# New model for batch transcript updates
batch_transcript_update_model = ns.model('BatchTranscriptUpdate', {
    'videos': fields.List(fields.Nested(ns.model('VideoTranscriptUpdate', {
        'video_id': fields.String(required=True, description='Video ID'),
        'transcript': fields.List(fields.Nested(ns.model('TranscriptItem', {
            'start': fields.Float(required=True, description='Start time of the transcript item'),
            'end': fields.Float(required=True, description='End time of the transcript item'),
            'transcript': fields.String(required=True, description='Transcript text')
        })))
    })))
})

@ns.route('/transcript')
class YouTubeTranscript(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(youtube_url_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 500: 'Server Error'})
    def post(self):
        """Get the transcript for a YouTube video"""
        youtube_url = request.json.get('url')

        video_id = get_video_id(youtube_url)
        if not video_id:
            logger.warning(f"Invalid YouTube URL: {youtube_url}")
            return {"error": "Invalid YouTube URL"}, 400

        transcript = download_transcript_from_youtube_transcript_api(video_id)
        if transcript is None:
            logger.error(f"Unable to download transcript for video: {video_id}")
            return {"error": "Unable to download transcript"}, 500

        logger.info(f"Successfully retrieved transcript for video: {video_id}")
        return jsonify(transcript)

@ns.route('/video-transcript/<string:channel_id>/<string:video_id>')
class VideoTranscript(Resource):
    @jwt_required()
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access',
                       403: 'Not opened on the dictation quota', 500: 'Server Error'})
    def get(self, channel_id, video_id):
        """Get transcript for a specific video in a channel.
        Free users get it only for videos opened on their dictation quota (POST /user/register_dictation)."""
        try:
            email = get_jwt_identity()
            admin = is_admin(email)
            editing = request.args.get('editing') == '1'
            if editing and not admin:
                raise ContentError("Administrator access required", 403)
            if not admin:
                if not repository.video_exists(channel_id, video_id):
                    raise ContentError("Video not found", 404)
                quota = check_dictation_quota(email, channel_id, video_id)
                # notifyQuota: a free plan, and this video isn't on the quota yet
                if quota['notifyQuota']:
                    error = "Video not opened on the dictation quota" if quota['canProceed'] else "Dictation quota used up"
                    # The title only, so the locked page can still name the video
                    title = repository.get_video_field(channel_id, video_id, 'title')
                    return {"error": error, "quota": quota, "title": title or ''}, 403
            return transcript_service.get_transcript(
                channel_id, video_id, email=None if editing else email,
                include_version=editing or request.args.get('versioned') == '1'), 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error retrieving transcript for video {video_id} in channel {channel_id}: {str(e)}")
            return {"error": "Error retrieving video transcript"}, 500

@ns.route('/<string:channel_id>/<string:video_id>/transcript')
class VideoTranscriptUpdate(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(transcript_update_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def put(self, channel_id, video_id):
        """Update a specific transcript item for a video"""
        try:
            data = request.json
            transcript_item = {
                'start': data.get('start'),
                'end': data.get('end'),
                'transcript': data.get('transcript')
            }
            transcript_service.update_transcript_item(channel_id, video_id, data.get('index'), transcript_item)
            return {"message": "Transcript item updated successfully"}, 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error updating transcript: {str(e)}")
            return {"error": "Error updating transcript"}, 500

@ns.route('/<string:channel_id>/<string:video_id>/full-transcript')
class FullVideoTranscriptUpdate(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(full_transcript_update_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def put(self, channel_id, video_id):
        """Update the entire transcript for a video, meanwhile copy original transcript to original_transcript"""
        new_transcript = request.json.get('transcript')
        success, message, status_code = transcript_service.update_video_transcript(
            channel_id, video_id, new_transcript, request.json.get("expected"))
        if success:
            return {"message": message, "transcriptVersion": transcript_hash(json.dumps(new_transcript))}, status_code
        return {"error": message}, status_code

@ns.route('/<string:channel_id>/batch-transcript-update')
class BatchTranscriptUpdate(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(batch_transcript_update_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def put(self, channel_id):
        """Update transcripts for multiple videos in a channel using multithreading"""
        try:
            results, success_count, error_count = transcript_service.batch_update_transcripts(
                channel_id, request.json.get('videos', []))
            return {
                "message": f"Batch update completed: {success_count} successful, {error_count} failed",
                "success_count": success_count,
                "error_count": error_count,
                "results": results
            }, 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error in batch transcript update: {str(e)}")
            return {"error": "Error in batch transcript update"}, 500

# New model for batch restore
batch_restore_model = ns.model('BatchRestore', {
    'videos': fields.List(fields.Nested(ns.model('VideoRestore', {
        'video_id': fields.String(required=True, description='Video ID')
    })))
})

@ns.route('/<string:channel_id>/batch-restore-transcripts')
class BatchRestoreTranscripts(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(batch_restore_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def put(self, channel_id):
        """Restore transcripts for multiple videos in a channel using multithreading"""
        try:
            results, success_count, error_count = transcript_service.batch_restore_transcripts(
                channel_id, request.json.get('videos', []))
            return {
                "message": f"Batch restore completed: {success_count} successful, {error_count} failed",
                "success_count": success_count,
                "error_count": error_count,
                "results": results
            }, 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error in batch transcript restore: {str(e)}")
            return {"error": "Error in batch transcript restore"}, 500

@ns.route('/<string:channel_id>/<string:video_id>/restore-transcript')
class RestoreVideoTranscript(Resource):
    @jwt_required()
    @admin_required()
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 404: 'Not Found', 500: 'Server Error'})
    def post(self, channel_id, video_id):
        """Restore transcript for a specific video from original_transcript or SRT file"""
        success, message, status_code = transcript_service.restore_video_transcript(channel_id, video_id)
        if success:
            return transcript_service.restored_transcript(
                channel_id, video_id, include_version=request.args.get('versioned') == '1'), status_code
        return {"error": message}, status_code

@ns.route('/<string:channel_id>/transcript-summary')
class ChannelTranscriptSummary(Resource):
    @jwt_required()
    @admin_required()
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def get(self, channel_id):
        """Get transcript summary for all videos in a channel"""
        try:
            summaries = transcript_service.transcript_summary(channel_id)
            return {"channel_id": channel_id, "total_videos": len(summaries), "summaries": summaries}, 200
        except Exception as e:
            logger.error(f"Error retrieving transcript summary for channel {channel_id}: {str(e)}")
            return {"error": "Error retrieving transcript summary"}, 500

# Model for transcript filters
transcript_filters_model = ns.model('TranscriptFilters', {
    'filters': fields.List(fields.String, required=True, description='List of filter strings to save')
})

# Model for batch apply filters
batch_apply_filters_model = ns.model('BatchApplyFilters', {
    'video_ids': fields.List(fields.String, required=True, description='List of video IDs to apply filters to'),
    'filters': fields.List(fields.String, required=True, description='List of filter strings to apply')
})

# Model for single video apply filters
single_video_apply_filters_model = ns.model('SingleVideoApplyFilters', {
    'filters': fields.List(fields.String, required=True, description='List of filter strings to apply')
})

# Model for marking video as refined
mark_video_refined_model = ns.model('MarkVideoRefined', {
    'is_refined': fields.Boolean(required=True, description='Whether the video transcript is marked as refined'),
    'refine_version': fields.String(description='Refinement engine version, e.g. v6.2'),
    'refine_method': fields.String(enum=list(refinement.METHODS)),
    'expected': fields.String(description='Active transcript edition ID to check before applying'),
})

review_marks_model = ns.model('ReviewMarks', {
    'marks': fields.List(fields.Raw, required=True,
                         description='[{start, end, kinds, detail}]; an empty list removes them'),
})


@ns.route('/<string:channel_id>/<string:video_id>/review-marks')
class VideoReviewMarks(Resource):
    @jwt_required()
    @admin_required()
    @ns.doc(responses={200: 'Success', 401: 'Unauthorized Access', 403: 'Admins only', 404: 'Not Found'})
    def get(self, channel_id, video_id):
        """The places auto-refine wasn't sure of, for checking by hand"""
        try:
            return {"marks": transcript_service.get_review_marks(channel_id, video_id)}, 200
        except ContentError as e:
            return {"error": e.message}, e.status

    @jwt_required()
    @admin_required()
    @ns.expect(review_marks_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 403: 'Admins only',
                       404: 'Not Found'})
    def put(self, channel_id, video_id):
        """Replace the video's review marks"""
        try:
            marks = transcript_service.save_review_marks(channel_id, video_id, (request.json or {}).get('marks'),
                                                      by=get_jwt_identity())
            return {"marks": marks}, 200
        except ContentError as e:
            return {"error": e.message}, e.status


@ns.route('/<string:channel_id>/transcript-filters')
class TranscriptFilters(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(transcript_filters_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 500: 'Server Error'})
    def post(self, channel_id):
        """Save transcript filters for a channel"""
        try:
            filters = request.json.get('filters', [])
            transcript_service.save_filters(channel_id, filters)
            return {
                "message": f"Successfully saved {len(filters)} filters for channel {channel_id}",
                "filters": filters
            }, 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error saving transcript filters for channel {channel_id}: {str(e)}")
            return {"error": "Error saving transcript filters"}, 500

    @jwt_required()
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def get(self, channel_id):
        """Get transcript filters for a channel"""
        try:
            return {"channel_id": channel_id, "filters": transcript_service.get_filters(channel_id)}, 200
        except Exception as e:
            logger.error(f"Error retrieving transcript filters for channel {channel_id}: {str(e)}")
            return {"error": "Error retrieving transcript filters"}, 500

@ns.route('/<string:channel_id>/<string:video_id>/apply-filters')
class SingleVideoApplyFilters(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(single_video_apply_filters_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def post(self, channel_id, video_id):
        """Apply filters to a single video transcript"""
        try:
            filters = request.json.get('filters', [])
            if not filters:
                logger.warning("No filters provided")
                return {"error": "Filters list is required"}, 400

            result = transcript_service.process_single_video_filter_application(channel_id, video_id, filters)

            if result["success"]:
                logger.info(f"Successfully applied {len(filters)} filters to video {video_id} in channel {channel_id}")
                return {
                    "message": f"Successfully applied {len(filters)} filters to video transcript",
                    "channel_id": channel_id,
                    "video_id": video_id,
                    "filters_applied": len(filters),
                    "total_changes": result.get("total_changes", 0),
                    "filter_stats": result.get("filter_stats", {}),
                    "transcriptVersion": result["transcriptVersion"],
                    "transcript": result.get("transcript", [])
                }, 200
            logger.error(f"Failed to apply filters to video {video_id} in channel {channel_id}: {result.get('message', 'Unknown error')}")
            return {
                "error": result.get("message", "Failed to apply filters"),
                "channel_id": channel_id,
                "video_id": video_id
            }, result.get("status_code", 500)

        except Exception as e:
            logger.error(f"Error applying filters to video {video_id} in channel {channel_id}: {str(e)}")
            return {"error": "Error applying filters"}, 500

@ns.route('/<string:channel_id>/batch-apply-filters')
class BatchApplyFilters(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(batch_apply_filters_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def post(self, channel_id):
        """Apply filters to multiple videos in a channel using multithreading"""
        try:
            data = request.json
            video_ids = data.get('video_ids', [])
            filters = data.get('filters', [])
            results, success_count, error_count = transcript_service.batch_apply_filters(channel_id, video_ids, filters)
            return {
                "message": f"Batch filter application completed: {success_count} successful, {error_count} failed",
                "channel_id": channel_id,
                "total_videos": len(video_ids),
                "success_count": success_count,
                "error_count": error_count,
                "filters_applied": len(filters),
                "results": results
            }, 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error in batch filter application: {str(e)}")
            return {"error": "Error in batch filter application"}, 500

@ns.route('/<string:channel_id>/<string:video_id>/mark-refined')
class MarkVideoRefined(Resource):
    @jwt_required()
    @admin_required()
    @ns.expect(mark_video_refined_model)
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access',
                       404: 'Not Found', 409: 'Transcript changed', 500: 'Server Error'})
    def post(self, channel_id, video_id):
        """Mark or unmark a video transcript as refined"""
        try:
            body = request.get_json(silent=True)
            if not isinstance(body, dict):
                return {"error": "A JSON object is required"}, 400
            status = transcript_service.mark_refined(
                channel_id, video_id, body.get('is_refined'), by=get_jwt_identity(),
                expected=body.get('expected'), refine_version=body.get('refine_version'),
                refine_method=body.get('refine_method'))
            status_text = 'refined' if status['is_refined'] else 'unrefined'
            return {
                "message": f"Video {video_id} marked as {status_text} successfully",
                "channel_id": channel_id,
                "video_id": video_id,
                **status,
            }, 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error marking video {video_id} as refined: {str(e)}")
            return {"error": "Error marking video as refined"}, 500

    @jwt_required()
    @ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized Access', 404: 'Not Found', 500: 'Server Error'})
    def get(self, channel_id, video_id):
        """Get the refined status of a video"""
        try:
            status = transcript_service.get_refined_status(channel_id, video_id)
            return {"channel_id": channel_id, "video_id": video_id, **status}, 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error getting refined status for video {video_id}: {str(e)}")
            return {"error": "Error getting refined status"}, 500

@ns.route('/<string:channel_id>/<string:video_id>/transcript-versions')
class TranscriptVersions(Resource):
    @jwt_required()
    @admin_required()
    def get(self, channel_id, video_id):
        """List current and immutable historical editions without learner data."""
        try:
            return transcript_versions.versions(channel_id, video_id), 200
        except ContentError as e:
            return {"error": e.message}, e.status

    @jwt_required()
    @admin_required()
    def put(self, channel_id, video_id):
        """Activate an archived edition for new learners only, using compare-and-set."""
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or not all(isinstance(body.get(k), str) and body[k]
                                                 for k in ('version', 'expected')):
            return {"error": "version and expected are required"}, 400
        try:
            current = transcript_versions.activate(channel_id, video_id, body['version'], body['expected'])
            return {"current": current}, 200
        except ContentError as e:
            return {"error": e.message}, e.status
