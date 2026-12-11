"""HTTP layer for /ai: video insights and the user's AI access. The logic lives in insights/service.py."""
import logging

from flask import request
from flask_jwt_extended import get_jwt_identity, jwt_required
from flask_restx import Namespace, Resource

from content.errors import ContentError
from insights import semantic_service, service
from insights.generator import GenerationError
from payments import entitlements
from shadowing import tokens
from users import explanation_language

logger = logging.getLogger(__name__)

ai_ns = Namespace('ai', description='AI features: video insights and the word glossary')


def _explanation_language(email):
    """The language the user reads explanations in (users/explanation_language.py)."""
    return explanation_language.for_email(email)


@ai_ns.route('/insights/<string:channel_id>/<string:video_id>')
class VideoInsights(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 404: 'Video not found', 500: 'Server Error'})
    def get(self, channel_id, video_id):
        """The video's overview and sentence analysis in the user's explanation language, trimmed to their
        AI access. The first request starts the generation: status is
        'generating' while it fills in (poll again), then 'ready'; 'failed' or 'unavailable' otherwise."""
        try:
            email = get_jwt_identity()
            return service.get_video_insights(email, channel_id, video_id, _explanation_language(email)), 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error getting insights for {channel_id}/{video_id}: {str(e)}")
            return {"error": "An error occurred"}, 500


@ai_ns.route('/insights/<string:channel_id>/<string:video_id>/unlock-overview')
class UnlockOverview(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 403: 'Trial used up', 404: 'Video not found',
                          500: 'Server Error'})
    def post(self, channel_id, video_id):
        """Spend one trial overview on this video (free if already unlocked or with full AI access)."""
        try:
            email = get_jwt_identity()
            result = service.get_video_insights(email, channel_id, video_id, _explanation_language(email),
                                                unlock_overview=True)
            if 'access' in result and not result['access']['overview']['allowed']:
                return result, 403
            return result, 200
        except ContentError as e:
            return {"error": e.message}, e.status
        except Exception as e:
            logger.error(f"Error unlocking overview for {channel_id}/{video_id}: {str(e)}")
            return {"error": "An error occurred"}, 500


@ai_ns.route('/glossary')
class Glossary(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 500: 'Server Error'})
    def post(self):
        """Meanings of the given words (the missed-words notebook) taken from the analyzed videos."""
        words = (request.get_json(silent=True) or {}).get('words')
        if not isinstance(words, list):
            return {"error": "Expected a 'words' array"}, 400
        try:
            email = get_jwt_identity()
            return service.get_glossary(email, words, _explanation_language(email)), 200
        except Exception as e:
            logger.error(f"Error getting the glossary: {str(e)}")
            return {"error": "An error occurred"}, 500


@ai_ns.route('/dictation-summary/<string:channel_id>/<string:video_id>')
class DictationSummary(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 403: 'Quota used up',
                          404: 'Video not found', 503: 'Unavailable'})
    def post(self, channel_id, video_id):
        """An AI-written summary of the user's attempt, in their explanation language. Counts one use.
        Body: {wrong: [{correct, typed}], weakPoints: {key: count}, and optionally leftOut and writtenWrong
        (word counts) and weakPointsLeftOut: {key: how many of its words were left out}}"""
        body = request.get_json(silent=True) or {}
        wrong, weak_points = body.get('wrong', []), body.get('weakPoints', {})
        if not isinstance(wrong, list) or not isinstance(weak_points, dict):
            return {"error": "Expected 'wrong' to be an array and 'weakPoints' an object"}, 400
        wrong = [{'correct': str(w.get('correct', ''))[:500], 'typed': str(w.get('typed', ''))[:500]}
                 for w in wrong if isinstance(w, dict)]
        weak_points = {str(k): v for k, v in weak_points.items() if isinstance(v, int) and v > 0}
        counts = {name: body.get(field) for name, field in (('left_out', 'leftOut'), ('written_wrong', 'writtenWrong'))}
        mistakes = {name: v for name, v in counts.items() if isinstance(v, int) and not isinstance(v, bool) and v >= 0}
        left_out_by = body.get('weakPointsLeftOut')
        if isinstance(left_out_by, dict):
            mistakes['weak_points_left_out'] = {str(k): v for k, v in left_out_by.items()
                                                if str(k) in weak_points and isinstance(v, int) and v >= 0}
        try:
            email = get_jwt_identity()
            return service.summarize_dictation(email, channel_id, video_id, wrong, weak_points,
                                               _explanation_language(email), mistakes), 200
        except service.SummaryQuotaError as e:
            return {"error": "Dictation summary quota used up", "quota": e.quota}, 403
        except ContentError as e:
            return {"error": e.message}, e.status
        except GenerationError as e:
            logger.error(f"Dictation summary unavailable: {e}")
            return {"error": "The summary is unavailable"}, 503
        except Exception as e:
            logger.error(f"Error summarizing a dictation: {type(e).__name__}")
            return {"error": "An error occurred"}, 500


@ai_ns.route('/dictation-summary-quota')
class DictationSummaryQuota(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def get(self):
        """The dictation-summary quota as it stands, without using any."""
        try:
            return entitlements.ai_quota(get_jwt_identity(), service.SUMMARY_KIND), 200
        except Exception as e:
            logger.error(f"Error getting the summary quota: {type(e).__name__}")
            return {"error": "An error occurred"}, 500


def _semantic_error(e):
    if isinstance(e, semantic_service.SemanticQuotaError):
        return {"error": "Semantic dictation quota used up", "quota": e.quota}, 403
    if isinstance(e, semantic_service.SemanticInputError):
        return {"error": str(e)}, 400
    if isinstance(e, ContentError):
        return {"error": e.message}, e.status
    logger.error(f"Semantic dictation error: {type(e).__name__}: {e}")
    return {"error": "An error occurred"}, 500


@ai_ns.route('/semantic/<string:channel_id>/<string:video_id>')
class SemanticSession(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 404: 'Video not found'})
    def get(self, channel_id, video_id):
        """The user's semantic dictation of a video: their retellings with the AI scores so far, the overall
        summary, and the quota. Poll while an answer is 'scoring' or the summary is 'generating'."""
        try:
            return semantic_service.get_session(get_jwt_identity(), channel_id, video_id), 200
        except Exception as e:
            return _semantic_error(e)


@ai_ns.route('/semantic/<string:channel_id>/<string:video_id>/answers')
class SemanticAnswer(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 400: 'Invalid Input', 401: 'Unauthorized', 403: 'Quota used up',
                          404: 'Video not found'})
    def post(self, channel_id, video_id):
        """Store the retelling of one sentence. Body: {index, retelling}. Every 5 waiting retellings are
        scored in the background. Returns the session."""
        body = request.get_json(silent=True) or {}
        index, retelling = body.get('index'), body.get('retelling')
        if not isinstance(index, int) or isinstance(index, bool) or not isinstance(retelling, str):
            return {"error": "Expected 'index' to be an integer and 'retelling' a string"}, 400
        try:
            email = get_jwt_identity()
            return semantic_service.save_answer(email, channel_id, video_id, index, retelling,
                                                _explanation_language(email)), 200
        except Exception as e:
            return _semantic_error(e)


@ai_ns.route('/semantic/<string:channel_id>/<string:video_id>/summary')
class SemanticSummary(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 400: 'Too few sentences retold', 401: 'Unauthorized',
                          403: 'Quota used up', 404: 'Video not found'})
    def post(self, channel_id, video_id):
        """Score the retellings left and write the overall summary in the background, in the user's
        explanation language. Needs at least half the sentences retold. Returns the session."""
        try:
            email = get_jwt_identity()
            return semantic_service.request_summary(email, channel_id, video_id, _explanation_language(email)), 200
        except Exception as e:
            return _semantic_error(e)


@ai_ns.route('/semantic-quota')
class SemanticQuota(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def get(self):
        """The semantic dictation quota (videos per 30 days) as it stands, without using any."""
        try:
            return entitlements.ai_quota(get_jwt_identity(), semantic_service.QUOTA_KIND), 200
        except Exception as e:
            logger.error(f"Error getting the semantic quota: {type(e).__name__}")
            return {"error": "An error occurred"}, 500


@ai_ns.route('/access')
class AiAccess(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def get(self):
        """How the user gets AI features: membership, ai_pack, admin, or null (trial)."""
        try:
            email = get_jwt_identity()
            source = entitlements.ai_access(email)
            return {"full": source is not None, "source": source,
                    "aiPackExpireTime": entitlements.ai_expire_time(email),
                    "trial": {"overviewVideos": entitlements.TRIAL_OVERVIEW_VIDEOS,
                              "analyzedSentences": entitlements.TRIAL_ANALYZED_SENTENCES,
                              "glossaryWords": entitlements.TRIAL_GLOSSARY_WORDS}}, 200
        except Exception as e:
            logger.error(f"Error getting AI access: {str(e)}")
            return {"error": "An error occurred"}, 500


@ai_ns.route('/voice-quota')
class VoiceQuota(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 500: 'Server Error'})
    def get(self):
        """The voice-input quota as it stands, without using any (shown before the first answer)."""
        try:
            # The page asks for this when it opens: have a token ready by the first answer
            tokens.start_renewal()
            return entitlements.ai_quota(get_jwt_identity(), tokens.QUOTA_KIND), 200
        except Exception as e:
            logger.error(f"Error getting the voice quota: {type(e).__name__}")
            return {"error": "An error occurred"}, 500


@ai_ns.route('/voice-token')
class VoiceToken(Resource):
    @jwt_required()
    @ai_ns.doc(responses={200: 'Success', 401: 'Unauthorized', 403: 'Quota used up', 503: 'Unavailable'})
    def post(self):
        """A short-lived token for one voice-input utterance, streamed from the browser to DashScope.
        Counts one use of the voice-input quota."""
        headers = {'Cache-Control': 'no-store'}
        try:
            credentials, quota = tokens.issue(get_jwt_identity())
        except tokens.TokenError as e:
            logger.error(f"Voice token unavailable: {e}")
            return {"error": "Voice input is unavailable"}, 503, headers
        except Exception as e:
            logger.error(f"Error issuing a voice token: {type(e).__name__}")
            return {"error": "An error occurred"}, 500, headers
        if credentials is None:
            return {"error": "Voice input quota used up", "quota": quota}, 403, headers
        return {**credentials, "quota": quota}, 200, headers
